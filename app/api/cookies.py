"""Session and OIDC-state cookies (ADR-020).

HttpOnly (scripts can't read them), SameSite=Lax (not sent on cross-site POSTs; still sent on
the top-level redirect back from the identity provider), and Secure with the `__Host-`
prefix whenever SESSION_COOKIE_SECURE is on, which pins them to this exact origin."""

from datetime import datetime

from fastapi import Response

from app.config import Settings

OIDC_STATE_MAX_AGE_SECONDS = 600
# Cookie-authenticated requests that change state must carry this header. A cross-site form or
# image can't add a custom header, and the API allows no CORS, so a forged request lacks it.
CSRF_HEADER = "X-CSRF-Protection"


def session_cookie_name(settings: Settings) -> str:
    return "__Host-expense_session" if settings.session_cookie_secure else "expense_session"


def oidc_cookie_name(settings: Settings) -> str:
    return "__Host-expense_oidc" if settings.session_cookie_secure else "expense_oidc"


def set_session_cookie(
    response: Response, settings: Settings, token: str, expires_at: datetime
) -> None:
    response.set_cookie(
        session_cookie_name(settings),
        token,
        expires=expires_at,
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        session_cookie_name(settings),
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )


def set_oidc_cookie(response: Response, settings: Settings, state: str) -> None:
    response.set_cookie(
        oidc_cookie_name(settings),
        state,
        max_age=OIDC_STATE_MAX_AGE_SECONDS,
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )


def clear_oidc_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        oidc_cookie_name(settings),
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )
