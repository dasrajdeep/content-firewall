import os
from dataclasses import dataclass
from typing import Optional
from fastapi import Header, HTTPException, status

from .cloud_config import get_cloud_config

DEFAULT_CLIENT_ID = get_cloud_config("GOOGLE_CLIENT_ID")


@dataclass
class AuthenticatedUser:
    user_id: str
    email: str
    display_name: Optional[str] = None


def verify_google_id_token(
    authorization: Optional[str] = Header(None),
    client_id: Optional[str] = None,
) -> Optional[AuthenticatedUser]:
    """Extracts and verifies the Google ID token from Authorization: Bearer <token>.

    If authorization header is missing or empty, returns None (allowing optional auth).
    If authorization header is provided but invalid/expired, raises HTTPException(401).
    """
    if not authorization:
        return None

    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Expected 'Bearer <token>'",
        )

    token = parts[1].strip()
    if not token:
        return None

    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as google_requests

        raw_client_ids = get_cloud_config("GOOGLE_CLIENT_ID", "") or ""
        env_client_ids = [cid.strip() for cid in raw_client_ids.split(";") if cid.strip()]
        target_audience = client_id or (env_client_ids if env_client_ids else None)

        id_info = id_token.verify_oauth2_token(
            token,
            google_requests.Request(),
            audience=target_audience,
        )
        user_id = id_info.get("sub") or id_info.get("email")
        email = id_info.get("email") or user_id
        name = id_info.get("name")

        # Whitelist enforcement
        allowed_users_raw = get_cloud_config("ALLOWED_USERS", "") or ""
        allowed_users = {u.strip().lower() for u in allowed_users_raw.split(",") if u.strip()}

        if allowed_users and email.lower() not in allowed_users:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: User '{email}' is not authorized for this test preview.",
            )

        return AuthenticatedUser(user_id=user_id, email=email, display_name=name)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Google ID token verification failed: {str(exc)}",
        ) from exc


def require_authenticated_user(
    authorization: Optional[str] = Header(None),
) -> AuthenticatedUser:
    """Dependency for routes that require an authenticated user."""
    user = verify_google_id_token(authorization=authorization)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return user
