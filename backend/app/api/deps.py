"""FastAPI dependencies."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from ..core.database import get_session
from ..core.config import settings

# Primary DB-session dependency used by all routes.
DbSession = Annotated[Session, Depends(get_session)]


def _get_user_from_session(request: Request) -> dict | None:
    """Extract user dict from the OAuth2 session cookie.

    The session is populated by the /auth/callback and /auth/me routes.
    Returns None if the user is not authenticated.
    """
    user = request.session.get("user")
    if not user:
        return None
    return user


def current_user(request: Request) -> dict:
    """FastAPI dependency that returns the authenticated user dict.

    Raises 401 if the user is not authenticated (no session user).
    This is the minimal role-aware dependency for data endpoints.
    """
    user = _get_user_from_session(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    return user


# Role-based checkers

Role = str


def require_role(*allowed_roles: Role):
    """Factory producing a FastAPI dependency that checks user has one of the allowed roles.

    Usage:
        @router.get("/admin")
        def admin(user: Annotated[dict, Depends(require_role("admin"))]) -> ...
    """

    def dependency(user: Annotated[dict, Depends(current_user)]) -> dict:
        user_roles = user.get("roles", [])
        # Handle both string and list forms
        if isinstance(user_roles, str):
            user_roles = [user_roles]
        if not any(role in allowed_roles for role in user_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"User missing one of: {', '.join(allowed_roles)}",
            )
        return user

    return dependency  # type: ignore[return-value]
