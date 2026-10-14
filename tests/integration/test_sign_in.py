"""Sign-in, sessions, invitations, resets and user administration (ADR-020)."""

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from app.config import OidcProviderSettings, Settings
from app.main import create_app
from app.persistence.db import utcnow
from app.persistence.models import AuditEvent, UserSession
from app.security.oidc import OidcProvider
from app.services.users import bootstrap_admin
from tests.conftest import ADMIN_A, ADMIN_B, EMPLOYEE_A, FINANCE_A
from tests.fixtures.oidc import FakeIdp

pytestmark = pytest.mark.postgres

API = "/api/v1"
CSRF = {"X-CSRF-Protection": "1"}
PASSWORD = "correct horse battery staple"  # noqa: S105 (test credential)
GOOGLE = FakeIdp(issuer="https://google.idp.test", client_id="google-client")
CORP = FakeIdp(issuer="https://corp.idp.test", client_id="corp-client")


def _provider(idp: FakeIdp, label: str, trust_email: bool) -> OidcProviderSettings:
    return OidcProviderSettings(
        label=label,
        issuer=idp.issuer,
        client_id=idp.client_id,
        client_secret="s3cret",  # noqa: S106
        trust_email=trust_email,
    )


@pytest.fixture
def client(api_settings: Settings, db_engine: Engine) -> Iterator[TestClient]:
    settings = api_settings.model_copy(
        update={
            "public_base_url": "http://testserver",
            # httpx (TestClient) won't send Secure cookies over plain http.
            "session_cookie_secure": False,
            "oidc_providers": {
                "google": _provider(GOOGLE, "Google", trust_email=True),
                "corp": _provider(CORP, "Corp SSO", trust_email=False),
            },
        }
    )
    app = create_app(settings)
    GOOGLE.sign_with = CORP.sign_with = None
    for idp, name in ((GOOGLE, "google"), (CORP, "corp")):
        http = httpx2.Client(transport=idp.transport)
        app.state.oidc_providers[name] = OidcProvider(name, settings.oidc_providers[name], http)
    with TestClient(app) as test_client:
        yield test_client


# --- helpers ---------------------------------------------------------------------------------


