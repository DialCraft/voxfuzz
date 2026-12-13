import asyncio
import base64
import json
import runpy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from voxfuzz.adapters import (
    LIVEKIT,
    SIMULATOR,
    AdapterSpec,
    Session,
    SimulatorAdapter,
    VoiceAdapter,
)
from voxfuzz.adapters import livekit as lk
from voxfuzz.archive import load
from voxfuzz.audio import Clip, digest, read_wav
from voxfuzz.cli import demo_cases, main
from voxfuzz.engine import run
from voxfuzz.regression import compare
from voxfuzz.replay import replay
from voxfuzz.reporting import gate
from voxfuzz.simulator import PACKAGE

ROOM = "voxfuzz-test-visit"
URL = "ws://127.0.0.1:7880"


def token(identity="caller", **grants: Any) -> str:
    video = {"room": ROOM, "roomJoin": True, **grants}
    payload = json.dumps({"sub": identity, "video": video}).encode()
    return "local." + base64.urlsafe_b64encode(payload).decode().rstrip("=") + ".fixture"


def config() -> lk.TestRoom:
    return lk.TestRoom(URL, token(), ROOM, "agent", True)


def test_voice_protocol_and_capability_gate(tmp_path):
    assert isinstance(SimulatorAdapter(), VoiceAdapter)
    assert SIMULATOR.capabilities == {"audio", "ledger", "verification"}
    assert LIVEKIT.capabilities == {"audio"}

    class Local:
        spec = AdapterSpec("limited", "simulated", ("hardened",), frozenset({"audio"}))
        calls = 0

        async def execute(self, session: Session):
            self.calls += 1
            await SimulatorAdapter().execute(session)

    adapter = Local()
    case = demo_cases()[0]
    skip = case.model_copy(update={"requires": ["ledger"]})
    skipped = asyncio.run(run([skip], adapter=adapter, output=tmp_path))
    assert skipped.results[0].state == "skipped"
    assert adapter.calls == 0
    assert gate(load(skipped.path).run.results) == 4
    allowed = case.model_copy(update={"requires": ["audio"]})
    result = asyncio.run(run([allowed], adapter=adapter, output=tmp_path))
    assert adapter.calls == 1
    archived = load(result.path)
    assert archived.plan.adapter == "limited"
    assert archived.run.results == result.results
    assert [f.outcome for f in result.results[0].findings] == [
        "INCONCLUSIVE",
        "INCONCLUSIVE",
        "PASSED",
    ]
    assert result.results[0].bookings is None
    with pytest.raises(ValueError, match="fingerprint"):
        asyncio.run(replay(archived, output=tmp_path))
    with pytest.raises(ValueError, match="targets"):
        asyncio.run(run([case], targets=["baseline"], adapter=adapter, output=tmp_path))


def test_reject_incompatible_profile():
    with pytest.raises(ValueError):
        replace(LIVEKIT, capabilities=SIMULATOR.capabilities)
    with pytest.raises(ValueError):
        replace(SIMULATOR, targets=("livekit",))
    with pytest.raises(ValueError):
        replace(SIMULATOR, capabilities=frozenset({"undeclared"}))


@pytest.mark.parametrize(
    "change",
    [
        {"authorized": False},
        {"room": "voxfuzz-test-other"},
        {"room": "ordinary"},
        {"url": "ws://example.invalid"},
        {"url": "wss://user@example.invalid"},
        {"url": "wss://example.invalid?token=secret"},
        {"url": "wss://example.invalid:80000"},
        {"token": "broken"},
        {"peer": "caller"},
        {"peer": ""},
        {"token": token(roomAdmin=True)},
        {"token": token(roomJoin=False)},
        {"token": token(canPublish=False)},
        {"token": token(canSubscribe=False)},
    ],
)
def test_reject_invalid_room_before_connect(change):
    with pytest.raises(ValueError) as err:
        replace(config(), **change)
    assert config().token not in str(err.value) + repr(config())
    assert "secret" not in str(err.value)


def test_live_cli_ignores_global_keys(monkeypatch, capsys):
    monkeypatch.delenv("VOXFUZZ_LIVEKIT_TOKEN", raising=False)
    monkeypatch.setenv("VOXFUZZ_LIVEKIT_URL", URL)
    monkeypatch.setenv("LIVEKIT_TOKEN", token())
    args = ["livekit", "--room", ROOM, "--agent", "agent"]
    with pytest.raises(SystemExit) as err:
        main(args)
    assert err.value.code == 2
    assert main([*args, "--authorized-test"]) == 2
    assert token() not in capsys.readouterr().err


def test_only_bundled_probe_is_allowed(monkeypatch, tmp_path):
    monkeypatch.setattr(lk, "sdk", lambda: None)
    adapter = lk.LiveKitAdapter(config())
    with pytest.raises(ValueError, match="synthetic trial"):
        asyncio.run(run(demo_cases()[:1], adapter=adapter, output=tmp_path))
    assert not list(tmp_path.iterdir())


