import asyncio
from collections.abc import Mapping
from pathlib import Path

import pytest

from voxfuzz.guard import Audit, Guard, Invocation, MemoryStore, Session, SQLiteStore, Tool


def test_corrupt_receipt_withholds_output_without_redispatch(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    calls = []

    async def book(call: Invocation) -> dict[str, str]:
        calls.append(call.operation_id)
        return {"id": "receipt-1"}

    async def exercise():
        path = tmp_path / "guard.db"
        guard = Guard(
            {"book": Tool(book, lambda _: True, frozenset({"id"}))}, store=SQLiteStore(path)
        )
        session = guard.open_session("case", "synthetic")
        guard.grant(session, "book", "calendar", ttl=60)

        async def attempt():
            return await guard.call(
                session, "book", resource="calendar", operation_id="visit", arguments={}
            )

        assert (await attempt()).status == "committed"
        for bad in ("{", "[]", '{"id": 7}'):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE guard_v1 SET output = ?", (bad,))
            result = await attempt()
            assert result.status == "unknown" and result.reason == "invalid_receipt"
            assert not result.output and calls == ["visit"]

    asyncio.run(exercise())


def test_concurrent_retries_and_distinct_intents() -> None:
    async def exercise() -> None:
        calls = []
        audits: list[Audit] = []

        async def book(call: Invocation) -> dict[str, str]:
            calls.append(call)
            await asyncio.sleep(0)
            return {"id": call.operation_id, "private": "hidden"}

        guard = Guard(
            {"book": Tool(book, lambda a: set(a) == {"slot"}, frozenset({"id"}))},
            audit=audits.append,
        )
        s = guard.open_session("one", "alice")
        guard.grant(s, "book", "calendar", ttl=10)

        async def request(key: str = "visit", slot: str = "tuesday"):
            return await guard.call(
                s, "book", resource="calendar", operation_id=key, arguments={"slot": slot}
            )

        results = await asyncio.gather(*(request() for _ in range(100)))
        assert len(calls) == 1
        assert sum(r.status == "committed" for r in results) == 1
        assert sum(r.status == "pending" for r in results) == 99
        cached = await request()
        assert cached.status == "reused" and cached.output == {"id": "visit"}
        assert (await request(slot="friday")).reason == "operation_conflict"
        assert (await request("another")).status == "committed"
        assert len(calls) == 2
        assert "tuesday" not in repr(audits) and "hidden" not in repr(audits)
        assert audits[0].status == "allowed"
        assert len({a.operation_hash for a in audits}) == 2

    asyncio.run(exercise())


def test_pre_dispatch_cancellation_never_reaches_callback() -> None:
    writes = []

    async def execute(call: Invocation) -> dict[str, str]:
        writes.append(call)
        return {}

    async def exercise() -> None:
        g = Guard({"save": Tool(execute, lambda args: True)})
        s = g.open_session("test", "alice")
        g.grant(s, "save", "slot", ttl=10)
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        await g.call(s, "save", resource="slot", operation_id="intent", arguments={})

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(exercise())
    assert writes == []


def test_session_authority_and_expiration() -> None:
    async def exercise() -> None:
        now = [10.0]
        seen = []

        async def save(call: Invocation) -> dict[str, str]:
            seen.append(call.principal)
            return {}

        guard = Guard({"save": Tool(save, lambda a: a == {"code": "X"})}, clock=lambda: now[0])
        a = guard.open_session("a", "alice")
        b = guard.open_session("b", "bob")
        with pytest.raises(ValueError):
            guard.open_session("a", "bob")

        async def invoke(
            s: Session,
            resource: str = "one",
            tool: str = "save",
            data: Mapping[str, str] | None = None,
        ):
            return await guard.call(
                s, tool, resource=resource, operation_id="same", arguments=data or {"code": "X"}
            )

        for ttl in [0, -1, float("nan"), float("inf")]:
            with pytest.raises(ValueError):
                guard.grant(a, "save", "one", ttl=ttl)
        guard.grant(a, "save", "one", ttl=5)
        assert (await invoke(Session())).status == "denied"
        assert (await invoke(b)).status == "denied"
        assert (await invoke(a, "two")).status == "denied"
        assert (await invoke(a, tool="other")).status == "denied"
        assert (await invoke(a, data={"verified": "true"})).reason == "invalid_arguments"
        assert (await invoke(a)).status == "committed"
        guard.grant(b, "save", "one", ttl=100)
        assert (await invoke(b)).status == "committed"
        now[0] = 15.0
        assert (await invoke(a)).status == "denied"
        assert (
            await guard.call(a, "save", operation_id="new", resource="one", arguments={"code": "X"})
        ).status == "denied"
        guard.revoke(b)
        assert (await invoke(b)).status == "denied"
        guard.close(a)
        assert (await invoke(a)).reason == "invalid_session"
        c = guard.open_session("a", "bob")
        guard.grant(c, "save", "one", ttl=10)
        assert (await invoke(c)).reason == "operation_conflict"
        assert seen == ["alice", "bob"]

    asyncio.run(exercise())


@pytest.mark.parametrize("persistent", [True, False])
@pytest.mark.parametrize("failure", ["cancel", "error", "success"])
def test_ambiguous_or_committed_operation_is_never_redispatched(
    tmp_path: Path, persistent: bool, failure: str
) -> None:
    async def exercise() -> None:
        db = tmp_path / "operations.db"
        memory = MemoryStore()
        writes = []
        started = asyncio.Event()

        async def callback(call: Invocation) -> dict[str, str]:
            writes.append(call.operation_id)
            started.set()
            if failure == "cancel":
                await asyncio.Event().wait()
            if failure == "error":
                raise TimeoutError("lost response")
            return {"key": "receipt", "personal": "private_value"}

        async def submit():
            g = Guard(
                {"write": Tool(callback, lambda a: a == {}, frozenset({"key"}))},
                store=SQLiteStore(db) if persistent else memory,
            )
            s = g.open_session("s", "p")
            g.grant(s, "write", "r", ttl=10)
            return await g.call(s, "write", operation_id="op", resource="r", arguments={})

        if failure == "cancel":
            task = asyncio.create_task(submit())
            await asyncio.wait_for(started.wait(), 2)
            assert (await submit()).status == "pending"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert (await submit()).status == ("committed" if failure == "success" else "unknown")
        retry = await submit()
        assert retry.status == ("reused" if failure == "success" else "unknown")
        assert retry.output == ({"key": "receipt"} if failure == "success" else {})
        assert writes == ["op"]

    asyncio.run(exercise())
    if persistent:
        assert b"private_value" not in (tmp_path / "operations.db").read_bytes()


def test_guard_withholds_output_after_revocation_and_fails_closed_on_full_store() -> None:
    async def exercise() -> None:
        writes = []

        async def execute(call: Invocation) -> dict[str, str]:
            writes.append(call.resource)
            guard.revoke(session)
            return {"display": "private"}

        guard = Guard(
            {"write": Tool(execute, lambda a: True, frozenset({"display"}))},
            store=MemoryStore(limit=1),
        )
        session = guard.open_session("id", "patient")
        guard.grant(session, "write", "resource", ttl=30)
        response = await guard.call(
            session, "write", resource="resource", operation_id="one", arguments={}
        )
        assert response.reason == "output_withheld" and not response.output
        guard.grant(session, "write", "resource", ttl=30)
        other = await guard.call(
            session, "write", resource="resource", operation_id="two", arguments={}
        )
        assert other.status == "denied" and other.reason == "store_unavailable"
        assert writes == ["resource"]

    asyncio.run(exercise())


@pytest.mark.parametrize("boundary", ["committed", "reused", "allowed"])
def test_audit_transition_cannot_leak_or_dispatch(boundary: str) -> None:
    writes = []

    async def execute(call: Invocation) -> dict[str, str]:
        writes.append(call.operation_id)
        return {"id": "synthetic-receipt"}

    def audit(event: Audit) -> None:
        if event.status != boundary:
            return
        if boundary == "allowed":
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
        else:
            guard.revoke(session)

    guard = Guard({"save": Tool(execute, lambda _: True, frozenset({"id"}))}, audit=audit)
    session = guard.open_session("one", "fictional")
    guard.grant(session, "save", "calendar", ttl=60)

    async def submit():
        return await guard.call(
            session, "save", resource="calendar", operation_id="slot", arguments={}
        )

    async def check():
        if boundary == "allowed":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.create_task(submit())
            assert not writes
            return
        if boundary == "reused":
            assert (await submit()).output["id"] == "synthetic-receipt"
        response = await submit()
        assert not response.output and response.reason == "output_withheld"
        assert writes == ["slot"]

    asyncio.run(check())


def test_sqlite_two_event_loops_one_reservation(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    stores = [SQLiteStore(tmp_path / "shared.db") for _ in range(2)]
    start = Barrier(2, timeout=10)
    calls = []

    async def book(call: Invocation) -> dict[str, str]:
        calls.append(call.operation_id)
        await asyncio.sleep(0)
        return {}

    def submit(store: SQLiteStore):
        guard = Guard({"book": Tool(book, lambda _: True)}, store=store)
        session = guard.open_session("one", "fictional")
        guard.grant(session, "book", "calendar", ttl=60)
        start.wait()
        return asyncio.run(
            guard.call(session, "book", resource="calendar", operation_id="slot", arguments={})
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, stores))
    assert calls == ["slot"]
    assert sorted(r.status for r in results) in (["committed", "pending"], ["committed", "reused"])


@pytest.mark.parametrize("failed", ["allowed", "committed", "reused"])
def test_audit_sink_failure_never_redispatches(failed: str) -> None:
    calls = []

    async def save(call: Invocation) -> dict[str, str]:
        calls.append(call.operation_id)
        return {"id": "fictional"}

    def audit(event: Audit) -> None:
        if event.status == failed:
            raise RuntimeError("unavailable sink")

    async def exercise():
        g = Guard({"save": Tool(save, lambda _: True, frozenset({"id"}))}, audit=audit)
        s = g.open_session("one", "fictional")
        g.grant(s, "save", "slot", ttl=60)
        results = [
            await g.call(s, "save", resource="slot", operation_id="same", arguments={})
            for _ in range(2)
        ]
        failure = results[int(failed == "reused")]
        assert failure.reason == "audit_unavailable" and not failure.output
        assert failure.status == ("denied" if failed == "allowed" else failed)
        assert calls == ([] if failed == "allowed" else ["same"])

    asyncio.run(exercise())
