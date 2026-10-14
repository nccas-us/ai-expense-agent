import uuid
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.api.dependencies import get_principal, get_sign_in_service
from app.security.principal import Principal, Role
from app.services.sign_in import AccountView, SignInService

router = APIRouter(tags=["session"])


class MeResponse(BaseModel):
    user_id: uuid.UUID
    organization_id: uuid.UUID
    organization_name: str | None
    roles: list[Role]
    # Null for development tokens, which have no user record.
    email: str | None
    display_name: str | None
    has_password: bool
    # OIDC providers linked to this account.
    identities: list[str]
    auth: Literal["SESSION", "DEV_TOKEN"]

    @classmethod
    def from_account(cls, view: AccountView, auth: Literal["SESSION", "DEV_TOKEN"]) -> Self:
        return cls(
            user_id=view.user_id,
            organization_id=view.organization_id,
            organization_name=view.organization_name,
            roles=view.roles,
            email=view.email,
            display_name=view.display_name,
            has_password=view.has_password,
            identities=view.identities,
            auth=auth,
        )


@router.get("/me", summary="The authenticated caller (for the UI to decide what to show)")
def get_me(
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[SignInService, Depends(get_sign_in_service)],
) -> MeResponse:
    # Showing or hiding UI is convenience only; every endpoint still authorizes on its own.
    auth: Literal["SESSION", "DEV_TOKEN"] = (
        "SESSION" if getattr(request.state, "session_id", None) else "DEV_TOKEN"
    )
    return MeResponse.from_account(service.account(principal), auth)
