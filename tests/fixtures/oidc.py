"""A fake OpenID Connect provider served through httpx2.MockTransport.

It behaves like a real one where the relying party can tell: a discovery document, a JWKS
with an RSA key, an authorization step (`authorize`, standing in for the user's consent) and
a token endpoint that enforces PKCE and returns a signed ID token."""

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm


@dataclass
class _Pending:
    nonce: str
    challenge: str
    redirect_uri: str
    claims: dict[str, Any]


@dataclass
class FakeIdp:
    issuer: str
    client_id: str
    kid: str = "key-1"
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    # Signs ID tokens with a key that isn't published, to test signature checks.
    sign_with: rsa.RSAPrivateKey | None = None
    token_requests: list[dict[str, list[str]]] = field(default_factory=list)
    _pending: dict[str, _Pending] = field(default_factory=dict)

    @property
    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self._handle)

    def authorize(self, authorization_url: str, **claims: Any) -> str:
        """The user approves at the provider: returns the code for the callback. `claims`
        override the ID token (e.g. email=..., email_verified=False, nonce=..., aud=...)."""
        query = {k: v[0] for k, v in parse_qs(urlparse(authorization_url).query).items()}
        assert query["client_id"] == self.client_id
        assert query["response_type"] == "code"
        assert query["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        self._pending[code] = _Pending(
            nonce=query["nonce"],
            challenge=query["code_challenge"],
            redirect_uri=query["redirect_uri"],
            claims=claims,
        )
        return code

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url == f"{self.issuer}/.well-known/openid-configuration":
            return httpx2.Response(
                200,
                json={
                    "issuer": self.issuer,
                    "authorization_endpoint": f"{self.issuer}/authorize",
                    "token_endpoint": f"{self.issuer}/token",
                    "jwks_uri": f"{self.issuer}/jwks",
                    "token_endpoint_auth_methods_supported": [
                        "client_secret_basic",
                        "client_secret_post",
                    ],
                },
            )
        if url == f"{self.issuer}/jwks":
            jwk = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
            jwk.update(kid=self.kid, use="sig", alg="RS256")
            return httpx2.Response(200, json={"keys": [jwk]})
        if url == f"{self.issuer}/token" and request.method == "POST":
            return self._token(request)
        return httpx2.Response(404, json={"error": "not_found"})

    def _token(self, request: httpx2.Request) -> httpx2.Response:
        form = parse_qs(request.content.decode())
        self.token_requests.append(form)
        pending = self._pending.pop(form.get("code", [""])[0], None)
        if pending is None:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        verifier = form.get("code_verifier", [""])[0]
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        if challenge != pending.challenge or form.get("redirect_uri") != [pending.redirect_uri]:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": self.client_id,
            "sub": "subject-1",
            "email": "person@example.com",
            "email_verified": True,
            "name": "Pat Person",
            "nonce": pending.nonce,
            "iat": now,
            "exp": now + 300,
        }
        claims.update(pending.claims)
        claims = {key: value for key, value in claims.items() if value is not None}
        id_token = jwt.encode(
            claims, self.sign_with or self.key, algorithm="RS256", headers={"kid": self.kid}
        )
        return httpx2.Response(200, json={"access_token": "at", "id_token": id_token})
