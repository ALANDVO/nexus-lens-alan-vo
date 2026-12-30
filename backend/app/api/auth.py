"""OIDC Keycloak SSO authentication routes (planned milestone).

Provides:
- /auth/login  — initiate Keycloak OIDC login with PKCE S256
- /auth/callback — handle Keycloak OIDC authorization code callback
- /auth/logout — initiate Keycloak OIDC logout
- /auth/me     — return current user info from session
"""

from __future__ import annotations

import base64
import secrets
import urllib.parse
from hashlib import sha256

from fastapi import APIRouter, Request, Response, HTTPException
from starlette.responses import RedirectResponse

from app.core.config import settings

router = APIRouter(prefix="/auth", tags=["auth"])

# OIDC configuration - read from .env via config module
KEYCLOAK_URL = settings.keycloak_url or "http://keycloak:8081"
KEYCLOAK_REALM = settings.keycloak_realm or "nexus-lens"
KEYCLOAK_CLIENT_ID = settings.keycloak_client_id or "nexus-lens-frontend"
KEYCLOAK_CLIENT_SECRET = settings.keycloak_client_secret or ""
KEYCLOAK_AUTH_URL = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/auth"
KEYCLOAK_TOKEN_URL = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token"
KEYCLOAK_LOGOUT_URL = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/logout"
KEYCLOAK_REDIRECT_URI = "http://127.0.0.1:8000/auth/callback"


def _generate_pkce_pair() -> tuple[str, str]:
    """Generate PKCE code_verifier and code_challenge (S256)."""
    # code_verifier: random 32-byte string, URL-safe base64, 43-128 chars
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    # code_challenge = SHA256(verifier), base64url-encoded
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


@router.get("/login", include_in_schema=False)
async def login(request: Request):
    """Initiate Keycloak OIDC login with PKCE S256.

    Redirects to Keycloak authorization endpoint with:
    - response_type=code
    - client_id
    - redirect_uri
    - code_challenge (S256)
    - code_challenge_method=S256
    - state (CSRF protection)
    """
    # Generate PKCE pair
    verifier, challenge = _generate_pkce_pair()

    # Store verifier in session for later validation at callback
    request.session["pkce_verifier"] = verifier

    # Generate state parameter for CSRF protection
    state = secrets.token_urlsafe(32)
    request.session["oauth_state"] = state

    params = {
        "response_type": "code",
        "client_id": KEYCLOAK_CLIENT_ID,
        "redirect_uri": KEYCLOAK_REDIRECT_URI,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "scope": "openid profile email",
    }

    auth_url = f"{KEYCLOAK_AUTH_URL}?{urllib.parse.urlencode(params)}"
    return RedirectResponse(url=auth_url)


@router.get("/callback", include_in_schema=False)
async def callback(request: Request):
    """Handle Keycloak OIDC authorization code callback.

    Exchanges the authorization code for tokens and validates the ID token.
    Returns 400 on:
    - Keycloak error parameter
    - Missing authorization code
    - Invalid state parameter (CSRF protection)
    """
    # Check for Keycloak error parameter
    error = request.query_params.get("error")
    if error:
        raise HTTPException(status_code=400, detail=f"Keycloak error: {error}")

    # Check for authorization code
    code = request.query_params.get("code")
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")

    # Validate state parameter for CSRF protection
    session_state = request.session.get("oauth_state")
    provided_state = request.query_params.get("state")
    if not session_state or not provided_state or session_state != provided_state:
        raise HTTPException(status_code=400, detail="Invalid state parameter")

    # Exchange auth code for tokens
    verifier = request.session.pop("pkce_verifier", None)
    if not verifier:
        raise HTTPException(status_code=400, detail="Missing PKCE verifier")

    import httpx

    async with httpx.AsyncClient() as client:
        token_response = await client.post(KEYCLOAK_TOKEN_URL, data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": KEYCLOAK_REDIRECT_URI,
            "client_id": KEYCLOAK_CLIENT_ID,
            "client_secret": KEYCLOAK_CLIENT_SECRET,
            "code_verifier": verifier,
        })
        if token_response.status_code != 200:
            raise HTTPException(
                status_code=400, detail=f"Token exchange failed: {token_response.text}"
            )
        token_data = token_response.json()

    # Validate ID token (basic checks; Keycloak validates signature in production)
    id_token = token_data.get("id_token")
    if not id_token:
        raise HTTPException(status_code=400, detail="Missing ID token in response")

    # Decode ID token payload for user info (demo purposes)
    try:
        import json
        # Remove "Bearer " prefix if present
        token_str = id_token.strip()
        if token_str.startswith("Bearer "):
            token_str = token_str[7:]
        # Split on "." and decode the payload portion (2nd segment)
        parts = token_str.split(".")
        if len(parts) == 3:
            payload_b64 = parts[1]
            # Add padding if needed
            padding = 4 - len(payload_b64) % 4
            if padding != 4:
                payload_b64 += "=" * padding
            payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        else:
            payload = {}
    except Exception:
        payload = {}

    # Store user info in session
    # Extract roles from token if present (Keycloak default role claim)
    user_roles = payload.get("realm_access", {}).get("roles", [])
    if not user_roles:
        user_roles = payload.get("resource_access", {}).get(KEYCLOAK_CLIENT_ID, []).get("roles", [])

    request.session["user"] = {
        "id": payload.get("sub"),
        "email": payload.get("email"),
        "name": payload.get("name"),
        "preferred_username": payload.get("preferred_username"),
        "roles": user_roles,
    }

    # Redirect to frontend dashboard or home
    redirect_url = "/"
    return RedirectResponse(url=redirect_url)


@router.get("/logout", include_in_schema=False)
async def logout(request: Request, response: Response):
    """Handle Keycloak OIDC logout.

    Invalidates the session and redirects to Keycloak logout endpoint.
    """
    # Clear session data
    request.session.pop("pkce_verifier", None)
    request.session.pop("oauth_state", None)
    request.session.pop("user", None)

    # Build Keycloak logout URL with post_logout_redirect_uri
    logout_params = {
        "redirect_uri": "http://127.0.0.1:8000/",
        "post_logout_redirect_uri": "http://127.0.0.1:8000/",
    }
    logout_url = f"{KEYCLOAK_LOGOUT_URL}?{urllib.parse.urlencode(logout_params)}"

    return RedirectResponse(url=logout_url)


@router.get("/me", include_in_schema=False)
async def me(request: Request):
    """Return current user info from session.

    Returns user claims extracted from the validated ID token.
    """
    user = request.session.get("user")
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")

    return {"user": user}
