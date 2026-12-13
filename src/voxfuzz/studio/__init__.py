"""Read-only, loopback-only Studio. The browser has no execution or upload endpoints."""

import json
import re
import secrets
import socket
import threading
import webbrowser
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ..archive import Manifest, Plan, _read, load
from ..audio import MAX_BYTES, digest
from ..contracts import parse_json

ASSETS = Path(__file__).with_name("assets")
ID = re.compile("[0-9a-f]{32}")
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; media-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Permissions-Policy": "microphone=(), camera=(), geolocation=()",
}


def directory(root: Path, run_id: str) -> Path:
    if not ID.fullmatch(run_id):
        raise ValueError("invalid recording ID")
    path = root / run_id
    if not path.is_dir() or path.is_symlink() or path.resolve() != path:
        raise ValueError("invalid recording directory")
    return path


def _pair_key(plan: Plan, files: dict[str, str]) -> str | None:
    """Pair opposite single targets only when the scenarios, seeds and audio agree."""
    if plan.mode != "simulated" or len(plan.targets) != 1:
        return None
    inputs = plan.model_dump(exclude={"targets", "adapter"})
    inputs["audio"] = {name: sha for name, sha in files.items() if name.endswith(".wav")}
    return digest(json.dumps(inputs, sort_keys=True, allow_nan=False).encode())


def _summary(folder: Path) -> dict[str, Any]:
    hashes = parse_json(_read(folder, "integrity.json", 256 * 1024))
    manifest = _read(folder, "manifest.json", 16384)
    plan = _read(folder, "plan.json", 8_000_000)
    if (
        not isinstance(hashes, dict)
        or hashes.get("manifest.json") != digest(manifest)
        or hashes.get("plan.json") != digest(plan)
    ):
        raise ValueError("metadata mismatch")
    meta = Manifest.model_validate(parse_json(manifest))
    p = Plan.model_validate(parse_json(plan))
    if folder.name != meta.run_id or p.mode != meta.mode:
        raise ValueError("inconsistent run")
    datetime.fromisoformat(meta.started_at)
    ids = list(dict.fromkeys(t.scenario.id for t in p.trials))
    return {
        "id": meta.run_id,
        "mode": meta.mode,
        "state": meta.state,
        "started": meta.started_at,
        "cases": ids,
        "demo": p.is_demo(),
        "sessions": len(p.targets) * len(p.trials),
        "targets": list(p.targets),
        "pair_key": _pair_key(p, hashes),
    }


def _details(folder: Path) -> tuple[dict[str, Any], dict[str, str]]:
    a = load(folder)
    if a.manifest.run_id != folder.name:
        raise ValueError("recording identity mismatch")
    media = {}
    sessions = []
    plans = {(t.scenario.id, t.trial): t for t in a.plan.trials}
    for result in a.run.results:
        trial = plans[result.scenario, result.trial]
        events = a.events[result.session_id]
        for e in events:
            if e.body.kind == "audio.delivered":
                media[e.body.sha256] = e.body.file
        if a.plan.mode == "simulated":
            media[trial.source.sha256] = trial.source.file
        sessions.append(
            {
                **result.summary(),
                "events": [e.model_dump() for e in events],
                "findings": [f.model_dump() for f in result.findings],
                "scenario_data": trial.scenario.model_dump(),
                "seed": str(trial.seed),
                "source": trial.source.model_dump() if a.plan.mode == "simulated" else None,
                "derived": trial.output.model_dump() if a.plan.mode == "simulated" else None,
            }
        )
    return {
        "manifest": a.manifest.model_dump(),
        "sessions": sessions,
        "adapter": a.plan.adapter,
        "replay_mismatch": a.replay_mismatch,
        "pair_key": _pair_key(a.plan, a.audio),
        "capabilities": a.plan.capabilities,
    }, media


