"""Signing in and out: passwords, OIDC providers, sessions, one-time links (ADR-020).

Sessions are random tokens in an HttpOnly cookie, stored as digests and checked against the
database on every request, so signing out, disabling a user or resetting a password takes
effect immediately. Nothing here logs or audits a password, token, code or link."""

import logging
import secrets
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
    InvalidCredentials,
    InvalidInput,
    LinkInvalid,
    NotFound,
    SignInFailed,
)
from app.persistence.db import utcnow
from app.persistence.models import (
    AuditEvent,
    AuthLink,
    OidcLoginRequest,
    PasswordCredential,
    User,
    UserIdentity,
    UserSession,
)
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.users import UserRepository
from app.security.oidc import OidcClaims, OidcError, OidcProvider
from app.security.passwords import (
    check_password_policy,
    hash_password,
    needs_rehash,
    normalize_email,
    verify_password,
)
from app.security.principal import Principal, Role
from app.security.tokens import new_token, pkce_challenge, token_digest

logger = logging.getLogger(__name__)

PASSWORD_METHOD = "PASSWORD"  # noqa: S105 (a sign-in method name)
LOCK_AFTER_FAILURES = 5
LOCK_MINUTES = 15
OIDC_REQUEST_MINUTES = 10
# Writing last_seen_at on every request would turn reads into writes; minutes are precise
# enough for an idle timeout measured in hours.
_TOUCH_AFTER = timedelta(minutes=5)


@dataclass(frozen=True)
class SessionGrant:
    token: str
    expires_at: datetime
    principal: Principal


@dataclass(frozen=True)
class LinkView:
    purpose: str
    email: str
    display_name: str
    organization_name: str
    expires_at: datetime


@dataclass(frozen=True)
class OidcStart:
    redirect_url: str
    state: str


@dataclass(frozen=True)
class OidcResult:
    intent: str
    grant: SessionGrant | None


@dataclass(frozen=True)
class AccountView:
    user_id: uuid.UUID
    organization_id: uuid.UUID
    organization_name: str | None
    email: str | None
    display_name: str | None
    roles: list[Role]
    has_password: bool
    identities: list[str]


