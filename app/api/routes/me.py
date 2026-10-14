import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.dependencies import get_principal
from app.security.principal import Principal, Role

router = APIRouter(tags=["session"])


class MeResponse(BaseModel):
    user_id: uuid.UUID
    organization_id: uuid.UUID
    roles: list[Role]


@router.get("/me", summary="The authenticated caller (for the UI to decide what to show)")
def get_me(principal: Annotated[Principal, Depends(get_principal)]) -> MeResponse:
    # Showing or hiding UI is convenience only; every endpoint still authorizes on its own.
    return MeResponse(
        user_id=principal.user_id,
        organization_id=principal.organization_id,
        roles=sorted(principal.roles),
    )