def create_app(root: Path, token: str, port: int) -> Starlette:
    root = root.resolve()
    if not token:
        raise ValueError("Studio access token is required")
    host = f"127.0.0.1:{port}"
    cache: OrderedDict[str, dict[str, str]] = OrderedDict()
    lock = threading.Lock()

    def asset(request: Request) -> Response:
        files = {
            "/": ("index.html", "text/html"),
            "/studio.css": ("studio.css", "text/css"),
            "/studio.js": ("studio.js", "text/javascript"),
        }
        name, mime = files[request.url.path]
        return Response((ASSETS / name).read_bytes(), media_type=mime)

    def history(request: Request) -> Response:
        if not root.is_dir():
            return JSONResponse({"runs": [], "unavailable": 0})
        paths = sorted(
            (p for p in root.iterdir() if ID.fullmatch(p.name) and not p.is_symlink()),
            key=lambda p: p.lstat().st_mtime_ns,
            reverse=True,
        )
        runs = []
        skipped = 0
        for path in paths[:150]:
            try:
                runs.append(_summary(directory(root, path.name)))
            except (ValueError, OSError, RuntimeError, OverflowError):
                skipped += 1
        runs.sort(key=lambda r: r["started"], reverse=True)
        return JSONResponse({"runs": runs, "unavailable": skipped})

    def detail(request: Request) -> Response:
        run_id = request.path_params["run_id"]
        summary, media = _details(directory(root, run_id))
        with lock:
            cache[run_id] = media
            cache.move_to_end(run_id)
            if len(cache) > 16:
                cache.popitem(last=False)
        return JSONResponse(summary)

    def audio(request: Request) -> Response:
        run_id = request.path_params["run_id"]
        sha = request.path_params["sha"]
        with lock:
            name = cache.get(run_id, {}).get(sha)
        if not name:
            return Response(status_code=404)
        data = _read(directory(root, run_id), name, MAX_BYTES)
        if digest(data) != sha:
            raise ValueError("recording changed")
        return Response(data, media_type="audio/wav")

    app = Starlette(
        routes=[
            Route("/", asset),
            Route("/studio.js", asset),
            Route("/studio.css", asset),
            Route("/api/runs", history),
            Route("/api/runs/{run_id}", detail),
            Route("/api/audio/{run_id}/{sha}", audio),
        ]
    )
    app.router.redirect_slashes = False

    async def protect(request: Request, call_next: Any) -> Response:
        if (
            request.headers.getlist("host") != [host]
            or request.headers.get("origin", f"http://{host}") != f"http://{host}"
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            return Response(status_code=403, headers=HEADERS)
        if request.method not in ("GET", "HEAD"):
            return Response(status_code=405, headers=HEADERS)
        if request.scope["path"].startswith("/api/") and not secrets.compare_digest(
            request.headers.get("x-voxfuzz-token", "").encode(), token.encode()
        ):
            return Response(status_code=403, headers=HEADERS)
        try:
            response = await call_next(request)
        except (ValueError, OSError, RuntimeError, OverflowError):
            response = JSONResponse(
                {"error": "Recording unavailable or failed validation."}, status_code=422
            )
        response.headers.update(HEADERS)
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=protect)
    return app


def serve(root: Path, port: int = 0, open_browser: bool = True) -> int:
    if not 0 <= port <= 65535:
        raise ValueError("port must be 0 through 65535")
    if root.exists() and not root.is_dir():
        raise ValueError("expected a directory of local runs")
    token = secrets.token_urlsafe(24)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", port))
        port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}/#{token}"
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(root, token, port),
                host="127.0.0.1",
                port=port,
                access_log=False,
                proxy_headers=False,
                server_header=False,
                log_level="error",
                ws="none",
                limit_concurrency=24,
                timeout_keep_alive=3,
            )
        )
        print(
            f"Voxfuzz Audio Studio | Offline inspection\n{url}\nKeep this local link private. Ctrl+C stops Studio.",
            flush=True,
        )
        if open_browser:
            timer = threading.Timer(0.6, lambda: webbrowser.open(url))
            timer.daemon = True
            timer.start()
        server.run(sockets=[listener])
    return 0
