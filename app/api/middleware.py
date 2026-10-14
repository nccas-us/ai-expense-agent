import re
import uuid
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from app.api.cookies import CSRF_HEADER, session_cookie_name
from app.api.errors import error_body

REQUEST_ID_HEADER = "X-Request-ID"

# Client-supplied IDs end up in logs and audit events, so only accept a conservative charset
# and length; anything else is replaced to prevent log injection.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


async def request_id_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    incoming = request.headers.get(REQUEST_ID_HEADER)
    request_id = incoming if incoming and _SAFE_REQUEST_ID.match(incoming) else str(uuid.uuid4())
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers[REQUEST_ID_HEADER] = request_id
    return response


_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_AUTH_PATH = "/api/v1/auth/"


async def csrf_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Cookie sessions are sent by the browser automatically, so a state-changing request that
    relies on one (or signs in, which would create one) must prove it came from our own page
    with a custom header (ADR-020). Bearer-token requests aren't affected: a browser never
    attaches those by itself."""
    if (
        request.method in _UNSAFE_METHODS
        and "authorization" not in request.headers
        and (_has_session_cookie(request) or request.url.path.startswith(_AUTH_PATH))
        and request.headers.get(CSRF_HEADER) != "1"
    ):
        return JSONResponse(
            error_body(
                request,
                "CSRF_HEADER_REQUIRED",
                f"Send the {CSRF_HEADER}: 1 header with this request.",
            ),
            status_code=403,
        )
    return await call_next(request)


def _has_session_cookie(request: Request) -> bool:
    settings = request.app.state.settings
    return session_cookie_name(settings) in request.cookies
