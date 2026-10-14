"""Sign-in endpoints (ADR-020). Responses carrying session state are never cached."""

import logging
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.cookies import (
    clear_oidc_cookie,
    clear_session_cookie,
    oidc_cookie_name,
    session_cookie_name,
    set_oidc_cookie,
    set_session_cookie,
)
from app.api.dependencies import (
    get_optional_principal,
    get_principal,
    get_settings,
    get_sign_in_service,
)
from app.api.routes.me import MeResponse
from app.config import Settings
from app.domain.errors import SignInFailed
from app.security.principal import Principal
from app.services.sign_in import SessionGrant, SignInService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["sign-in"])

_NO_STORE = {"Cache-Control": "no-store"}
_Password = Annotated[str, Field(min_length=1, max_length=1024)]
_Token = Annotated[str, Field(min_length=20, max_length=200)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


class ProviderInfo(BaseModel):
    name: str
    label: str
    # Signs in an invited user whose verified email matches (trusted providers such as
    # Google). Other providers work only once linked from a signed-in account.
    accepts_invitations: bool


class AuthConfigResponse(BaseModel):
    password: bool
    providers: list[ProviderInfo]
    # Development bearer tokens are accepted (never in production).
    dev_tokens: bool


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[str, Field(min_length=1, max_length=254)]
    password: _Password


class LinkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: _Token


class CompleteLinkBody(LinkBody):
    password: _Password


class LinkResponse(BaseModel):
    purpose: Literal["INVITE", "PASSWORD_RESET"]
    email: str
    display_name: str
    organization_name: str
    expires_at: datetime


class ChangePasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: _Password
    new_password: _Password


@router.get("/config", summary="How users can sign in (public)")
def auth_config(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> AuthConfigResponse:
    providers = request.app.state.oidc_providers
    return AuthConfigResponse(
        password=settings.password_sign_in_enabled,
        providers=[
            ProviderInfo(name=name, label=p.label, accepts_invitations=p.trust_email)
            for name, p in providers.items()
        ],
        dev_tokens=bool(settings.dev_auth_tokens),
    )


@router.post("/login", summary="Sign in with email and password (sets the session cookie)")
def login(
    body: LoginBody,
    request: Request,
    response: Response,
    service: Annotated[SignInService, Depends(get_sign_in_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MeResponse:
    grant = service.sign_in_with_password(body.email, body.password, _request_id(request))
    return _signed_in(response, settings, service, grant)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Sign out")
def logout(
    request: Request,
    service: Annotated[SignInService, Depends(get_sign_in_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    cookie = request.cookies.get(session_cookie_name(settings))
    if cookie:
        service.sign_out(cookie, _request_id(request))
    response = Response(status_code=status.HTTP_204_NO_CONTENT, headers=_NO_STORE)
    clear_session_cookie(response, settings)
    return response


# Link tokens travel in request bodies, never in URLs, so they don't land in access logs.
@router.post("/links/inspect", summary="What an invitation or reset link is for")
def inspect_link(
    body: LinkBody,
    response: Response,
    service: Annotated[SignInService, Depends(get_sign_in_service)],
) -> LinkResponse:
    response.headers.update(_NO_STORE)
    view = service.link_info(body.token)
    return LinkResponse(
        purpose=view.purpose,
        email=view.email,
        display_name=view.display_name,
        organization_name=view.organization_name,
        expires_at=view.expires_at,
    )


@router.post("/links/complete", summary="Set a password from an invitation or reset link")
def complete_link(
    body: CompleteLinkBody,
    request: Request,
    response: Response,
    service: Annotated[SignInService, Depends(get_sign_in_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MeResponse:
    grant = service.complete_link(body.token, body.password, _request_id(request))
    return _signed_in(response, settings, service, grant)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT, summary="Change my password")
def change_password(
    body: ChangePasswordBody,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[SignInService, Depends(get_sign_in_service)],
) -> Response:
    service.change_password(
        principal,
        getattr(request.state, "session_id", None),
        body.current_password,
        body.new_password,
        _request_id(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/oidc/{provider}/start",
    summary="Start signing in (or linking an account) with an identity provider",
    response_class=RedirectResponse,
    status_code=status.HTTP_302_FOUND,
)
def oidc_start(
    provider: str,
    principal: Annotated[Principal | None, Depends(get_optional_principal)],
    service: Annotated[SignInService, Depends(get_sign_in_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    intent: Annotated[Literal["login", "link"], Query()] = "login",
) -> RedirectResponse:
    try:
        started = service.start_oidc(provider, intent=intent.upper(), principal=principal)
    except SignInFailed as exc:
        return _to_ui(settings, "/login" if intent == "login" else "/account", exc.reason)
    response = RedirectResponse(started.redirect_url, status_code=status.HTTP_302_FOUND)
    response.headers.update(_NO_STORE)
    set_oidc_cookie(response, settings, started.state)
    return response


@router.get(
    "/oidc/{provider}/callback",
    summary="Identity provider redirect target",
    response_class=RedirectResponse,
    status_code=status.HTTP_302_FOUND,
)
def oidc_callback(
    provider: str,
    request: Request,
    service: Annotated[SignInService, Depends(get_sign_in_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    code: Annotated[str | None, Query(max_length=2048)] = None,
    state: Annotated[str | None, Query(max_length=200)] = None,
) -> RedirectResponse:
    try:
        result = service.finish_oidc(
            provider,
            code=code,
            state=state,
            browser_state=request.cookies.get(oidc_cookie_name(settings)),
            request_id=_request_id(request),
        )
    except SignInFailed as exc:
        response = _to_ui(settings, "/login", exc.reason)
    else:
        if result.grant is None:
            response = _to_ui(settings, "/account", None, linked=provider)
        else:
            response = _to_ui(settings, "/", None)
            set_session_cookie(response, settings, result.grant.token, result.grant.expires_at)
    clear_oidc_cookie(response, settings)
    return response


def _to_ui(
    settings: Settings, path: str, error: str | None, *, linked: str | None = None
) -> RedirectResponse:
    query = {key: value for key, value in (("error", error), ("linked", linked)) if value}
    url = f"{settings.public_base_url}{path}"
    if query:
        url += f"?{urlencode(query)}"
    return RedirectResponse(url, status_code=status.HTTP_302_FOUND, headers=_NO_STORE)


def _signed_in(
    response: Response, settings: Settings, service: SignInService, grant: SessionGrant
) -> MeResponse:
    set_session_cookie(response, settings, grant.token, grant.expires_at)
    response.headers.update(_NO_STORE)
    return MeResponse.from_account(service.account(grant.principal), "SESSION")
