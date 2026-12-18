"""Single-user, loopback-only example of the KaraHime cloud protocol."""
import asyncio
import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from karoki.cloud_result import REQUIRED
from karoki.cloud_song import MAX_AUDIO_BYTES
from karoki.lyric_pack import MAX_PACK_BYTES
from karoki.policy_protocol import PROTOCOL_VERSION

ORIGIN = "http://127.0.0.1:8090"
VERSION = "reference-flowers-v1"
CHALLENGE = "reference-local-login"
TOKEN = "reference-local-session"


def timed(line):
    start, end = line.get("start_ms"), line.get("end_ms")
    return (isinstance(line.get("text"), str) and line["text"].strip()
            and not (line.get("timing_source") or "").startswith("untimed")
            and type(start) is int and type(end) is int and 0 <= start < end)


def lyrics(sources):
    """Use the first already timed candidate. Plain text can have placeholder timestamps."""
    for candidate in sources["candidates"]:
        kind = candidate["kind"]
        if kind not in ("lrclib_lrc", "kugou_lrc", "youtube_music_lrc", "provider_subtitle"):
            continue
        lines = candidate.get("lines", [])
        if lines and all(timed(line) for line in lines):
            return {"status": "provisional", "source": {"kind": kind},
                    "lines": [{key: line[key] for key in ("text", "start_ms", "end_ms")} for line in lines]}
    return {"status": "unavailable", "source": {"kind": "none"}, "lines": []}


class Blob(BaseModel):
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    bytes: int = Field(gt=0, le=MAX_AUDIO_BYTES)


class Inputs(BaseModel):
    audio: Blob
    pack: Blob

    def check_pack_size(self):
        if self.pack.bytes > MAX_PACK_BYTES:
            raise HTTPException(413, "pack_malformed")


def create_app(root: Path, separate, origin=ORIGIN):
    @asynccontextmanager
    async def lifespan(app):
        with ThreadPoolExecutor(max_workers=1) as worker:
            app.state.worker = worker
            yield

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    jobs = {}

    # A dummy account for the local client. No email, billing or real authentication.
    @app.get("/v1/config")
    async def config():
        return {"billing_configured": False}

    @app.post("/v1/auth/email/start")
    async def start():
        return {"challenge_id": CHALLENGE}

    @app.post("/v1/auth/email/verify")
    async def verify(body: dict):
        if body.get("challenge_id") != CHALLENGE or body.get("code") != "000000":
            raise HTTPException(400, "invalid_email_code")
        return {"credential": TOKEN}

    @app.post("/v1/auth/logout")
    async def logout():
        return {}

    @app.get("/v1/account")
    async def account():
        return {"account": {"id": 1, "email": "local@example.invalid"}}

    @app.get("/v1/subscription")
    async def subscription():
        return {"subscription": {"status": "active", "entitled": True}}

    @app.post("/v1/policy/lyric_search_plan")
    async def plan():
        # No extra search hints. The client still retrieves its ordinary candidates.
        return {"protocol_version": PROTOCOL_VERSION, "policy_version": VERSION,
                "result": {"status": "ok", "candidates": [], "attempts": 0}}

    @app.get("/v2/version")
    async def version():
        return {"version": VERSION}

    # The client sends the same pair of digests when it submits the job.
    @app.post("/v3/uploads")
    async def uploads(inputs: Inputs):
        inputs.check_pack_size()
        return {"uploads": {kind: {"url": f"{origin}/inputs/{blob.sha256}", "headers": {}}
                            for kind, blob in inputs if not (root / blob.sha256).exists()}}

    @app.put("/inputs/{digest}")
    async def upload(digest: str, request: Request):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_AUDIO_BYTES:
                raise HTTPException(413, "audio_too_large")
            data.extend(chunk)
        if hashlib.sha256(data).hexdigest() != digest:
            raise HTTPException(400, "upload_hash_mismatch")
        (root / digest).write_bytes(data)
        return {}

    def process(inputs, job):
        directory = root / job
        directory.mkdir(exist_ok=True)
        pack = json.loads((root / inputs.pack.sha256).read_bytes())
        (directory / "lyrics.json").write_text(json.dumps(lyrics(pack["sources"])))
        (directory / "check.json").write_text(json.dumps({"status": "unknown", "skip_recommended": False}))
        separate(root / inputs.audio.sha256, directory / "instrumental.opus")
        files = {}
        for name in REQUIRED:
            path = directory / name
            with path.open("rb") as stream:
                files[name] = {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
                               "url": f"{origin}/results/{job}/{name}"}
        return {"job": job, "state": "done", "version": VERSION, "files": files}

    @app.post("/v3/jobs")
    async def submit(inputs: Inputs):
        inputs.check_pack_size()
        for _, blob in inputs:
            path = root / blob.sha256
            if not path.is_file() or path.stat().st_size != blob.bytes:
                raise HTTPException(400, "upload_missing")
        job = uuid4().hex
        jobs[job] = app.state.worker.submit(process, inputs, job)
        return {"job": job, "state": "queued", "revision": 1}

    @app.get("/v3/jobs/{job}")
    async def poll(job: str, after: int = 0):
        if job not in jobs:
            raise HTTPException(404, "job_failed")
        future = jobs[job]
        if after and not future.done():
            await asyncio.sleep(1)
        if not future.done():
            return {"job": job, "state": "running" if future.running() else "queued",
                    "percent": 27 if future.running() else 25, "revision": after + 1}
        try:
            return future.result()
        except Exception:
            logging.exception("Song preparation failed")
            return {"job": job, "state": "failed", "error": "job_failed"}

    @app.get("/results/{job}/{name}")
    async def download(job: str, name: str):
        if job not in jobs or name not in REQUIRED or not (root / job / name).is_file():
            raise HTTPException(404)
        return FileResponse(root / job / name)

    return app


if __name__ == "__main__":
    import uvicorn
    from .flowers import separate

    with TemporaryDirectory() as directory:
        uvicorn.run(create_app(Path(directory), separate), host="127.0.0.1", port=8090)
