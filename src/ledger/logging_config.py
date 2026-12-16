"""Structured logging: one JSON object per line on stdout.

Every line carries the request id (and the actor when it is not a regular API client).
Values bound with structlog.contextvars (client_id, transfer_id, ...) are added to the
lines of the request they belong to; the access-log middleware clears them at the start
of each request.
"""

from __future__ import annotations

import logging
from typing import TextIO

import structlog
from structlog.types import EventDict, Processor, WrappedLogger

from ledger.context import actor_var, request_id_var

LEVELS = logging.getLevelNamesMapping()


def add_request_context(
    logger: WrappedLogger, method_name: str, event_dict: EventDict
) -> EventDict:
    request_id = request_id_var.get()
    if request_id is not None:
        event_dict.setdefault("request_id", request_id)
    actor = actor_var.get()
    if actor != "api":
        event_dict.setdefault("actor", actor)
    return event_dict


def configure_logging(
    *, level: str = "INFO", json_logs: bool = True, stream: TextIO | None = None
) -> None:
    """(Re)configure structlog. `stream=None` writes to the current sys.stdout."""
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        add_request_context,
        structlog.processors.StackInfoRenderer(),
    ]
    if json_logs:
        processors.append(structlog.processors.format_exc_info)
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer())
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(LEVELS[level.upper()]),
        logger_factory=structlog.PrintLoggerFactory(file=stream),
        cache_logger_on_first_use=False,  # tests reconfigure logging
    )