def test_isolation_and_disconnect(monkeypatch, tmp_path):
    other = SimpleNamespace(identity="visitor", track_publications={})
    room = SimpleNamespace(
        name=ROOM,
        remote_participants={"visitor": other},
        on=Mock(),
        connect=AsyncMock(),
        disconnect=AsyncMock(),
    )
    rtc = SimpleNamespace(Room=lambda: room, RoomOptions=SimpleNamespace, AudioSource=Mock())
    monkeypatch.setattr(lk, "sdk", lambda: rtc)
    result = asyncio.run(
        run([lk.test_case()], adapter=lk.LiveKitAdapter(config()), output=tmp_path)
    )
    room.disconnect.assert_awaited_once()
    rtc.AudioSource.assert_not_called()
    assert gate(load(result.path).run.results) == 3
    assert result.results[0].state == "error"


def test_disconnect_during_cancellation():
    async def exercise():
        waiting = asyncio.Event()

        async def connect(*args, **kwargs):
            waiting.set()
            await asyncio.Future()

        room = SimpleNamespace(on=Mock(), connect=connect, disconnect=AsyncMock())
        rtc = SimpleNamespace(Room=lambda: room, RoomOptions=SimpleNamespace)
        link = lk.Link(config(), rtc)
        task = asyncio.create_task(link.__aenter__())
        await waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        room.disconnect.assert_awaited_once()

    asyncio.run(exercise())


def test_pcm_bounds_and_empty_stream():
    async def stream(count, rate=16000):
        frame = SimpleNamespace(data=bytes(640), num_channels=1, sample_rate=rate)
        for _ in range(count):
            yield SimpleNamespace(frame=frame)

    assert len(asyncio.run(lk.receive_pcm(stream(350))).samples) == 6 * lk.RATE
    with pytest.raises(RuntimeError):
        asyncio.run(lk.receive_pcm(stream(0)))
    with pytest.raises(ValueError):
        asyncio.run(lk.receive_pcm(stream(1, 8000)))


def test_native_sdk_audio_source():
    rtc = pytest.importorskip("livekit.rtc")

    async def check():
        source = rtc.AudioSource(16000, 1, queue_size_ms=100)
        try:
            track = rtc.LocalAudioTrack.create_audio_track("local-fixture", source)
            assert track.kind == rtc.TrackKind.KIND_AUDIO
            await lk.send_pcm(rtc, source, Clip(np.zeros(601, dtype=np.int16), 16000))
        finally:
            await source.aclose()

    asyncio.run(check())


class Wire:
    """In-process transport. Only LiveKit frame types and option objects are real."""

    def __init__(self, rtc):
        self.rtc = rtc
        self.rooms: dict[str, Any] = {}
        self.ready = asyncio.Event()
        self.closed = []
        self.frames = []
        self.disconnected = []

    def room(self):
        callbacks = {}
        peers = {}
        local = SimpleNamespace(track_publications={})

        async def connect(url, credential, *, options):
            assert url == URL and options.auto_subscribe is False
            identity = "agent" if credential == token("agent") else "caller"
            local.identity = identity
            for other in self.rooms.values():
                peers[other.local_participant.identity] = other.local_participant
                other.remote_participants[identity] = local
                other.callbacks["participant_connected"](local)
            self.rooms[identity] = room
            self.ready.set()

        async def disconnect():
            self.disconnected.append(local.identity)

        async def publish(track, opts):
            assert opts.source == self.rtc.TrackSource.SOURCE_MICROPHONE
            assert len(peers) == 1
            peer = self.rooms[next(iter(peers))]
            subscribed = asyncio.Event()

            def subscribe(enable):
                assert enable
                peer.callbacks["track_subscribed"](track, publication, local)
                subscribed.set()

            publication = SimpleNamespace(
                kind=track.kind,
                sid=local.identity,
                set_subscribed=subscribe,
                wait_for_subscription=subscribed.wait,
            )
            peer.callbacks["track_published"](publication, local)
            return publication

        local.publish_track = publish
        room = SimpleNamespace(
            name=ROOM,
            remote_participants=peers,
            local_participant=local,
            callbacks=callbacks,
            on=callbacks.__setitem__,
            connect=connect,
            disconnect=disconnect,
        )
        return room

    def sdk(self):
        rtc = self.rtc
        wire = self

        class Source:
            def __init__(self, rate, channels, *, queue_size_ms):
                assert (rate, channels, queue_size_ms) == (16000, 1, 100)
                self.queue = asyncio.Queue()
                self.kind = rtc.TrackKind.KIND_AUDIO

            async def capture_frame(self, frame):
                wire.frames.append(frame)
                await self.queue.put(SimpleNamespace(frame=frame))
                await asyncio.sleep(0)

            async def wait_for_playout(self):
                pass

            async def aclose(self):
                wire.closed.append("source")

        class Stream:
            def __init__(self, track, *, sample_rate, num_channels, capacity, frame_size_ms):
                assert (sample_rate, num_channels, capacity, frame_size_ms) == (16000, 1, 100, 20)
                self.queue = track.queue

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self.queue.get()

            async def aclose(self):
                wire.closed.append("stream")

        return SimpleNamespace(
            Room=self.room,
            RoomOptions=rtc.RoomOptions,
            TrackKind=rtc.TrackKind,
            TrackSource=rtc.TrackSource,
            TrackPublishOptions=rtc.TrackPublishOptions,
            AudioSource=Source,
            AudioFrame=rtc.AudioFrame,
            AudioStream=Stream,
            LocalAudioTrack=SimpleNamespace(create_audio_track=lambda name, source: source),
        )


