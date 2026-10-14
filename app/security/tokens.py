"""Random bearer secrets (session cookies, one-time links, OIDC state) and their digests.

Only the SHA-256 digest is stored, so a database leak doesn't hand out live sessions or
links. 32 random bytes make guessing infeasible, so an unsalted fast hash is enough here
(unlike passwords)."""

import base64
import hashlib
import secrets


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def pkce_challenge(verifier: str) -> str:
    """S256 code challenge (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
