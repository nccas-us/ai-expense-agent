"""User administration (ADR-020). Responses with a one-time link are never cached."""

import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.api.dependencies import get_principal, get_user_admin_service
from app.security.principal import Principal, Role
from app.services.users import IssuedLink, UserAdminService, UserView

router = APIRouter(prefix="/users", tags=["users"])

_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
_Roles = Annotated[list[Role], Field(min_length=1, max_length=5)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


class UserResponse(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    roles: list[Role]
    status: Literal["INVITED", "ACTIVE", "DISABLED"]
    has_password: bool
    identities: list[str]
    last_sign_in_at: datetime | None
    created_at: datetime

    @classmethod
    def from_view(cls, view: UserView) -> Self:
        return cls(
            user_id=view.user_id,
            email=view.email,
            display_name=view.display_name,
            roles=view.roles,
            status=view.status,
            has_password=view.has_password,
            identities=view.identities,
            last_sign_in_at=view.last_sign_in_at,
            created_at=view.created_at,
        )


class LinkInfo(BaseModel):
    purpose: Literal["INVITE", "PASSWORD_RESET"]
    # Give this to the user over a channel you trust; it works once.
    url: str
    expires_at: datetime


class UserWithLinkResponse(BaseModel):
    user: UserResponse
    link: LinkInfo

    @classmethod
    def from_issued(cls, issued: IssuedLink) -> Self:
        return cls(
            user=UserResponse.from_view(issued.user),
            link=LinkInfo(
                purpose=issued.purpose,
                url=issued.url,
                expires_at=issued.expires_at,
            ),
        )


class InviteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[str, Field(min_length=3, max_length=254)]
    display_name: _Name
    roles: _Roles


class UserPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: _Name | None = None
    roles: _Roles | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def _not_null(self) -> Self:
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} can't be null")
        return self


@router.get("", summary="Users of my organization")
def list_users(
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[UserAdminService, Depends(get_user_admin_service)],
) -> list[UserResponse]:
    return [UserResponse.from_view(view) for view in service.list_users(principal)]


@router.post("", status_code=status.HTTP_201_CREATED, summary="Invite a user (admin)")
def invite_user(
    body: InviteBody,
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[UserAdminService, Depends(get_user_admin_service)],
) -> UserWithLinkResponse:
    issued = service.invite(
        principal,
        email=body.email,
        display_name=body.display_name,
        roles=frozenset(body.roles),
        request_id=_request_id(request),
    )
    response.headers["Cache-Control"] = "no-store"
    return UserWithLinkResponse.from_issued(issued)


@router.patch("/{user_id}", summary="Change a user's name, roles or enabled state (admin)")
def update_user(
    user_id: uuid.UUID,
    body: UserPatchBody,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[UserAdminService, Depends(get_user_admin_service)],
) -> UserResponse:
    view = service.update(
        principal,
        user_id,
        display_name=body.display_name,
        roles=frozenset(body.roles) if body.roles is not None else None,
        enabled=body.enabled,
        request_id=_request_id(request),
    )
    return UserResponse.from_view(view)


@router.post("/{user_id}/invitation", summary="New invitation link for an invited user (admin)")
def reissue_invitation(
    user_id: uuid.UUID,
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[UserAdminService, Depends(get_user_admin_service)],
) -> UserWithLinkResponse:
    issued = service.reissue_invite(principal, user_id, _request_id(request))
    response.headers["Cache-Control"] = "no-store"
    return UserWithLinkResponse.from_issued(issued)


@router.post("/{user_id}/password-reset", summary="One-time password-reset link (admin)")
def issue_password_reset(
    user_id: uuid.UUID,
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[UserAdminService, Depends(get_user_admin_service)],
) -> UserWithLinkResponse:
    issued = service.issue_password_reset(principal, user_id, _request_id(request))
    response.headers["Cache-Control"] = "no-store"
    return UserWithLinkResponse.from_issued(issued)
