"""Explicitly authorized, one-turn LiveKit RTC tests. No service credentials or target discovery."""

import asyncio
import base64
import importlib
import json
import os
import re
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import numpy as np

from ..audio import Clip, active_ms
from ..contracts import Gap, Heard, Scenario, Turn
from . import LIVEKIT, Session

RATE = 16000
FRAME = 320
# Keep sending through the receiver's 600 ms quiet window before releasing the track.
TAIL = Clip(np.zeros(40 * FRAME, dtype=np.int16), RATE)


def test_case() -> Scenario:
    return Scenario(
        schema_version=1,
        id="livekit-probe",
        revision=1,
        description="Synthetic visit request sent to an isolated LiveKit test agent. Audio activity only.",
        verified=True,
        expect="book_once",
        requires=["audio"],
        observe_ledger=False,
        timeout_s=30,
    )


@dataclass(frozen=True)
class TestRoom:
    url: str = field(repr=False)
    token: str = field(repr=False)
    room: str
    peer: str
    authorized: bool = False

    def __post_init__(self) -> None:
        if self.authorized is not True or not re.fullmatch(
            r"voxfuzz-test-[A-Za-z0-9_-]{1,64}", self.room
        ):
            raise ValueError("explicit authorization and a voxfuzz-test-* room are required")
        url = urlsplit(self.url)
        try:
            port = url.port
        except ValueError:
            raise ValueError("invalid test endpoint port") from None
        if (
            not url.hostname
            or port == 0
            or any(c.isspace() for c in self.url)
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or url.path not in ("", "/")
            or not (
                url.scheme == "wss"
                or (url.scheme == "ws" and url.hostname in ("localhost", "127.0.0.1", "::1"))
            )
        ):
            raise ValueError(
                "set VOXFUZZ_LIVEKIT_URL to a private test WSS endpoint or loopback WS"
            )
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", self.peer):
            raise ValueError("expected a single test participant identity")
        # Reject configuration mistakes before connecting. LiveKit authenticates the signature.
        try:
            if not self.token or len(self.token) > 16384:
                raise ValueError
            header, body, signature = self.token.split(".")
            if not all(re.fullmatch("[a-zA-Z0-9_-]+", part) for part in (header, body, signature)):
                raise ValueError
            claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
            grant = claims["video"]
            if (
                grant.get("room") != self.room
                or grant.get("roomJoin") is not True
                or not isinstance(claims["sub"], str)
                or not claims["sub"]
                or grant.get("canPublish", True) is not True
                or grant.get("canSubscribe", True) is not True
                or self.peer == claims["sub"]
                or any(grant.get(k) for k in ("roomAdmin", "roomCreate", "roomList", "roomRecord"))
            ):
                raise ValueError
        except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
            raise ValueError(
                "supply a room-scoped VOXFUZZ_LIVEKIT_TOKEN for this test room"
            ) from None

    @classmethod
    def environment(cls, room: str, peer: str, *, authorized: bool) -> "TestRoom":
        return cls(
            os.getenv("VOXFUZZ_LIVEKIT_URL", ""),
            os.getenv("VOXFUZZ_LIVEKIT_TOKEN", ""),
            room,
            peer,
            authorized,
        )


def sdk() -> Any:
    try:
        return importlib.import_module("livekit.rtc")
    except ImportError:
        raise ValueError("install the optional integration with uv sync --extra livekit") from None


async def send_pcm(
    rtc: Any, source: Any, clip: Clip, check: Callable[[], None] | None = None
) -> None:
    if clip.rate != RATE:
        raise ValueError("the LiveKit caller requires a 16 kHz synthetic fixture")
    for start in range(0, len(clip.samples), FRAME):
        if check:
            check()
        data = clip.samples[start : start + FRAME].astype("<i2", copy=False).tobytes()
        await source.capture_frame(rtc.AudioFrame(data.ljust(FRAME * 2, b"\0"), RATE, 1, FRAME))
    await source.wait_for_playout()


async def receive_pcm(stream: Any) -> Clip:
    """Capture up to 6 s, ending after 600 ms of trailing quiet following activity."""
    data = bytearray()
    last_active = 0
    limit = 6 * RATE * 2
    async for item in stream:
        frame = item.frame
        if frame.sample_rate != RATE or frame.num_channels != 1:
            raise ValueError("unexpected remote PCM format")
        block = bytes(frame.data)
        if not block or len(block) > RATE * 2 or len(block) % 2:
            raise ValueError("invalid remote PCM block")
        data.extend(block[: limit - len(data)])
        if np.mean(np.frombuffer(block, dtype="<i2").astype(float) ** 2) > (32768 * 0.01) ** 2:
            last_active = len(data)
        if len(data) >= limit or (last_active and len(data) - last_active >= int(RATE * 1.2)):
            break
    if not data:
        raise RuntimeError("remote track ended without frames")
    return Clip(np.frombuffer(data, dtype="<i2").astype(np.int16), RATE)


