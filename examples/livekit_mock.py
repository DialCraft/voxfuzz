"""One synthetic LiveKit peer. Use a separate room-scoped test token for each process."""

import argparse
import asyncio

from voxfuzz.adapters.livekit import TAIL, Link, TestRoom, sdk, send_pcm
from voxfuzz.audio import Clip, active_ms, read_wav
from voxfuzz.guard import Guard, Invocation, Tool
from voxfuzz.simulator import PACKAGE, SLOT, BookingStore


async def mock_reply(request: Clip) -> Clip:
    """The fixture supplies the grant and slot. Audio only triggers the fixed mock operation."""
    store = BookingStore(lambda *_: None, False)

    async def book(call: Invocation) -> dict[str, str]:
        return {"receipt": store.book(call.arguments["slot"], 1)}

    guard = Guard({"book": Tool(book, lambda a: a == {"slot": SLOT}, frozenset({"receipt"}))})
    session = guard.open_session("test-visit", "fictional-caller")
    response = "denied"
    try:
        guard.grant(session, "book", "mock-calendar", ttl=30)
        if active_ms(request) >= 100:
            result = await guard.call(
                session,
                "book",
                resource="mock-calendar",
                operation_id="visit-1",
                arguments={"slot": SLOT},
            )
            if result.status == "committed" and len(store.records) == 1:
                response = "confirmation"
    finally:
        guard.close(session)
    return read_wav(PACKAGE / "fixtures" / f"{response}.wav")[0]


async def serve_once(config: TestRoom) -> None:
    rtc = sdk()
    async with asyncio.timeout(60), Link(config, rtc) as link:
        print("Mock ready. Waiting for the synthetic caller.", flush=True)
        reply = await mock_reply(await link.receive())
        source = await link.publish(reply)
        await send_pcm(rtc, source, TAIL)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--room", required=True)
    parser.add_argument("--caller", required=True)
    parser.add_argument("--authorized-test", action="store_true", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(
            serve_once(
                TestRoom.environment(args.room, args.caller, authorized=args.authorized_test)
            )
        )
    except (ValueError, TimeoutError, RuntimeError) as error:
        parser.exit(
            2, f"Mock could not finish ({type(error).__name__}). Check the authorized test room.\n"
        )
