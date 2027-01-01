import os
from dataclasses import dataclass
from typing import Optional
from fastapi import Header, HTTPException, status

from .cloud_config import get_cloud_config

DEFAULT_CLIENT_ID = get_cloud_config("GOOGLE_CLIENT_ID")
GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


@dataclass
class AuthenticatedUser:
    user_id: str
    email: str
    display_name: Optional[str] = None


def _extract_bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None

    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Expected 'Bearer <token>'",
        )

    token = parts[1].strip()
    return token or None


def verify_google_id_token(
    authorization: Optional[str] = Header(None),
    client_id: Optional[str] = None,
) -> Optional[AuthenticatedUser]:
    """Extracts and verifies the Google ID token from Authorization: Bearer <token>.

    Fails closed when GOOGLE_CLIENT_ID or ALLOWED_USERS is not configured.
    If authorization header is missing or empty, returns None.
    If authorization header is provided but invalid/expired, raises HTTPException(401/403).
    """
    token = _extract_bearer_token(authorization)
    if not token:
        return None

    raw_client_ids = get_cloud_config("GOOGLE_CLIENT_ID", "") or ""
    env_client_ids = [cid.strip() for cid in raw_client_ids.split(";") if cid.strip()]
    target_audience = client_id or (env_client_ids if env_client_ids else None)
    if not target_audience:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication misconfigured: GOOGLE_CLIENT_ID is not set.",
        )

    allowed_users_raw = get_cloud_config("ALLOWED_USERS", "") or ""
    allowed_users = {u.strip().lower() for u in allowed_users_raw.split(",") if u.strip()}
    if not allowed_users:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication misconfigured: ALLOWED_USERS is not set.",
        )

    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as google_requests

        id_info = id_token.verify_oauth2_token(
            token,
            google_requests.Request(),
            audience=target_audience,
        )
        email = str(id_info.get("email") or "").strip()
        user_id = str(id_info.get("sub") or email).strip()
        name = id_info.get("name")

        if not email or id_info.get("email_verified") is False:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Verified email address is required.",
            )

        if email.lower() not in allowed_users:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: User '{email}' is not authorized.",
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
    """Dependency for routes that require an authenticated, allowlisted user."""
    user = verify_google_id_token(authorization=authorization)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return user


def require_oidc_invoker(
    authorization: Optional[str] = Header(None),
) -> AuthenticatedUser:
    """Defense-in-depth Google OIDC verifier for internal worker services (Cloud Tasks / Scheduler)."""
    token = _extract_bearer_token(authorization)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="OIDC Bearer token required",
        )

    raw_invokers = get_cloud_config("ALLOWED_INVOKER_EMAILS", "") or ""
    allowed_invokers = {e.strip().lower() for e in raw_invokers.split(",") if e.strip()}
    if not allowed_invokers:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Worker authentication misconfigured: ALLOWED_INVOKER_EMAILS is not set.",
        )

    raw_audiences = get_cloud_config("ALERTS_OIDC_AUDIENCES", "") or ""
    audiences = [a.strip() for a in raw_audiences.split(";") if a.strip()] or None

    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as google_requests

        id_info = id_token.verify_oauth2_token(
            token,
            google_requests.Request(),
            audience=audiences,
        )
        issuer = str(id_info.get("iss") or "")
        if issuer and issuer not in GOOGLE_ISSUERS:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid OIDC token issuer",
            )

        email = str(id_info.get("email") or "").strip()
        if not email or id_info.get("email_verified") is False:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Verified service account email required",
            )

        if email.lower() not in allowed_invokers:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Invoker '{email}' is not authorized.",
            )

        return AuthenticatedUser(
            user_id=str(id_info.get("sub") or email),
            email=email,
            display_name=id_info.get("name"),
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"OIDC token verification failed: {str(exc)}",
        ) from exc