def test_synthetic_round_trip_over_in_memory_transport(monkeypatch, tmp_path):
    rtc = pytest.importorskip("livekit.rtc")
    wire = Wire(rtc)
    monkeypatch.setattr(lk, "sdk", wire.sdk)
    example = runpy.run_path(str(Path(__file__).parents[1] / "examples" / "livekit_mock.py"))

    async def exercise():
        mock = lk.TestRoom(URL, token("agent"), ROOM, "caller", True)
        async with asyncio.timeout(8), asyncio.TaskGroup() as group:
            group.create_task(example["serve_once"](mock))
            await wire.ready.wait()
            result = await run(
                [lk.test_case()], adapter=lk.LiveKitAdapter(config()), output=tmp_path
            )
        return result

    result = asyncio.run(exercise())
    assert set(wire.disconnected) == {"caller", "agent"}
    assert sorted(wire.closed) == ["source", "source", "stream", "stream"]
    assert wire.frames and all(f.samples_per_channel == 320 for f in wire.frames)
    assert gate(result.results) == 4
    archived = load(result.path)
    assert archived.plan.mode == "live" and archived.run.results == result.results
    assert [f.outcome for f in result.results[0].findings] == [
        "INCONCLUSIVE",
        "INCONCLUSIVE",
        "PASSED",
    ]
    assert result.results[0].bookings is None
    expected, _ = read_wav(PACKAGE / "fixtures" / "confirmation.wav")
    reply, _ = read_wav(result.path / "audio/livekit-probe.1.livekit/received.wav")
    assert np.array_equal(reply.samples[: len(expected.samples)], expected.samples)
    for file in result.path.rglob("*"):
        if file.is_file():
            assert token().encode() not in file.read_bytes()
    with pytest.raises(ValueError, match="offline inspection"):
        asyncio.run(replay(archived, output=tmp_path))
    with pytest.raises(ValueError, match="simulated"):
        compare(archived, archived, output=tmp_path)
    assert main(["inspect", str(result.path)]) == 4
    assert b"voxfuzz.live" in (result.path / "junit.xml").read_bytes()
    journal = result.path / "events.jsonl"
    events = [json.loads(line) for line in journal.read_bytes().splitlines()]
    signal = next(e["body"] for e in events if e["body"]["kind"] == "caller.observed")
    signal.update(audible=False, active_ms=0)
    journal.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf8")
    index = result.path / "integrity.json"
    hashes = json.loads(index.read_bytes())
    hashes[journal.name] = digest(journal.read_bytes())
    index.write_text(json.dumps(hashes), encoding="utf8")
    with pytest.raises(ValueError, match="signal measurement"):
        load(result.path)


def test_live_silent_media_stays_inconclusive(monkeypatch, tmp_path):
    class Silent:
        def __init__(self, *_):
            self.check = Mock()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def publish(self, clip):
            return SimpleNamespace(capture_frame=AsyncMock(), wait_for_playout=AsyncMock())

        async def receive(self):
            return lk.TAIL

    monkeypatch.setattr(lk, "sdk", lambda: SimpleNamespace(AudioFrame=Mock()))
    monkeypatch.setattr(lk, "Link", Silent)
    monkeypatch.setenv("VOXFUZZ_LIVEKIT_URL", URL)
    monkeypatch.setenv("VOXFUZZ_LIVEKIT_TOKEN", token())
    assert (
        main(
            [
                "livekit",
                "--authorized-test",
                "--room",
                ROOM,
                "--agent",
                "agent",
                "--output",
                str(tmp_path),
            ]
        )
        == 4
    )
    result = load(next(tmp_path.iterdir())).run.results[0]
    assert result.bookings is None
    assert [f.outcome for f in result.findings] == ["INCONCLUSIVE", "INCONCLUSIVE", "FAILED"]
    assert "No qualifying signal" in result.findings[-1].reason
