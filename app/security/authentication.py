"""Authentication port plus a development-only bearer-token stub (ADR-007).

Production must plug in an OIDC-backed Authenticator; Settings refuses dev tokens when
APP_ENV=production."""

import hmac
import uuid
from collections.abc import Mapping
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.security.principal import Principal, Role


class Authenticator(Protocol):
    def authenticate(self, token: str) -> Principal | None: ...


class DevIdentity(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    organization_id: uuid.UUID
    roles: frozenset[Role] = Field(min_length=1)


class DevTokenAuthenticator:
    def __init__(self, tokens: Mapping[str, DevIdentity]) -> None:
        self._tokens = dict(tokens)

    def authenticate(self, token: str) -> Principal | None:
        # Compare against every configured token so lookup time doesn't reveal which prefix
        # matched; cheap insurance even for a dev stub that may end up on a shared machine.
        match: DevIdentity | None = None
        for candidate, identity in self._tokens.items():
            if hmac.compare_digest(candidate.encode(), token.encode()):
                match = identity
        if match is None:
            return None
        return Principal(
            user_id=match.user_id,
            organization_id=match.organization_id,
            roles=match.roles,
        )