def invite(
    client: TestClient, email: str = "new@example.com", roles: list[str] | None = None
) -> tuple[str, str]:
    """Returns (user_id, link token)."""
    response = client.post(
        f"{API}/users",
        json={"email": email, "display_name": "New Person", "roles": roles or ["EMPLOYEE"]},
        headers=ADMIN_A.headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return body["user"]["user_id"], body["link"]["url"].split("#", 1)[1]


def accept(client: TestClient, token: str, password: str = PASSWORD) -> Response:
    response: Response = client.post(
        f"{API}/auth/links/complete", json={"token": token, "password": password}, headers=CSRF
    )
    return response


def login(client: TestClient, email: str, password: str = PASSWORD) -> Response:
    response: Response = client.post(
        f"{API}/auth/login", json={"email": email, "password": password}, headers=CSRF
    )
    return response


def active_user(client: TestClient, email: str = "new@example.com", **kw: Any) -> str:
    user_id, token = invite(client, email, **kw)
    assert accept(client, token).status_code == 200
    client.cookies.clear()
    return user_id


def me(client: TestClient) -> Response:
    response: Response = client.get(f"{API}/me")
    return response


def audit(db_engine: Engine, user_id: str) -> list[AuditEvent]:
    with Session(db_engine) as session:
        return list(
            session.scalars(
                select(AuditEvent)
                .where(AuditEvent.entity_id == uuid.UUID(user_id))
                .order_by(AuditEvent.created_at)
            )
        )


def oidc_login(
    client: TestClient, idp: FakeIdp, provider: str, intent: str = "login", **claims: Any
) -> Response:
    start = client.get(
        f"{API}/auth/oidc/{provider}/start", params={"intent": intent}, follow_redirects=False
    )
    assert start.status_code == 302, start.text
    code = idp.authorize(start.headers["location"], **claims)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    response: Response = client.get(
        f"{API}/auth/oidc/{provider}/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )
    return response


def redirect_error(response: Response) -> str | None:
    assert response.status_code == 302
    return parse_qs(urlparse(response.headers["location"]).query).get("error", [None])[0]


# --- invitations and passwords ---------------------------------------------------------------


class TestInvitation:
    def test_invite_accept_and_sign_in(self, client: TestClient, db_engine: Engine) -> None:
        user_id, token = invite(client, "New@Example.com ", ["EMPLOYEE", "APPROVER"])

        info = client.post(f"{API}/auth/links/inspect", json={"token": token}, headers=CSRF)
        assert info.status_code == 200
        assert info.headers["cache-control"] == "no-store"
        assert info.json()["purpose"] == "INVITE"
        assert info.json()["email"] == "new@example.com"

        accepted = accept(client, token)
        assert accepted.status_code == 200, accepted.text
        cookie = accepted.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
        body = me(client).json()
        assert body["user_id"] == user_id
        assert body["email"] == "new@example.com"
        assert body["roles"] == ["APPROVER", "EMPLOYEE"]
        assert body["auth"] == "SESSION"
        assert body["has_password"] is True

        # The link worked once.
        client.cookies.clear()
        assert accept(client, token).json()["error"]["code"] == "LINK_INVALID"
        assert login(client, "NEW@example.com").status_code == 200

        actions = [event.action for event in audit(db_engine, user_id)]
        assert actions[:4] == ["USER_INVITED", "PASSWORD_SET", "USER_ACTIVATED", "USER_SIGNED_IN"]
        dumped = json.dumps([event.event_metadata for event in audit(db_engine, user_id)])
        assert PASSWORD not in dumped and token not in dumped

    def test_session_works_for_the_rest_of_the_api(self, client: TestClient) -> None:
        active_user(client)
        assert login(client, "new@example.com").status_code == 200
        assert client.get(f"{API}/expense-drafts").status_code == 200

    def test_weak_password_is_refused(self, client: TestClient) -> None:
        _, token = invite(client)
        for weak in ("short", "aaaaaaaaaaaaaaaa", "new@example.com"):
            response = accept(client, token, weak)
            assert response.status_code == 422
            assert response.json()["error"]["details"] == {"field": "password"}
            assert weak not in response.text

    def test_invited_user_cannot_sign_in_before_accepting(self, client: TestClient) -> None:
        invite(client)
        assert login(client, "new@example.com").json()["error"]["code"] == "INVALID_CREDENTIALS"

    def test_expired_and_reissued_links(self, client: TestClient, db_engine: Engine) -> None:
        user_id, old = invite(client)
        reissued = client.post(f"{API}/users/{user_id}/invitation", headers=ADMIN_A.headers)
        assert reissued.status_code == 200
        new = reissued.json()["link"]["url"].split("#", 1)[1]
        assert accept(client, old).status_code == 410  # replaced
        with db_engine.begin() as connection:
            connection.execute(text("UPDATE auth_links SET expires_at = now() - interval '1 s'"))
        assert accept(client, new).status_code == 410

    def test_only_admins_invite_and_emails_are_unique(self, client: TestClient) -> None:
        body = {"email": "x@example.com", "display_name": "X", "roles": ["EMPLOYEE"]}
        assert client.post(f"{API}/users", json=body, headers=FINANCE_A.headers).status_code == 403
        assert client.post(f"{API}/users", json=body, headers=ADMIN_A.headers).status_code == 201
        again = client.post(
            f"{API}/users", json=body | {"email": "X@example.com"}, headers=ADMIN_B.headers
        )
        assert again.json()["error"]["code"] == "USER_EXISTS"

    def test_bad_input(self, client: TestClient) -> None:
        for body in (
            {"email": "not-an-email", "display_name": "X", "roles": ["EMPLOYEE"]},
            {"email": "a@example.com", "display_name": "X", "roles": []},
            {"email": "a@example.com", "display_name": "X", "roles": ["OWNER"]},
        ):
            assert (
                client.post(f"{API}/users", json=body, headers=ADMIN_A.headers).status_code == 422
            )


class TestPasswordSignIn:
    def test_wrong_password_and_unknown_email_look_the_same(self, client: TestClient) -> None:
        active_user(client)
        wrong = login(client, "new@example.com", "not the password at all")
        unknown = login(client, "nobody@example.com")
        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]
        assert "set-cookie" not in wrong.headers

    def test_lockout_after_repeated_failures(self, client: TestClient, db_engine: Engine) -> None:
        user_id = active_user(client)
        for _ in range(5):
            assert login(client, "new@example.com", "wrong password here").status_code == 401
        # Locked: even the right password fails, with the same answer.
        assert login(client, "new@example.com").status_code == 401
        with db_engine.begin() as connection:
            connection.execute(
                text("UPDATE password_credentials SET locked_until = now() - interval '1 s'")
            )
        assert login(client, "new@example.com").status_code == 200
        reasons = [
            e.event_metadata.get("reason")
            for e in audit(db_engine, user_id)
            if e.action == "USER_SIGN_IN_FAILED"
        ]
        assert reasons == ["BAD_PASSWORD"] * 4 + ["LOCKED_OUT", "LOCKED"]

    def test_logout_revokes_the_session(self, client: TestClient) -> None:
        active_user(client)
        login(client, "new@example.com")
        stolen = dict(client.cookies)
        assert client.post(f"{API}/auth/logout", headers=CSRF).status_code == 204
        assert me(client).status_code == 401
        client.cookies.update(stolen)
        assert me(client).status_code == 401

    def test_expired_and_idle_sessions(self, client: TestClient, db_engine: Engine) -> None:
        active_user(client)
        login(client, "new@example.com")
        assert me(client).status_code == 200
        with db_engine.begin() as connection:
            connection.execute(
                update(UserSession).values(last_seen_at=utcnow() - timedelta(hours=3))
            )
        assert me(client).status_code == 401  # idle beyond 120 minutes
        login(client, "new@example.com")
        with db_engine.begin() as connection:
            connection.execute(update(UserSession).values(expires_at=utcnow()))
        assert me(client).status_code == 401

    def test_change_password(self, client: TestClient) -> None:
        active_user(client)
        login(client, "new@example.com")
        other = TestClient(client.app)
        assert login(other, "new@example.com").status_code == 200

        bad = client.post(
            f"{API}/auth/password",
            json={"current_password": "wrong", "new_password": "a brand new passphrase"},
            headers=CSRF,
        )
        assert bad.status_code == 401
        ok = client.post(
            f"{API}/auth/password",
            json={"current_password": PASSWORD, "new_password": "a brand new passphrase"},
            headers=CSRF,
        )
        assert ok.status_code == 204
        assert me(client).status_code == 200  # this browser stays signed in
        assert me(other).status_code == 401  # the other one is signed out
        client.cookies.clear()
        assert login(client, "new@example.com").status_code == 401
        assert login(client, "new@example.com", "a brand new passphrase").status_code == 200

    def test_admin_reset_link(self, client: TestClient) -> None:
        user_id = active_user(client)
        login(client, "new@example.com")
        reset = client.post(f"{API}/users/{user_id}/password-reset", headers=ADMIN_A.headers)
        assert reset.status_code == 200
        assert reset.headers["cache-control"] == "no-store"
        token = reset.json()["link"]["url"].split("/reset#", 1)[1]

        holder = TestClient(client.app)
        assert accept(holder, token, "my new long password").status_code == 200
        assert me(client).status_code == 401  # old sessions revoked
        assert login(holder, "new@example.com", "my new long password").status_code == 200
        assert accept(holder, token, "yet another password").status_code == 410


class TestCsrf:
    def test_cookie_requests_need_the_header(self, client: TestClient) -> None:
        active_user(client)
        assert (
            client.post(
                f"{API}/auth/login", json={"email": "new@example.com", "password": PASSWORD}
            ).json()["error"]["code"]
            == "CSRF_HEADER_REQUIRED"
        )
        login(client, "new@example.com")
        body = {"title": "Trip"}
        assert client.post(f"{API}/claims", json=body).status_code == 403
        assert client.post(f"{API}/claims", json=body, headers=CSRF).status_code == 201
        # Reads are unaffected.
        assert me(client).status_code == 200

    def test_bearer_requests_do_not_need_it(self, client: TestClient) -> None:
        response = client.post(f"{API}/claims", json={"title": "T"}, headers=EMPLOYEE_A.headers)
        assert response.status_code == 201


# --- administration --------------------------------------------------------------------------


class TestUserAdministration:
    def test_list_is_scoped_and_role_limited(self, client: TestClient) -> None:
        active_user(client)
        listed = client.get(f"{API}/users", headers=FINANCE_A.headers)
        assert [u["email"] for u in listed.json()] == ["new@example.com"]
        assert listed.json()[0]["has_password"] is True
        assert client.get(f"{API}/users", headers=ADMIN_B.headers).json() == []
        assert client.get(f"{API}/users", headers=EMPLOYEE_A.headers).status_code == 403

    def test_roles_change_takes_effect_on_the_next_request(self, client: TestClient) -> None:
        user_id = active_user(client)
        login(client, "new@example.com")
        patched = client.patch(
            f"{API}/users/{user_id}",
            json={"roles": ["EMPLOYEE", "FINANCE"]},
            headers=ADMIN_A.headers,
        )
        assert patched.status_code == 200
        assert me(client).json()["roles"] == ["EMPLOYEE", "FINANCE"]

    def test_disable_signs_out_immediately(self, client: TestClient) -> None:
        user_id = active_user(client)
        login(client, "new@example.com")
        assert (
            client.patch(
                f"{API}/users/{user_id}", json={"enabled": False}, headers=ADMIN_A.headers
            ).json()["status"]
            == "DISABLED"
        )
        assert me(client).status_code == 401
        assert login(client, "new@example.com").status_code == 401
        enabled = client.patch(
            f"{API}/users/{user_id}", json={"enabled": True}, headers=ADMIN_A.headers
        )
        assert enabled.json()["status"] == "ACTIVE"
        assert login(client, "new@example.com").status_code == 200

    def test_admins_cannot_lock_themselves_out(self, client: TestClient) -> None:
        admin_id = active_user(client, "boss@example.com", roles=["ADMIN"])
        login(client, "boss@example.com")
        for body in ({"roles": ["EMPLOYEE"]}, {"enabled": False}):
            response = client.patch(f"{API}/users/{admin_id}", json=body, headers=CSRF)
            assert response.json()["error"]["code"] == "LAST_ADMIN"
        # Nor can anyone else remove the only active admin.
        response = client.patch(
            f"{API}/users/{admin_id}", json={"roles": ["EMPLOYEE"]}, headers=ADMIN_A.headers
        )
        assert response.json()["error"]["code"] == "LAST_ADMIN"
        active_user(client, "second@example.com", roles=["ADMIN"])
        response = client.patch(
            f"{API}/users/{admin_id}", json={"roles": ["EMPLOYEE"]}, headers=ADMIN_A.headers
        )
        assert response.status_code == 200

    def test_other_organizations_users_are_not_found(self, client: TestClient) -> None:
        user_id = active_user(client)
        for path in (f"/users/{user_id}/password-reset", f"/users/{user_id}/invitation"):
            assert client.post(f"{API}{path}", headers=ADMIN_B.headers).status_code == 404
        response = client.patch(
            f"{API}/users/{user_id}", json={"enabled": False}, headers=ADMIN_B.headers
        )
        assert response.status_code == 404

    def test_bootstrap_admin(
        self, client: TestClient, api_settings: Settings, db_engine: Engine
    ) -> None:
        settings = api_settings.model_copy(update={"public_base_url": "http://testserver"})
        with Session(db_engine) as session:
            first = bootstrap_admin(
                session,
                settings,
                organization_name="Acme",
                email="Ada@Acme.test",
                display_name="Ada",
            )
        with Session(db_engine) as session:
            again = bootstrap_admin(
                session,
                settings,
                organization_name="Acme",
                email="ada@acme.test",
                display_name="Ada",
            )
        assert first.user.user_id == again.user.user_id
        old, new = (link.url.split("#", 1)[1] for link in (first, again))
        assert accept(client, old).status_code == 410
        body = accept(client, new).json()
        assert (body["organization_name"], body["roles"]) == ("Acme", ["ADMIN", "EMPLOYEE"])


# --- OIDC ------------------------------------------------------------------------------------


class TestOidc:
    def test_config_lists_providers(self, client: TestClient) -> None:
        body = client.get(f"{API}/auth/config").json()
        assert body["password"] is True and body["dev_tokens"] is True
        assert {p["name"]: p["label"] for p in body["providers"]} == {
            "google": "Google",
            "corp": "Corp SSO",
        }

    def test_invited_user_signs_in_with_google(self, client: TestClient, db_engine: Engine) -> None:
        user_id, _ = invite(client, "person@example.com")
        response = oidc_login(client, GOOGLE, "google", sub="g-1")
        assert response.headers["location"] == "http://testserver/"
        body = me(client).json()
        assert (body["user_id"], body["identities"], body["has_password"]) == (
            user_id,
            ["google"],
            False,
        )
        # The token request proved the PKCE verifier and used HTTP basic client auth.
        assert "client_secret" not in GOOGLE.token_requests[-1]
        assert GOOGLE.token_requests[-1]["code_verifier"]

        # Next time by subject, even if the provider's email changed.
        client.cookies.clear()
        oidc_login(client, GOOGLE, "google", sub="g-1", email="renamed@example.com")
        assert me(client).json()["user_id"] == user_id
        actions = [event.action for event in audit(db_engine, user_id)]
        assert "IDENTITY_LINKED" in actions and "USER_ACTIVATED" in actions

    @pytest.mark.parametrize(
        ("claims", "error"),
        [
            ({"email_verified": False}, "EMAIL_NOT_VERIFIED"),
            ({"email": "stranger@example.com"}, "NO_ACCOUNT"),
            ({"nonce": "replayed"}, "PROVIDER_ERROR"),
            ({"aud": "someone-else"}, "PROVIDER_ERROR"),
            ({"iss": "https://evil.test"}, "PROVIDER_ERROR"),
            ({"exp": 1_000_000}, "PROVIDER_ERROR"),
        ],
    )
    def test_refused_id_tokens(
        self, client: TestClient, claims: dict[str, Any], error: str
    ) -> None:
        invite(client, "person@example.com")
        response = oidc_login(client, GOOGLE, "google", **claims)
        assert redirect_error(response) == error
        assert me(client).status_code == 401

    def test_unpublished_signing_key_is_refused(self, client: TestClient) -> None:
        invite(client, "person@example.com")
        GOOGLE.sign_with = FakeIdp(issuer="https://x.test", client_id="x").key
        assert redirect_error(oidc_login(client, GOOGLE, "google")) == "PROVIDER_ERROR"

    def test_state_must_match_this_browser_and_is_single_use(self, client: TestClient) -> None:
        invite(client, "person@example.com")
        start = client.get(f"{API}/auth/oidc/google/start", follow_redirects=False)
        location = start.headers["location"]
        code = GOOGLE.authorize(location)
        state = parse_qs(urlparse(location).query)["state"][0]
        callback = f"{API}/auth/oidc/google/callback"

        attacker = TestClient(client.app)  # no state cookie
        forged = attacker.get(
            callback, params={"code": code, "state": state}, follow_redirects=False
        )
        assert redirect_error(forged) == "STATE_MISMATCH"

        ok = client.get(callback, params={"code": code, "state": state}, follow_redirects=False)
        assert redirect_error(ok) is None
        client.cookies.set("expense_oidc", state)
        replay = client.get(callback, params={"code": code, "state": state}, follow_redirects=False)
        assert redirect_error(replay) == "STATE_MISMATCH"

    def test_disabled_user_cannot_use_google(self, client: TestClient) -> None:
        user_id, _ = invite(client, "person@example.com")
        oidc_login(client, GOOGLE, "google")
        client.patch(f"{API}/users/{user_id}", json={"enabled": False}, headers=ADMIN_A.headers)
        client.cookies.clear()
        assert redirect_error(oidc_login(client, GOOGLE, "google")) == "ACCOUNT_DISABLED"

    def test_untrusted_provider_needs_a_linked_identity(self, client: TestClient) -> None:
        active_user(client, "person@example.com")
        # Matching email alone isn't enough for a provider not trusted to verify emails.
        assert redirect_error(oidc_login(client, CORP, "corp", sub="c-1")) == "NO_ACCOUNT"

        login(client, "person@example.com")
        linked = oidc_login(client, CORP, "corp", intent="link", sub="c-1")
        assert linked.headers["location"] == "http://testserver/account?linked=corp"
        assert me(client).json()["identities"] == ["corp"]

        client.cookies.clear()
        oidc_login(client, CORP, "corp", sub="c-1")
        assert me(client).json()["email"] == "person@example.com"

    def test_an_identity_belongs_to_one_user(self, client: TestClient) -> None:
        active_user(client, "one@example.com")
        active_user(client, "two@example.com")
        login(client, "one@example.com")
        oidc_login(client, CORP, "corp", intent="link", sub="shared")
        client.cookies.clear()
        login(client, "two@example.com")
        response = oidc_login(client, CORP, "corp", intent="link", sub="shared")
        assert redirect_error(response) == "IDENTITY_IN_USE"

    def test_linking_requires_a_session(self, client: TestClient) -> None:
        response = client.get(
            f"{API}/auth/oidc/corp/start", params={"intent": "link"}, follow_redirects=False
        )
        assert redirect_error(response) == "SIGN_IN_REQUIRED"

    def test_unknown_provider(self, client: TestClient) -> None:
        response = client.get(f"{API}/auth/oidc/nope/start", follow_redirects=False)
        assert response.status_code == 404
