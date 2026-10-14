"""User administration: invitations, roles, disabling, password-reset links (ADR-020).

Accounts exist only by invitation. An admin invites an email with roles and hands the
one-time link to the person, who sets a password or signs in with a provider that verified
that email. Roles live here, in the application, never in a token from the provider."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import (
    AuthorizationError,
    InvalidInput,
    InvalidStateTransition,
    LastAdmin,
    NotFound,
    UserExists,
)
from app.persistence.db import utcnow
from app.persistence.models import AuditEvent, AuthLink, Organization, User
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.users import UserRepository
from app.security.authorization import can_manage_users, can_view_users
from app.security.passwords import normalize_email
from app.security.principal import Principal, Role
from app.security.tokens import new_token, token_digest


@dataclass(frozen=True)
class UserView:
    user_id: uuid.UUID
    email: str
    display_name: str
    roles: list[Role]
    status: str
    has_password: bool
    identities: list[str]
    last_sign_in_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class IssuedLink:
    user: UserView
    purpose: str
    url: str
    expires_at: datetime


class UserAdminService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._users = UserRepository(session)
        self._audit = AuditEventRepository(session)

    def list_users(self, principal: Principal) -> list[UserView]:
        if not can_view_users(principal):
            raise AuthorizationError("Users are visible to admin, finance and audit.")
        return self._views(list(self._users.list(principal.organization_id)))

    def invite(
        self,
        principal: Principal,
        *,
        email: str,
        display_name: str,
        roles: frozenset[Role],
        request_id: str | None,
    ) -> IssuedLink:
        self._require_admin(principal)
        normalized = normalize_email(email)
        if not roles:
            raise InvalidInput("Give the user at least one role.", details={"field": "roles"})
        if self._users.by_email(normalized) is not None:
            raise UserExists("A user with this email already exists.")
        self._ensure_organization(principal.organization_id)
        user = User(
            id=uuid.uuid4(),
            organization_id=principal.organization_id,
            email=normalized,
            display_name=display_name,
            roles=sorted(roles),
            status="INVITED",
        )
        self._users.add(user)
        self._session.flush()
        url, link = self._issue(user, "INVITE", principal)
        # The email is the account's identifier, already visible to admins; roles are not PII.
        self._append(
            principal, user, AuditAction.USER_INVITED, request_id, {"roles": sorted(roles)}
        )
        try:
            self._session.commit()
        except IntegrityError:
            self._session.rollback()
            raise UserExists("A user with this email already exists.") from None
        return IssuedLink(self._views([user])[0], link.purpose, url, link.expires_at)

    def reissue_invite(
        self, principal: Principal, user_id: uuid.UUID, request_id: str | None
    ) -> IssuedLink:
        self._require_admin(principal)
        user = self._get(principal, user_id, lock=True)
        if user.status != "INVITED":
            raise InvalidStateTransition(
                "Only invited users get an invitation link.", details={"status": user.status}
            )
        url, link = self._issue(user, "INVITE", principal)
        self._append(principal, user, AuditAction.USER_INVITE_REISSUED, request_id, {})
        self._session.commit()
        return IssuedLink(self._views([user])[0], link.purpose, url, link.expires_at)

    def issue_password_reset(
        self, principal: Principal, user_id: uuid.UUID, request_id: str | None
    ) -> IssuedLink:
        self._require_admin(principal)
        user = self._get(principal, user_id, lock=True)
        if user.status != "ACTIVE":
            raise InvalidStateTransition(
                "Password resets are for active users.", details={"status": user.status}
            )
        url, link = self._issue(user, "PASSWORD_RESET", principal)
        self._append(principal, user, AuditAction.PASSWORD_RESET_ISSUED, request_id, {})
        self._session.commit()
        return IssuedLink(self._views([user])[0], link.purpose, url, link.expires_at)

    def update(
        self,
        principal: Principal,
        user_id: uuid.UUID,
        *,
        display_name: str | None,
        roles: frozenset[Role] | None,
        enabled: bool | None,
        request_id: str | None,
    ) -> UserView:
        self._require_admin(principal)
        self._users.lock_organization_admins(principal.organization_id)
        user = self._get(principal, user_id, lock=True)
        changed: list[str] = []
        if display_name is not None and display_name != user.display_name:
            user.display_name = display_name
            changed.append("display_name")
        if roles is not None and sorted(roles) != sorted(user.roles):
            if not roles:
                raise InvalidInput("Give the user at least one role.", details={"field": "roles"})
            if user.id == principal.user_id and Role.ADMIN not in roles:
                raise LastAdmin("You can't remove your own admin role.")
            self._keep_an_admin(user, removing=Role.ADMIN not in roles)
            user.roles = sorted(roles)
            changed.append("roles")
        now = utcnow()
        if enabled is False and user.status != "DISABLED":
            if user.id == principal.user_id:
                raise LastAdmin("You can't disable your own account.")
            self._keep_an_admin(user, removing=True)
            user.status = "DISABLED"
            # Effective immediately: sessions are checked against the database per request.
            self._users.revoke_sessions(user.id, now)
            self._users.revoke_links(user.id, now)
            self._append(principal, user, AuditAction.USER_DISABLED, request_id, {})
        elif enabled is True and user.status == "DISABLED":
            signs_in = self._users.password(user.id) is not None or bool(
                self._users.identities([user.id])
            )
            # Someone disabled before accepting the invitation needs a new link.
            user.status = "ACTIVE" if signs_in else "INVITED"
            self._append(
                principal, user, AuditAction.USER_ENABLED, request_id, {"status": user.status}
            )
        if changed:
            metadata: dict[str, Any] = {"changed_fields": changed}
            if "roles" in changed:
                metadata["roles"] = list(user.roles)
            self._append(principal, user, AuditAction.USER_UPDATED, request_id, metadata)
        self._session.commit()
        return self._views([user])[0]

    # --- helpers -------------------------------------------------------------------------

    def _keep_an_admin(self, user: User, *, removing: bool) -> None:
        if (
            removing
            and user.status == "ACTIVE"
            and "ADMIN" in user.roles
            and self._users.active_admins(user.organization_id) <= 1
        ):
            raise LastAdmin("The organization needs at least one active admin.")

    def _issue(self, user: User, purpose: str, principal: Principal | None) -> tuple[str, AuthLink]:
        now = utcnow()
        # One live link per purpose: a new one replaces any the user hasn't used.
        self._users.revoke_links(user.id, now, purpose)
        lifetime = (
            timedelta(days=self._settings.invite_link_days)
            if purpose == "INVITE"
            else timedelta(hours=self._settings.reset_link_hours)
        )
        token = new_token()
        link = AuthLink(
            id=uuid.uuid4(),
            user_id=user.id,
            purpose=purpose,
            token_hash=token_digest(token),
            created_by=principal.user_id if principal else None,
            expires_at=now + lifetime,
        )
        self._users.add(link)
        page = "invite" if purpose == "INVITE" else "reset"
        # After "#": browsers never send the fragment to a server, so it stays out of logs.
        return f"{self._settings.public_base_url}/{page}#{token}", link

    def _ensure_organization(self, organization_id: uuid.UUID) -> None:
        # Only development tokens (ADR-007) can name an organization that has no row yet.
        if self._users.organization(organization_id) is None:
            self._users.add(
                Organization(id=organization_id, name=f"Organization {str(organization_id)[:8]}")
            )
            self._session.flush()

    def _get(self, principal: Principal, user_id: uuid.UUID, *, lock: bool = False) -> User:
        user = self._users.get(principal.organization_id, user_id, lock=lock)
        if user is None:
            raise NotFound("User not found.")
        return user

    def _views(self, users: list[User]) -> list[UserView]:
        ids = [user.id for user in users]
        with_password = self._users.passwords(ids)
        providers: dict[uuid.UUID, list[str]] = {}
        for identity in self._users.identities(ids):
            providers.setdefault(identity.user_id, []).append(identity.provider)
        return [
            UserView(
                user_id=user.id,
                email=user.email,
                display_name=user.display_name,
                roles=sorted(Role(role) for role in user.roles),
                status=user.status,
                has_password=user.id in with_password,
                identities=providers.get(user.id, []),
                last_sign_in_at=user.last_sign_in_at,
                created_at=user.created_at,
            )
            for user in users
        ]

    def _require_admin(self, principal: Principal) -> None:
        if not can_manage_users(principal):
            raise AuthorizationError("Only admins manage users.")

    def _append(
        self,
        principal: Principal | None,
        user: User,
        action: AuditAction,
        request_id: str | None,
        metadata: dict[str, Any],
    ) -> None:
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=user.organization_id,
                actor_type=(ActorType.USER if principal else ActorType.SYSTEM).value,
                actor_id=principal.user_id if principal else None,
                action=action.value,
                entity_type=EntityType.USER.value,
                entity_id=user.id,
                request_id=request_id,
                event_metadata=metadata,
            )
        )


def bootstrap_admin(
    session: Session,
    settings: Settings,
    *,
    organization_name: str,
    email: str,
    display_name: str,
    organization_id: uuid.UUID | None = None,
) -> IssuedLink:
    """First admin of an organization (CLI only): creates the organization if needed and an
    invited ADMIN + EMPLOYEE, and returns the invitation link. Re-running for a user still
    invited issues a fresh link."""
    service = UserAdminService(session, settings)
    users = UserRepository(session)
    normalized = normalize_email(email)
    existing = users.by_email(normalized, lock=True)
    if existing is not None:
        if existing.status != "INVITED":
            raise UserExists("That user already exists and has signed in.")
        url, link = service._issue(existing, "INVITE", None)
        service._append(None, existing, AuditAction.USER_INVITE_REISSUED, None, {})
        session.commit()
        return IssuedLink(service._views([existing])[0], link.purpose, url, link.expires_at)
    org_id = organization_id or uuid.uuid4()
    if users.organization(org_id) is None:
        users.add(Organization(id=org_id, name=organization_name))
        session.flush()
    roles = [Role.ADMIN.value, Role.EMPLOYEE.value]
    user = User(
        id=uuid.uuid4(),
        organization_id=org_id,
        email=normalized,
        display_name=display_name,
        roles=roles,
        status="INVITED",
    )
    users.add(user)
    session.flush()
    url, link = service._issue(user, "INVITE", None)
    service._append(None, user, AuditAction.USER_INVITED, None, {"roles": roles, "via": "CLI"})
    session.commit()
    return IssuedLink(service._views([user])[0], link.purpose, url, link.expires_at)
