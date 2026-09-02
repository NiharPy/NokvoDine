"""One logging configuration, for a process that had none.

⚠️ NOTHING CONFIGURED LOGGING BEFORE THIS. There are 85 `getLogger` call sites
and `main.py` never called `basicConfig` or `dictConfig` — so what those loggers
did depended on whatever uvicorn had already set up, which is luck rather than a
decision. That is also why this is cheap to do properly now: there is no
existing format to preserve and nothing downstream parsing the old shape.

⚠️ THE 85 CALL SITES DO NOT CHANGE, AND MUST NOT HAVE TO. Rewriting every
`log.warning("relay tick failed")` into structlog would be a large diff across
code that is otherwise correct, and each one an opportunity to change a message
somebody relies on. Instead stdlib records are routed THROUGH structlog's
formatter — `ProcessorFormatter` on the root handler — so every line already
written becomes JSON on stdout for free, and new code can use either API.

THE PIPELINE, END TO END

    log.warning(...)  ->  structlog processors  ->  JSON on stdout
                                    |
                                redaction              docker json-file
                                                             |
                                                    promtail -> loki -> grafana

⚠️ REDACTION IS A PROCESSOR, NOT A CONVENTION. See `app/core/redaction.py`:
these lines are about to be indexed and retained, and the rule this codebase
already holds — a phone number in a log file is personal data — cannot survive
as something 85 call sites remember individually.

Development gets a console renderer instead, because JSON is unreadable in a
terminal and a developer who cannot read the logs stops reading them.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from app.core.config import settings
from app.core.redaction import redact

#: Loggers that are noisy, third-party, and say nothing this system owns.
#: `uvicorn.access` in particular duplicates the request middleware's line with
#: less context and the raw path — which on `/h/<token>` is a credential.
_QUIET = {
    "uvicorn.access": logging.WARNING,
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
    "azure": logging.WARNING,
    "azure.core.pipeline.policies.http_logging_policy": logging.WARNING,
    "botocore": logging.WARNING,
    "aiobotocore": logging.WARNING,
    "aiokafka": logging.WARNING,
}


def _redact_processor(_logger: Any, _name: str, event: dict) -> dict:
    """Scrub every value in the event before it is rendered.

    ⚠️ LAST BEFORE RENDERING, so nothing added by a later processor escapes it,
    and FIRST in importance: it is the only thing standing between 85 call sites
    written for a terminal and a searchable, retained log store.

    `event` (the message itself) is scrubbed as free text, because the existing
    call sites interpolate ids and numbers into it.
    """
    return {key: redact(value, key) for key, value in event.items()}


def configure_logging(
    *, force_json: bool | None = None, stream: Any | None = None
) -> None:
    """Set up structlog and stdlib logging. Idempotent; called once at startup.

    `force_json` overrides the environment sniff, which is what the tests use —
    asserting redaction against a console renderer would be asserting against
    ANSI escapes.

    `stream` redirects the handler. ⚠️ A TEST SEAM, AND A NECESSARY ONE: pytest
    installs its own logging capture and swaps `sys.stdout`, so a test that read
    the process's real stdout would be asserting against pytest's plumbing
    rather than against this pipeline. Passing a buffer exercises every
    processor, the formatter and the renderer — everything except which file
    descriptor the bytes land on.
    """
    json_logs = force_json if force_json is not None else not settings.debug

    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    renderer: Any = (
        structlog.processors.JSONRenderer()
        if json_logs
        else structlog.dev.ConsoleRenderer(colors=True)
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        # ⚠️ `foreign_pre_chain` IS WHAT MAKES THE 85 EXISTING CALL SITES WORK.
        # A record from `logging.getLogger("nokvo.orders")` is "foreign" to
        # structlog; this chain gives it the same fields and the same redaction
        # as a native structlog event, so both render identically.
        foreign_pre_chain=shared,
        processors=[
            # `remove_processors_meta` strips `_record` / `_from_structlog`,
            # the keys `ProcessorFormatter` threads through. It uses `del`, so
            # nothing before it may pop them first.
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            # ⚠️ BEFORE REDACTION, AND THAT ORDER IS THE WHOLE POINT.
            # `exc_info` arrives as a tuple of live objects — an exception and a
            # traceback — which the redactor cannot see inside. So a
            # `ValueError("could not reach 919876500011")` would be rendered
            # verbatim by the JSON encoder with the number intact, in the one
            # kind of log line most likely to be read and pasted. Formatting it
            # to a string first is what puts the traceback inside redaction's
            # reach.
            structlog.processors.format_exc_info,
            # ⚠️ AFTER everything that could add a field, BEFORE the renderer.
            _redact_processor,
            renderer,
        ],
    )

    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    # Replace rather than append: uvicorn installs its own, and two handlers
    # means every line twice — once redacted and once not.
    root.handlers = [handler]
    root.setLevel(settings.log_level.upper())

    for name, level in _QUIET.items():
        logging.getLogger(name).setLevel(level)

    # uvicorn's own loggers propagate to root and are formatted by the same
    # handler. Their handlers are cleared for the double-line reason above.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """For new code that wants structured keys. Old code keeps `getLogger`."""
    return structlog.stdlib.get_logger(name)
