"""OpenID Connect relying party: authorization code flow with PKCE (ADR-020).

Provider-neutral: Google is one configuration, and any standards-compliant provider (Microsoft
Entra ID, Okta, Auth0, Keycloak, ...) is added by configuration alone. The ID token is the
only source of identity; its signature (provider JWKS), issuer, audience, expiry and nonce
are all checked before anything is trusted."""

import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx2
import jwt

from app.config import OidcProviderSettings

logger = logging.getLogger(__name__)

# Asymmetric only: "none" and HMAC algorithms (keyed with the public client secret) are refused.
_ALGORITHMS = ("RS256", "RS384", "RS512", "ES256", "ES384", "PS256")
_METADATA_TTL_SECONDS = 3600
_CLOCK_SKEW_SECONDS = 60


class OidcError(Exception):
    """The provider couldn't be reached or returned something unusable. Messages are for logs
    and never contain tokens."""


@dataclass(frozen=True)
class OidcClaims:
    subject: str
    email: str | None
    email_verified: bool
    name: str | None


class OidcProvider:
    def __init__(self, name: str, config: OidcProviderSettings, client: httpx2.Client) -> None:
        self.name = name
        self.label = config.label
        self.trust_email = config.trust_email
        self._config = config
        self._client = client
        self._metadata: dict[str, Any] | None = None
        self._metadata_at = 0.0
        self._jwks: dict[str, Any] | None = None

    def authorization_url(
        self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str
    ) -> str:
        endpoint = self._endpoint("authorization_endpoint")
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._config.client_id,
                "redirect_uri": redirect_uri,
                "scope": self._config.scopes,
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                # Let someone with several accounts at the provider choose which one.
                "prompt": "select_account",
            }
        )
        return f"{endpoint}?{query}"

    def exchange(
        self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str
    ) -> OidcClaims:
        """Trade the authorization code for tokens and return the validated ID token claims."""
        metadata = self._load_metadata()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
        secret = self._config.client_secret.get_secret_value()
        methods = metadata.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        # client_secret_basic is the OAuth default; post only where it's the sole option.
        options: dict[str, Any] = {}
        if "client_secret_post" in methods and "client_secret_basic" not in methods:
            form |= {"client_id": self._config.client_id, "client_secret": secret}
        else:
            options["auth"] = httpx2.BasicAuth(self._config.client_id, secret)
        try:
            response = self._client.post(
                self._endpoint("token_endpoint"),
                data=form,
                headers={"Accept": "application/json"},
                **options,
            )
        except httpx2.HTTPError as exc:
            raise OidcError(
                f"{self.name}: token endpoint unreachable ({type(exc).__name__})"
            ) from None
        if response.status_code != 200:
            # The body may echo the code; log only the provider's error code.
            raise OidcError(
                f"{self.name}: token endpoint {response.status_code} {_error(response)}"
            )
        id_token = _json(response).get("id_token")
        if not isinstance(id_token, str):
            raise OidcError(f"{self.name}: token response has no id_token")
        return self._validate(id_token, nonce)

    def _validate(self, id_token: str, nonce: str) -> OidcClaims:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise OidcError(f"{self.name}: malformed id_token ({type(exc).__name__})") from None
        if header.get("alg") not in _ALGORITHMS:
            raise OidcError(f"{self.name}: id_token algorithm {header.get('alg')!r} refused")
        key = self._signing_key(header.get("kid"))
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key=key,
                algorithms=list(_ALGORITHMS),
                audience=self._config.client_id,
                issuer=self._config.issuer,
                leeway=_CLOCK_SKEW_SECONDS,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except jwt.PyJWTError as exc:
            raise OidcError(f"{self.name}: id_token rejected ({type(exc).__name__})") from None
        if claims.get("nonce") != nonce:
            raise OidcError(f"{self.name}: id_token nonce mismatch")
        audience = claims["aud"]
        if (
            isinstance(audience, list)
            and len(audience) > 1
            and claims.get("azp") != self._config.client_id
        ):
            raise OidcError(f"{self.name}: id_token azp mismatch")
        subject = claims["sub"]
        if not isinstance(subject, str) or not 0 < len(subject) <= 255:
            raise OidcError(f"{self.name}: id_token subject unusable")
        email = claims.get("email")
        verified = claims.get("email_verified")
        name = claims.get("name")
        return OidcClaims(
            subject=subject,
            email=email.strip().lower() if isinstance(email, str) else None,
            # Some providers send the string "true".
            email_verified=verified is True or verified == "true",
            name=name.strip()[:200] if isinstance(name, str) and name.strip() else None,
        )

    def _signing_key(self, kid: object) -> Any:
        for refresh in (False, True):
            keys = self._load_jwks(refresh=refresh)
            for jwk in keys.get("keys", []):
                if not isinstance(jwk, dict) or jwk.get("use", "sig") != "sig":
                    continue
                if kid is None or jwk.get("kid") == kid:
                    try:
                        return jwt.PyJWK.from_dict(jwk).key
                    except jwt.PyJWTError:
                        continue
        # Fetched again above in case the provider rotated keys; still unknown.
        raise OidcError(f"{self.name}: no signing key for kid {kid!r}")

    def _endpoint(self, name: str) -> str:
        url = self._load_metadata().get(name)
        if not isinstance(url, str) or not url.startswith("https://"):
            raise OidcError(f"{self.name}: discovery document has no https {name}")
        return url

    def _load_metadata(self) -> dict[str, Any]:
        if (
            self._metadata is not None
            and time.monotonic() - self._metadata_at < _METADATA_TTL_SECONDS
        ):
            return self._metadata
        url = self._config.issuer.rstrip("/") + "/.well-known/openid-configuration"
        metadata = self._get_json(url)
        # Mix-up defence: the document must describe the issuer we configured.
        if metadata.get("issuer") != self._config.issuer:
            raise OidcError(f"{self.name}: discovery issuer does not match configuration")
        self._metadata = metadata
        self._metadata_at = time.monotonic()
        self._jwks = None
        return metadata

    def _load_jwks(self, *, refresh: bool) -> dict[str, Any]:
        if self._jwks is None or refresh:
            self._jwks = self._get_json(self._endpoint("jwks_uri"))
        return self._jwks

    def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = self._client.get(url, headers={"Accept": "application/json"})
        except httpx2.HTTPError as exc:
            raise OidcError(f"{self.name}: {url} unreachable ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise OidcError(f"{self.name}: {url} returned {response.status_code}")
        return _json(response)


def build_providers(
    configs: dict[str, OidcProviderSettings], timeout_seconds: float
) -> dict[str, OidcProvider]:
    if not configs:
        return {}
    client = httpx2.Client(timeout=timeout_seconds, follow_redirects=False)
    return {name: OidcProvider(name, config, client) for name, config in configs.items()}


def _json(response: httpx2.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        raise OidcError("provider response is not JSON") from None
    if not isinstance(body, dict):
        raise OidcError("provider response is not a JSON object")
    return body


def _error(response: httpx2.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    code = body.get("error") if isinstance(body, dict) else None
    return code if isinstance(code, str) and code.isascii() and len(code) <= 64 else ""