class Link:
    """One private participant. Subscribe only to the selected peer's first audio track."""

    def __init__(self, config: TestRoom, rtc: Any):
        self.config = config
        self.rtc = rtc
        self.room = rtc.Room()
        self.stack = AsyncExitStack()
        self.audio = asyncio.get_running_loop().create_future()
        self.unsafe = False
        self.selected: str | None = None

    def _subscribe(self, publication: Any, participant: Any) -> None:
        if participant.identity != self.config.peer:
            self.unsafe = True
        elif self.selected is None and publication.kind == self.rtc.TrackKind.KIND_AUDIO:
            self.selected = publication.sid
            publication.set_subscribed(True)

    def _track(self, track: Any, publication: Any, participant: Any) -> None:
        if (
            participant.identity == self.config.peer
            and publication.sid == self.selected
            and track.kind == self.rtc.TrackKind.KIND_AUDIO
            and not self.audio.done()
        ):
            self.audio.set_result(track)

    def _participant(self, participant: Any) -> None:
        if participant.identity != self.config.peer:
            self.unsafe = True

    def check(self) -> None:
        if self.unsafe or set(self.room.remote_participants) != {self.config.peer}:
            raise RuntimeError("expected an isolated room with only the configured peer")

    async def __aenter__(self) -> "Link":
        self.stack.push_async_callback(self.room.disconnect)
        try:
            self.room.on("track_published", self._subscribe)
            self.room.on("track_subscribed", self._track)
            self.room.on("participant_connected", self._participant)
            await self.room.connect(
                self.config.url,
                self.config.token,
                options=self.rtc.RoomOptions(auto_subscribe=False),
            )
            if self.room.name != self.config.room:
                raise RuntimeError("unexpected room")
            for remote in self.room.remote_participants.values():
                self._participant(remote)
                for publication in remote.track_publications.values():
                    self._subscribe(publication, remote)
            if self.unsafe:
                raise RuntimeError("unexpected participant")
            return self
        except BaseException:
            await self.stack.aclose()
            raise

    async def __aexit__(self, *args: object) -> None:
        await self.stack.aclose()

    async def publish(self, clip: Clip) -> Any:
        self.check()
        source = self.rtc.AudioSource(RATE, 1, queue_size_ms=100)
        self.stack.push_async_callback(source.aclose)
        track = self.rtc.LocalAudioTrack.create_audio_track("voxfuzz-synthetic", source)
        opts = self.rtc.TrackPublishOptions(source=self.rtc.TrackSource.SOURCE_MICROPHONE)
        publisher = await self.room.local_participant.publish_track(track, opts)
        await publisher.wait_for_subscription()
        self.check()
        await send_pcm(self.rtc, source, clip, self.check)
        self.check()
        return source

    async def receive(self) -> Clip:
        track = await self.audio
        self.check()
        stream = self.rtc.AudioStream(
            track, sample_rate=RATE, num_channels=1, capacity=100, frame_size_ms=20
        )
        self.stack.push_async_callback(stream.aclose)
        result = await receive_pcm(stream)
        if self.unsafe:
            raise RuntimeError("unexpected participant")
        return result


class LiveKitAdapter:
    spec = LIVEKIT

    def __init__(self, config: TestRoom):
        self.config = config
        self._rtc = sdk()

    async def execute(self, session: Session) -> None:
        if session.scenario != test_case():
            raise ValueError("only the bundled test request is permitted")
        request = session.fixtures["request"]
        async with Link(self.config, self._rtc) as link:
            source = await link.publish(request.clip)
            session.emit(request.event(True), 1)
            session.emit(Turn(kind="turn.request", text=request.text), 1)
            # Listen during the quiet tail so an immediate response is not lost.
            async with asyncio.TaskGroup() as group:
                group.create_task(send_pcm(self._rtc, source, TAIL, link.check))
                captured = group.create_task(link.receive())
            reply = captured.result()
        recording = session.save_reply(reply)
        session.emit(recording.event(False), 1)
        ms = active_ms(reply)
        session.emit(Heard(audible=ms >= 100, active_ms=ms), 1)
        session.emit(
            Gap(reason="No trusted verification or business ledger on an RTC connection"), 0
        )
