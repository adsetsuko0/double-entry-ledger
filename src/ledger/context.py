"""Request-scoped values that the audit log records.

The HTTP layer (stage 5) will set them per request; services only read them.
"""

from __future__ import annotations

from contextvars import ContextVar

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
# "api" for ordinary clients, "agent" for operations started by an AI agent (later).
actor_var: ContextVar[str] = ContextVar("actor", default="api")
