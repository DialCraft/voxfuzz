import asyncio
import json
from pathlib import Path

import httpx
import pytest

from voxfuzz.audio import decode_wav, digest
from voxfuzz.cli import demo_cases, main
from voxfuzz.engine import run
from voxfuzz.studio import create_app

BASE = "http://127.0.0.1:58432"
AUTH = {"x-voxfuzz-token": "temporary"}


def client(root: Path):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(root, "temporary", 58432)), base_url=BASE
    )


def test_studio_access_and_static_files(tmp_path):
    async def exercise():
        async with client(tmp_path) as c:
            for path, mime in [
                ("/", "text/html"),
                ("/studio.css", "text/css"),
                ("/studio.js", "text/javascript"),
            ]:
                r = await c.get(path)
                assert r.status_code == 200 and r.headers["content-type"].startswith(mime)
                assert "default-src 'none'" in r.headers["content-security-policy"]
                assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
                assert r.headers["cache-control"] == "no-store"
                assert "temporary" not in r.text
            for headers in [
                {},
                {"x-voxfuzz-token": "wrong"},
                {**AUTH, "origin": "https://example.invalid"},
                {**AUTH, "host": "example.invalid:58432"},
                {**AUTH, "sec-fetch-site": "cross-site"},
            ]:
                assert (await c.get("/api/runs", headers=headers)).status_code == 403
            assert (await c.get("/api/runs?token=temporary")).status_code == 403
            assert (await c.post("/api/runs", headers=AUTH)).status_code == 405
            assert (await c.get("/manifest.json")).status_code == 404
            assert (await c.get("/api/runs", headers=AUTH)).json() == {"runs": [], "unavailable": 0}
            assert (await c.get("/api/runs/%2e%2e", headers=AUTH)).status_code == 422

    asyncio.run(exercise())


def test_history_checks_evidence_and_wav(tmp_path):
    async def exercise():
        run_dir = (await run([demo_cases()[2]], output=tmp_path)).path
        (tmp_path / "unrelated").mkdir()
        (tmp_path / ("0" * 32)).mkdir()
        async with client(tmp_path) as c:
            c.headers.update(AUTH)
            summary = (await c.get("/api/runs")).json()
            assert summary["unavailable"] == 1
            assert len(summary["runs"]) == 1
            meta = summary["runs"][0]
            assert meta["id"] == run_dir.name and meta["sessions"] == 2
            assert meta["mode"] == "simulated"
            assert meta["cases"] == ["missing-confirmation"]
            uri = "/api/runs/" + run_dir.name
            audio_uri = "/api/audio/" + run_dir.name + "/"
            secret = digest((run_dir / "manifest.json").read_bytes())
            assert (await c.get(audio_uri + secret)).status_code == 404
            detail = (await c.get(uri)).json()
            assert detail["adapter"] == "receptionist"
            before, after = detail["sessions"]
            assert before["checks"]["booking_count"] == "FAILED"
            assert after["checks"]["booking_count"] == "PASSED"
            assert [before["bookings"], after["bookings"]] == [2, 1]
            assert before["seed"] == after["seed"] and isinstance(before["seed"], str)
            findings = {f["check"]: f for f in before["findings"]}
            events = {e["event_id"]: e for e in before["events"]}
            assert [events[e]["body"]["kind"] for e in findings["booking_count"]["evidence"]] == [
                "action.committed",
                "action.committed",
                "ledger.closed",
            ]
            for name in ("source", "derived"):
                media = before[name]
                r = await c.get(audio_uri + media["sha256"])
                assert r.headers["content-type"] == "audio/wav"
                assert digest(r.content) == media["sha256"]
                pcm = decode_wav(r.content)
                assert len(pcm.samples) == media["samples"]
                assert bool(pcm.samples.any()) is (name == "source")
            assert (await c.get(audio_uri + secret)).status_code == 404
            assert (await c.get(audio_uri + "manifest.json")).status_code == 404
            media = before["derived"]
            (run_dir / media["file"]).write_bytes(b"changed since opening")
            assert (await c.get(audio_uri + media["sha256"])).status_code == 422
            assert (await c.get(uri)).status_code == 422

    asyncio.run(exercise())


def test_untrusted_metadata_ignored(tmp_path):
    async def exercise():
        folder = (await run([demo_cases()[-1]], output=tmp_path, targets=["hardened"])).path
        async with client(tmp_path) as c:
            c.headers.update(AUTH)
            uri = "/api/runs/" + folder.name
            session = (await c.get(uri)).json()["sessions"][0]
            assert session["checks"]["booking_count"] == "INCONCLUSIVE"
            manifest = folder / "manifest.json"
            manifest.write_text(json.dumps({"run_id": "forged", "token": "private"}))
            summary = (await c.get("/api/runs")).json()
            assert summary == {"runs": [], "unavailable": 1}
            r = await c.get(uri)
            assert r.status_code == 422 and "private" not in r.text and str(tmp_path) not in r.text

    asyncio.run(exercise())


def test_pair_key_matches_only_equivalent_recordings(tmp_path):
    async def exercise():
        case = demo_cases()[0]
        base = await run([case], targets=["baseline"], output=tmp_path)
        hardened = await run([case], targets=["hardened"], output=tmp_path)
        other = await run(
            [case.model_copy(update={"seed": 93})], targets=["hardened"], output=tmp_path
        )
        async with client(tmp_path) as c:
            c.headers.update(AUTH)
            runs = (await c.get("/api/runs")).json()["runs"]
            keys = {r["id"]: r["pair_key"] for r in runs}
            assert keys[base.path.name] and keys[base.path.name] == keys[hardened.path.name]
            assert keys[base.path.name] != keys[other.path.name]
            for key, expected in keys.items():
                assert (await c.get("/api/runs/" + key)).json()["pair_key"] == expected

    asyncio.run(exercise())


def test_studio_cli(monkeypatch, tmp_path):
    seen = []

    def launch(root, port, browser):
        seen.append((root, port, browser))
        return 0

    assert main(["ui", "--no-browser", "--port", "65536"]) == 2
    monkeypatch.setattr("voxfuzz.studio.serve", launch)
    assert main(["ui", "--no-browser", "--runs", str(tmp_path), "--port", "8080"]) == 0
    assert seen == [(tmp_path, 8080, False)]
    with pytest.raises(ValueError):
        create_app(tmp_path, "", 8080)


def test_history_identifies_only_the_actual_demo(tmp_path):
    async def exercise():
        cases = demo_cases()
        demo = await run(cases, output=tmp_path)
        cases[0] = cases[0].model_copy(update={"seed": 987})
        custom = await run(cases, output=tmp_path)
        async with client(tmp_path) as c:
            rows = (await c.get("/api/runs", headers=AUTH)).json()["runs"]
            assert {r["id"]: r["demo"] for r in rows} == {
                demo.path.name: True,
                custom.path.name: False,
            }

    asyncio.run(exercise())
