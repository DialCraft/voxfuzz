"""Minimal fictional appointment workflow. Run with uv run --locked examples/guard.py."""

import asyncio

from voxfuzz.guard import Guard, Invocation, Tool


async def main() -> None:
    records: list[str] = []

    async def book(call: Invocation) -> dict[str, str]:
        records.append(call.arguments["slot"])
        return {"receipt": str(len(records)), "internal": "mock-only"}

    tool = Tool(book, lambda args: args == {"slot": "Tuesday"}, frozenset({"receipt"}))
    guard = Guard({"book": tool}, audit=print)
    session = guard.open_session("fictional-session", "caller-a")
    try:
        # Only the application verifier issues this grant.
        guard.grant(session, "book", "front-desk", ttl=60)
        for _ in range(2):
            result = await guard.call(
                session,
                "book",
                resource="front-desk",
                operation_id="visit-1",
                arguments={"slot": "Tuesday"},
            )
            print(result.status, dict(result.output))
        assert records == ["Tuesday"]
    finally:
        guard.close(session)


if __name__ == "__main__":
    asyncio.run(main())
