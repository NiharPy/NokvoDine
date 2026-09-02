"""One request, one id, one line.

⚠️ THE ROUTE TEMPLATE IS THE LABEL, NEVER THE PATH, and that is not a
cosmetic choice. `/api/history/{token}` is one route; the raw paths are an
unbounded set of **bearer credentials**. Labelling metrics by path would do two
unforgivable things at once: put a live order-history token into Prometheus,
where it is stored and queryable, and create one time series per request — the
cardinality explosion that takes Prometheus down.

The same rule is why `uvicorn.access` is silenced in `app/core/logging.py`. It
logs raw paths, and this application puts credentials in them.
"""

from __future__ import annotations

import time
import uuid

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp

from app.core.observability import REQUESTS, REQUEST_SECONDS

#: Paths that are scraped or polled constantly and say nothing when they
#: succeed. Logging every `/metrics` scrape is 5,760 lines a day of "200".
_QUIET_PATHS = frozenset({"/health", "/ready", "/metrics"})


def _route_of(request: Request) -> str:
    """The matched route TEMPLATE, or `unmatched`.

    ⚠️ FALLING BACK TO THE RAW PATH HERE WOULD UNDO THE WHOLE POINT — a 404 on
    `/api/history/<token>` would then label a series with the token. Anything
    that matched no route gets one shared label.
    """
    route = request.scope.get("route")
    return getattr(route, "path", None) or "unmatched"


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Bind a request id, time the request, and count it."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id, method=request.method
        )

        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["x-request-id"] = request_id
            return response
        finally:
            elapsed = time.perf_counter() - started
            route = _route_of(request)
            if route not in _QUIET_PATHS:
                REQUESTS.labels(
                    method=request.method, route=route, status=str(status_code)
                ).inc()
                REQUEST_SECONDS.labels(
                    method=request.method, route=route
                ).observe(elapsed)
            # ⚠️ CLEARED IN `finally`, because these are contextvars on a task
            # that the server reuses. A request id left bound leaks onto the
            # next request handled by the same worker task, and a log line
            # attributed to the wrong request is worse than one with no id.
            structlog.contextvars.clear_contextvars()
