"""Application-owned authorization and duplicate suppression for async Python tools."""

import asyncio
import hashlib
import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from .store import Entry, MemoryStore, SQLiteStore, Store

__all__ = [
    "Audit",
    "Guard",
    "Invocation",
    "MemoryStore",
    "Result",
    "SQLiteStore",
    "Session",
    "Store",
    "Tool",
]

Status = Literal["allowed", "denied", "pending", "committed", "reused", "unknown"]


@dataclass(frozen=True, slots=True)
class Invocation:
    session_id: str
    principal: str
    resource: str
    operation_id: str
    arguments: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Tool:
    execute: Callable[[Invocation], Awaitable[Mapping[str, str]]]
    validate: Callable[[Mapping[str, str]], bool]
    public_fields: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Audit:
    operation_hash: str
    status: Status
    reason: str


@dataclass(frozen=True, slots=True)
class Result:
    status: Status
    reason: str
    output: Mapping[str, str] = field(default_factory=dict)


class Session:
    """Opaque handle. Identity is checked against the issuing Guard."""

    __slots__ = ()


@dataclass
class _Identity:
    session_id: str
    principal: str
    grants: dict[tuple[str, str], float] = field(default_factory=dict)


def _valid(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,128}", value))


def _hash(*fields: object) -> str:
    return hashlib.sha256(
        json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _filter(tool: Tool, raw: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        raise ValueError("expected a mapping from the tool")
    public = {key: raw[key] for key in tool.public_fields if key in raw}
    if any(type(v) is not str or len(v) > 1024 for v in public.values()):
        raise ValueError("invalid tool output")
    return public


class Guard:
    """Own on one event loop. Only trusted application code may open, grant or revoke sessions."""

    def __init__(
        self,
        tools: Mapping[str, Tool],
        *,
        store: Store | None = None,
        clock: Callable[[], float] = time.monotonic,
        audit: Callable[[Audit], None] | None = None,
    ):
        self._tools = dict(tools)
        for name, tool in self._tools.items():
            if (
                not _valid(name)
                or not callable(tool.execute)
                or not callable(tool.validate)
                or not isinstance(tool.public_fields, frozenset)
                or len(tool.public_fields) > 32
                or not all(_valid(k) for k in tool.public_fields)
            ):
                raise ValueError("invalid tool registration")
        self._clock = clock
        self._audit = audit
        self._store = store if store is not None else MemoryStore()
        self._sessions: dict[Session, _Identity] = {}
        self._ids: set[str] = set()

    def open_session(self, session_id: str, principal: str) -> Session:
        if not _valid(session_id) or not _valid(principal) or session_id in self._ids:
            raise ValueError("invalid or active session")
        session = Session()
        self._sessions[session] = _Identity(session_id, principal)
        self._ids.add(session_id)
        return session

    def grant(self, session: Session, tool: str, resource: str, *, ttl: float) -> None:
        identity = self._sessions.get(session)
        if (
            identity is None
            or tool not in self._tools
            or not _valid(resource)
            or type(ttl) not in (int, float)
            or not 0 < ttl <= 86400
        ):
            raise ValueError("invalid grant")
        deadline = self._clock() + ttl
        if not math.isfinite(deadline):
            raise ValueError("invalid deadline")
        identity.grants[tool, resource] = deadline

    def revoke(self, session: Session) -> None:
        self._sessions[session].grants.clear()

    def close(self, session: Session) -> None:
        identity = self._sessions.pop(session, None)
        if identity:
            self._ids.remove(identity.session_id)
            identity.grants.clear()

    async def call(
        self,
        session: Session,
        tool: str,
        *,
        resource: str,
        operation_id: str,
        arguments: Mapping[str, str],
    ) -> Result:
        """Check every attempt including cache reads. Failures after dispatch are ambiguous."""
        identity = self._sessions.get(session)
        key = ""

        def record(status: Status, reason: str, output: dict[str, str] | None = None) -> Result:
            if self._audit is not None:
                try:
                    self._audit(Audit(key, status, reason))
                except Exception:
                    # Never dispatch after an unsuccessful preflight. A committed
                    # effect remains committed even when its audit sink fails.
                    return Result("denied" if status == "allowed" else status, "audit_unavailable")
            if output is not None and not permitted():
                return Result(status, "output_withheld")
            return Result(status, reason, MappingProxyType(output or {}))

        if identity is None:
            return record("denied", "invalid_session")
        if not all(_valid(v) for v in (tool, resource, operation_id)):
            return record("denied", "invalid_request")
        key = _hash(identity.session_id, operation_id)
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            record("denied", "cancelled")
            raise asyncio.CancelledError
        registration = self._tools.get(tool)
        if registration is None:
            return record("denied", "unknown_tool")

        def permitted() -> bool:
            expiry = identity.grants.get((tool, resource))
            now = self._clock()
            return expiry is not None and math.isfinite(now) and now < expiry

        if not permitted():
            return record("denied", "verification_required")
        try:
            if not isinstance(arguments, Mapping) or len(arguments) > 32:
                raise ValueError
            args = dict(arguments)
            if any(not _valid(k) or type(v) is not str or len(v) > 1024 for k, v in args.items()):
                raise ValueError
            frozen = MappingProxyType(args)
            if registration.validate(frozen) is not True:
                raise ValueError
        except Exception:
            return record("denied", "invalid_arguments")
        binding = _hash(identity.principal, tool, resource, args)
        if not permitted():
            return record("denied", "verification_required")
        # No await between authorization and atomic reservation. No lock spans the callback.
        try:
            existing = self._store.claim(key, binding)
        except Exception:
            return record("denied", "store_unavailable")
        if existing is not None:
            if existing.binding != binding:
                return record("denied", "operation_conflict")
            if not permitted():
                return record("denied", "verification_required")
            if existing.state == "committed":
                try:
                    cached = _filter(registration, json.loads(existing.output))
                except (ValueError, TypeError, RecursionError):
                    return record("unknown", "invalid_receipt")
                return record("reused", "already_committed", cached)
            return record(existing.state, "reconciliation_required")
        invocation = Invocation(
            identity.session_id, identity.principal, resource, operation_id, frozen
        )
        try:
            preflight = record("allowed", "verified") if permitted() else None
            if task is not None and task.cancelling():
                raise asyncio.CancelledError
            if preflight is None or preflight.status != "allowed" or not permitted():
                try:
                    self._store.finish(key, Entry(binding, "unknown"))
                except Exception:
                    return record("denied", "store_unavailable")
                if preflight is not None and preflight.status == "denied":
                    return preflight
                return record("denied", "verification_required")
            raw = await registration.execute(invocation)
            output = _filter(registration, raw)
            receipt = Entry(binding, "committed", json.dumps(output, sort_keys=True))
        except asyncio.CancelledError as cancelled:
            try:
                self._store.finish(key, Entry(binding, "unknown"))
                record("unknown", "cancelled")
            except Exception as failure:
                raise cancelled from failure
            raise
        except Exception:
            try:
                self._store.finish(key, Entry(binding, "unknown"))
            except Exception:
                return record("unknown", "store_unavailable")
            return record("unknown", "callback_failed")
        try:
            self._store.finish(key, receipt)
        except Exception:
            return record("unknown", "store_unavailable")
        if not permitted():
            return record("committed", "output_withheld")
        return record("committed", "completed", output)