class SignInService:
    def __init__(
        self, session: Session, settings: Settings, providers: dict[str, OidcProvider]
    ) -> None:
        self._session = session
        self._settings = settings
        self._providers = providers
        self._users = UserRepository(session)
        self._audit = AuditEventRepository(session)

    # --- sessions ------------------------------------------------------------------------

    def principal_for_session(self, token: str) -> tuple[Principal, uuid.UUID] | None:
        """The signed-in user and session ID, or None if the session is unknown, revoked,
        expired, idle too long, or the user is no longer active."""
        row = self._users.session_by_token(token_digest(token))
        now = utcnow()
        if row is None or row.revoked_at is not None or row.expires_at <= now:
            return None
        if now - row.last_seen_at > timedelta(minutes=self._settings.session_idle_minutes):
            return None
        user = self._users.get_any_org(row.user_id)
        if user is None or user.status != "ACTIVE":
            return None
        if now - row.last_seen_at > _TOUCH_AFTER:
            row.last_seen_at = now
            self._session.commit()
        return _principal(user), row.id

    def sign_out(self, token: str, request_id: str | None) -> None:
        row = self._users.session_by_token(token_digest(token))
        if row is None or row.revoked_at is not None:
            return
        row.revoked_at = utcnow()
        user = self._users.get_any_org(row.user_id)
        if user is not None:
            self._append(user, user.id, AuditAction.USER_SIGNED_OUT, request_id, {})
        self._session.commit()

    # --- password sign-in ----------------------------------------------------------------

    def sign_in_with_password(
        self, email: str, password: str, request_id: str | None
    ) -> SessionGrant:
        if not self._settings.password_sign_in_enabled:
            raise AuthorizationError("Password sign-in is turned off.")
        try:
            normalized = normalize_email(email)
        except InvalidInput:
            verify_password(None, password)
            raise InvalidCredentials(_BAD_CREDENTIALS) from None
        user = self._users.by_email(normalized)
        credential = self._users.password(user.id, lock=True) if user is not None else None
        now = utcnow()
        if user is None or credential is None:
            verify_password(None, password)
            logger.info("Password sign-in failed: no password account")
            raise InvalidCredentials(_BAD_CREDENTIALS)
        if credential.locked_until is not None and credential.locked_until > now:
            # Still hash, so a locked account answers in the same time as any other.
            verify_password(None, password)
            self._failed(user, request_id, "LOCKED")
            raise InvalidCredentials(_BAD_CREDENTIALS)
        if not verify_password(credential.password_hash, password):
            credential.failed_attempts += 1
            locked = credential.failed_attempts >= LOCK_AFTER_FAILURES
            if locked:
                credential.locked_until = now + timedelta(minutes=LOCK_MINUTES)
                credential.failed_attempts = 0
            self._failed(user, request_id, "LOCKED_OUT" if locked else "BAD_PASSWORD")
            raise InvalidCredentials(_BAD_CREDENTIALS)
        if user.status != "ACTIVE":
            self._failed(user, request_id, f"USER_{user.status}")
            raise InvalidCredentials(_BAD_CREDENTIALS)
        credential.failed_attempts = 0
        credential.locked_until = None
        if needs_rehash(credential.password_hash):
            credential.password_hash = hash_password(password)
        grant = self._open_session(user, PASSWORD_METHOD, request_id)
        self._session.commit()
        return grant

    def change_password(
        self,
        principal: Principal,
        session_id: uuid.UUID | None,
        current_password: str,
        new_password: str,
        request_id: str | None,
    ) -> None:
        user = self._users.get(principal.organization_id, principal.user_id)
        if user is None:
            raise AuthorizationError("Only signed-in users can change a password.")
        credential = self._users.password(user.id, lock=True)
        if credential is None or not verify_password(credential.password_hash, current_password):
            raise InvalidCredentials("The current password is incorrect.")
        check_password_policy(new_password, email=user.email)
        credential.password_hash = hash_password(new_password)
        now = utcnow()
        # Other browsers signed in with the old password are signed out; this one stays.
        self._users.revoke_sessions(user.id, now, except_id=session_id)
        self._users.revoke_links(user.id, now, "PASSWORD_RESET")
        self._append(user, user.id, AuditAction.PASSWORD_CHANGED, request_id, {})
        self._session.commit()

    # --- one-time links ------------------------------------------------------------------

    def link_info(self, token: str) -> LinkView:
        link, user = self._valid_link(token, lock=False)
        organization = self._users.organization(user.organization_id)
        return LinkView(
            purpose=link.purpose,
            email=user.email,
            display_name=user.display_name,
            organization_name=organization.name if organization else "",
            expires_at=link.expires_at,
        )

    def complete_link(self, token: str, password: str, request_id: str | None) -> SessionGrant:
        """Accept an invitation or finish a reset by setting a password; signs the user in."""
        if not self._settings.password_sign_in_enabled:
            raise AuthorizationError("Password sign-in is turned off.")
        link, user = self._valid_link(token, lock=True)
        check_password_policy(password, email=user.email)
        now = utcnow()
        credential = self._users.password(user.id, lock=True)
        if credential is None:
            self._users.add(
                PasswordCredential(
                    user_id=user.id, password_hash=hash_password(password), failed_attempts=0
                )
            )
        else:
            credential.password_hash = hash_password(password)
            credential.failed_attempts = 0
            credential.locked_until = None
        link.used_at = now
        # Every other open link and session is void once the password is set.
        self._users.revoke_links(user.id, now)
        self._users.revoke_sessions(user.id, now)
        self._append(user, user.id, AuditAction.PASSWORD_SET, request_id, {"via": link.purpose})
        if user.status == "INVITED":
            user.status = "ACTIVE"
            self._append(user, user.id, AuditAction.USER_ACTIVATED, request_id, {"via": "PASSWORD"})
        grant = self._open_session(user, PASSWORD_METHOD, request_id)
        self._session.commit()
        return grant

    def _valid_link(self, token: str, *, lock: bool) -> tuple[AuthLink, User]:
        link = self._users.link(token_digest(token), lock=lock) if token else None
        now = utcnow()
        if (
            link is None
            or link.used_at is not None
            or link.revoked_at is not None
            or link.expires_at <= now
        ):
            raise LinkInvalid("This link is invalid or has expired. Ask an admin for a new one.")
        user = self._users.get_any_org(link.user_id, lock=lock)
        if user is None or user.status == "DISABLED":
            raise LinkInvalid("This link is invalid or has expired. Ask an admin for a new one.")
        if link.purpose == "INVITE" and user.status != "INVITED":
            raise LinkInvalid("This invitation was already accepted. Sign in instead.")
        return link, user

    # --- OIDC ----------------------------------------------------------------------------

    def provider(self, name: str) -> OidcProvider:
        provider = self._providers.get(name)
        if provider is None:
            raise NotFound("Sign-in provider not found.")
        return provider

    def redirect_uri(self, provider: str) -> str:
        return f"{self._settings.public_base_url}/api/v1/auth/oidc/{provider}/callback"

    def start_oidc(self, name: str, *, intent: str, principal: Principal | None) -> OidcStart:
        provider = self.provider(name)
        user_id: uuid.UUID | None = None
        if intent == "LINK":
            if (
                principal is None
                or self._users.get(principal.organization_id, principal.user_id) is None
            ):
                raise SignInFailed("SIGN_IN_REQUIRED", "Sign in before linking another account.")
            user_id = principal.user_id
        state = new_token()
        nonce = new_token()
        verifier = secrets.token_urlsafe(64)
        try:
            url = provider.authorization_url(
                redirect_uri=self.redirect_uri(name),
                state=state,
                nonce=nonce,
                code_challenge=pkce_challenge(verifier),
            )
        except OidcError as exc:
            logger.warning("OIDC start failed: %s", exc)
            raise SignInFailed(
                "PROVIDER_UNAVAILABLE", "The sign-in provider is unavailable."
            ) from None
        now = utcnow()
        self._users.add(
            OidcLoginRequest(
                id=uuid.uuid4(),
                provider=name,
                state_hash=token_digest(state),
                nonce=nonce,
                code_verifier=verifier,
                intent=intent,
                user_id=user_id,
                expires_at=now + timedelta(minutes=OIDC_REQUEST_MINUTES),
            )
        )
        self._session.commit()
        return OidcStart(redirect_url=url, state=state)

    def finish_oidc(
        self,
        name: str,
        *,
        code: str | None,
        state: str | None,
        browser_state: str | None,
        request_id: str | None,
    ) -> OidcResult:
        provider = self.provider(name)
        # The state must come back in the same browser that started the flow (cookie), which
        # stops an attacker from completing their own login in someone else's browser.
        if not state or not browser_state or not secrets.compare_digest(state, browser_state):
            raise SignInFailed("STATE_MISMATCH")
        request = self._users.oidc_request(token_digest(state))
        now = utcnow()
        if (
            request is None
            or request.provider != name
            or request.used_at is not None
            or request.expires_at <= now
        ):
            raise SignInFailed("STATE_MISMATCH")
        request.used_at = now
        # Commit before the network call so the same state can never be replayed.
        self._session.commit()
        if not code:
            raise SignInFailed("CANCELLED", "Sign-in was cancelled.")
        try:
            claims = provider.exchange(
                code=code,
                redirect_uri=self.redirect_uri(name),
                code_verifier=request.code_verifier,
                nonce=request.nonce,
            )
        except OidcError as exc:
            logger.warning("OIDC sign-in failed: %s", exc)
            raise SignInFailed("PROVIDER_ERROR") from None

        identity = self._users.identity(name, claims.subject)
        if request.intent == "LINK":
            self._link(request, identity, provider, claims, request_id)
            return OidcResult("LINK", None)

        if identity is not None:
            user = self._users.get_any_org(identity.user_id, lock=True)
        elif provider.trust_email and claims.email and claims.email_verified:
            user = self._users.by_email(claims.email, lock=True)
        elif provider.trust_email and claims.email:
            raise SignInFailed("EMAIL_NOT_VERIFIED")
        else:
            user = None
        if user is None:
            raise SignInFailed("NO_ACCOUNT", "No account matches. Ask an admin to invite you.")
        if user.status == "DISABLED":
            self._failed(user, request_id, "USER_DISABLED", method=name)
            self._session.commit()
            raise SignInFailed("ACCOUNT_DISABLED", "This account is disabled.")
        if identity is None:
            self._add_identity(user, name, claims.subject, claims.email, request_id)
        else:
            identity.last_used_at = now
        if user.status == "INVITED":
            # A provider that verified the invited email proves ownership, like the link.
            user.status = "ACTIVE"
            self._users.revoke_links(user.id, now, "INVITE")
            self._append(user, user.id, AuditAction.USER_ACTIVATED, request_id, {"via": name})
        grant = self._open_session(user, name, request_id)
        try:
            self._session.commit()
        except IntegrityError:
            # A concurrent sign-in linked the same identity first.
            self._session.rollback()
            raise SignInFailed("RETRY", "Please try signing in again.") from None
        return OidcResult("LOGIN", grant)

    def _link(
        self,
        request: OidcLoginRequest,
        identity: UserIdentity | None,
        provider: OidcProvider,
        claims: OidcClaims,
        request_id: str | None,
    ) -> None:
        user = self._users.get_any_org(request.user_id, lock=True) if request.user_id else None
        if user is None or user.status != "ACTIVE":
            raise SignInFailed("NO_ACCOUNT")
        if identity is not None:
            if identity.user_id != user.id:
                raise SignInFailed("IDENTITY_IN_USE", "That account is linked to another user.")
            return
        try:
            self._add_identity(user, provider.name, claims.subject, claims.email, request_id)
            self._session.commit()
        except IntegrityError:
            self._session.rollback()
            raise SignInFailed(
                "ALREADY_LINKED", f"A {provider.label} account is already linked."
            ) from None

    def _add_identity(
        self, user: User, provider: str, subject: str, email: str | None, request_id: str | None
    ) -> None:
        self._users.add(
            UserIdentity(
                id=uuid.uuid4(),
                user_id=user.id,
                provider=provider,
                subject=subject,
                email=email,
                last_used_at=utcnow(),
            )
        )
        self._session.flush()
        self._append(user, user.id, AuditAction.IDENTITY_LINKED, request_id, {"provider": provider})

    # --- account -------------------------------------------------------------------------

    def account(self, principal: Principal) -> AccountView:
        user = self._users.get(principal.organization_id, principal.user_id)
        organization = self._users.organization(principal.organization_id)
        if user is None:
            # Development tokens (ADR-007) have no user row.
            return AccountView(
                user_id=principal.user_id,
                organization_id=principal.organization_id,
                organization_name=organization.name if organization else None,
                email=None,
                display_name=None,
                roles=sorted(principal.roles),
                has_password=False,
                identities=[],
            )
        return AccountView(
            user_id=user.id,
            organization_id=user.organization_id,
            organization_name=organization.name if organization else None,
            email=user.email,
            display_name=user.display_name,
            roles=sorted(principal.roles),
            has_password=self._users.password(user.id) is not None,
            identities=[identity.provider for identity in self._users.identities([user.id])],
        )

    # --- helpers -------------------------------------------------------------------------

    def _open_session(self, user: User, method: str, request_id: str | None) -> SessionGrant:
        token = new_token()
        now = utcnow()
        expires_at = now + timedelta(hours=self._settings.session_max_hours)
        self._users.add(
            UserSession(
                id=uuid.uuid4(),
                user_id=user.id,
                token_hash=token_digest(token),
                method=method,
                last_seen_at=now,
                expires_at=expires_at,
            )
        )
        user.last_sign_in_at = now
        self._append(user, user.id, AuditAction.USER_SIGNED_IN, request_id, {"method": method})
        return SessionGrant(token=token, expires_at=expires_at, principal=_principal(user))

    def _failed(
        self, user: User, request_id: str | None, reason: str, *, method: str = PASSWORD_METHOD
    ) -> None:
        self._append(
            user,
            None,
            AuditAction.USER_SIGN_IN_FAILED,
            request_id,
            {"method": method, "reason": reason},
            actor_type=ActorType.SYSTEM,
        )
        self._session.commit()

    def _append(
        self,
        user: User,
        actor_id: uuid.UUID | None,
        action: AuditAction,
        request_id: str | None,
        metadata: dict[str, Any],
        *,
        actor_type: ActorType = ActorType.USER,
    ) -> None:
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=user.organization_id,
                actor_type=actor_type.value,
                actor_id=actor_id,
                action=action.value,
                entity_type=EntityType.USER.value,
                entity_id=user.id,
                request_id=request_id,
                event_metadata=metadata,
            )
        )


_BAD_CREDENTIALS = "Email or password is incorrect, or the account is temporarily locked."


def _principal(user: User) -> Principal:
    return Principal(
        user_id=user.id,
        organization_id=user.organization_id,
        roles=frozenset(Role(role) for role in user.roles),
    )
