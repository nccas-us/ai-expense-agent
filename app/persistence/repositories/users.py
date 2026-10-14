import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.persistence.models import (
    AuthLink,
    OidcLoginRequest,
    Organization,
    PasswordCredential,
    User,
    UserIdentity,
    UserSession,
)


class UserRepository:
    """Users, their credentials, sessions and links (ADR-020).

    Sign-in looks users up by email, identity or token digest before any organization is
    known; everything an admin does is scoped by organization_id."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, row: object) -> None:
        self._session.add(row)

    # --- organizations -------------------------------------------------------------------

    def organization(self, organization_id: uuid.UUID) -> Organization | None:
        return self._session.get(Organization, organization_id)

    # --- users ---------------------------------------------------------------------------

    def get(
        self, organization_id: uuid.UUID, user_id: uuid.UUID, *, lock: bool = False
    ) -> User | None:
        query = select(User).where(User.organization_id == organization_id, User.id == user_id)
        if lock:
            query = query.with_for_update()
        return self._session.scalar(query)

    def get_any_org(self, user_id: uuid.UUID, *, lock: bool = False) -> User | None:
        query = select(User).where(User.id == user_id)
        if lock:
            query = query.with_for_update()
        return self._session.scalar(query)

    def by_email(self, email: str, *, lock: bool = False) -> User | None:
        query = select(User).where(User.email == email)
        if lock:
            query = query.with_for_update()
        return self._session.scalar(query)

    def list(self, organization_id: uuid.UUID) -> Sequence[User]:
        return self._session.scalars(
            select(User)
            .where(User.organization_id == organization_id)
            .order_by(User.display_name, User.email)
        ).all()

    def active_admins(self, organization_id: uuid.UUID) -> int:
        count = self._session.scalar(
            select(func.count())
            .select_from(User)
            .where(
                User.organization_id == organization_id,
                User.status == "ACTIVE",
                User.roles.contains(["ADMIN"]),
            )
        )
        return count or 0

    def lock_organization_admins(self, organization_id: uuid.UUID) -> None:
        """Serializes admin changes in one organization, so two admins can't demote each
        other concurrently and leave nobody."""
        self._session.execute(
            select(User.id)
            .where(User.organization_id == organization_id, User.roles.contains(["ADMIN"]))
            .with_for_update()
        )

    # --- credentials and identities --------------------------------------------------------

    def password(self, user_id: uuid.UUID, *, lock: bool = False) -> PasswordCredential | None:
        query = select(PasswordCredential).where(PasswordCredential.user_id == user_id)
        if lock:
            query = query.with_for_update()
        return self._session.scalar(query)

    def passwords(self, user_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
        if not user_ids:
            return set()
        return set(
            self._session.scalars(
                select(PasswordCredential.user_id).where(PasswordCredential.user_id.in_(user_ids))
            )
        )

    def identity(self, provider: str, subject: str) -> UserIdentity | None:
        return self._session.scalar(
            select(UserIdentity).where(
                UserIdentity.provider == provider, UserIdentity.subject == subject
            )
        )

    def identities(self, user_ids: Sequence[uuid.UUID]) -> Sequence[UserIdentity]:
        if not user_ids:
            return []
        return self._session.scalars(
            select(UserIdentity)
            .where(UserIdentity.user_id.in_(user_ids))
            .order_by(UserIdentity.provider)
        ).all()

    # --- one-time links ------------------------------------------------------------------

    def link(self, token_hash: bytes, *, lock: bool = False) -> AuthLink | None:
        query = select(AuthLink).where(AuthLink.token_hash == token_hash)
        if lock:
            query = query.with_for_update()
        return self._session.scalar(query)

    def revoke_links(self, user_id: uuid.UUID, now: datetime, purpose: str | None = None) -> None:
        statement = update(AuthLink).where(
            AuthLink.user_id == user_id, AuthLink.used_at.is_(None), AuthLink.revoked_at.is_(None)
        )
        if purpose is not None:
            statement = statement.where(AuthLink.purpose == purpose)
        self._session.execute(statement.values(revoked_at=now))

    # --- sessions ------------------------------------------------------------------------

    def session_by_token(self, token_hash: bytes) -> UserSession | None:
        return self._session.scalar(select(UserSession).where(UserSession.token_hash == token_hash))

    def revoke_sessions(
        self, user_id: uuid.UUID, now: datetime, *, except_id: uuid.UUID | None = None
    ) -> None:
        statement = update(UserSession).where(
            UserSession.user_id == user_id, UserSession.revoked_at.is_(None)
        )
        if except_id is not None:
            statement = statement.where(UserSession.id != except_id)
        self._session.execute(statement.values(revoked_at=now))

    # --- OIDC round trips ----------------------------------------------------------------

    def oidc_request(self, state_hash: bytes) -> OidcLoginRequest | None:
        return self._session.scalar(
            select(OidcLoginRequest)
            .where(OidcLoginRequest.state_hash == state_hash)
            .with_for_update()
        )
