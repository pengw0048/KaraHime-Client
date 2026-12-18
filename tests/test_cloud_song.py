import hashlib

import pytest
import requests

from karoki import cloud_song


class Response:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code, self.body, self.content = status, body, content

    def json(self):
        if self.body is None:
            raise ValueError
        return self.body

    def iter_content(self, size):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False


class Service:
    """Sign inputs first and supply the specified admission and poll responses."""

    def __init__(self, first, polls=()):
        self.first, self.polls, self.calls, self.stages = first, list(polls), [], []

    def request(self, method, url, json=None, headers=None, **_):
        self.calls.append((method, url.split("/", 4)[4]))
        if url.endswith("/v3/uploads"):
            if self.first.body and self.first.body.get("state") == "starting":
                return Response(body={"state": "upload", "uploads": {}})
            return self.first
        if url.endswith("/v3/jobs"):
            if self.first.body.get("state") == "starting":
                return self.first
            return Response(body={"job": "j1", "state": "starting", "revision": "starting.25"})
        assert method != "DELETE"
        answer = self.polls.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def put(self, url, data=None, headers=None, **_):
        self.calls.append(("PUT", url, len(data.read()), headers["Content-Length"]))
        return Response()

    def get(self, url, **_):
        return Response(content=url.encode())


def item(url, **change):
    return {"url": url, "bytes": len(url), "sha256": hashlib.sha256(url.encode()).hexdigest()} | change


FILES = {name: item(f"https://r2/{name}") for name in ("instrumental.opus", "vocals.opus", "lyrics.json", "check.json")}


@pytest.fixture
def song(tmp_path):
    (tmp_path / "audio.mka").write_bytes(b"audio")
    (tmp_path / "pack.json").write_bytes(b"{}")
    return tmp_path


def run_song(audio, pack, directory, *, progress=lambda *args: None, check_cancelled=lambda: None, **credentials):
    options = dict(credentials, progress=progress, check_cancelled=check_cancelled)
    body, result = cloud_song.upload_inputs(audio, pack, **options)
    if not result:
        result = cloud_song.compute(body, **options)
    return cloud_song.download_result(body, result, directory, **options)


def prepare(song, service, monkeypatch):
    monkeypatch.setattr(cloud_song, "_session", lambda: service)
    monkeypatch.setattr(cloud_song.time, "sleep", lambda seconds: None)
    return run_song(song / "audio.mka", song / "pack.json", song / "out", base_url="http://api", token="t",
                              progress=lambda stage, fraction=None: service.stages.append(stage))


def test_a_cached_result_is_downloaded_without_uploading(song, monkeypatch):
    service = Service(Response(body={"state": "done", "files": FILES}))
    result = prepare(song, service, monkeypatch)
    assert not (song / "out/vocals.opus").exists()
    assert result["cached"] and service.calls == [("POST", "uploads")]
    assert (song / "out/lyrics.json").read_bytes() == b"https://r2/lyrics.json"
    assert not list((song / "out").glob("*.part")) and set(service.stages) == {"download"}


def test_upload_progress_counts_both_files_without_restarting(song, monkeypatch):
    target = {"url": "https://r2/put", "headers": {}}
    service = Service(Response(body={"job": "j1", "state": "upload",
                                     "uploads": {"audio": target, "pack": target}}),
                      [Response(body={"state": "done", "files": FILES})])
    monkeypatch.setattr(cloud_song, "_session", lambda: service)
    fractions = []

    def read(url, data, **kwargs):
        while data.read(1):
            pass
        return Response()

    service.put = read
    run_song(song / "audio.mka", song / "pack.json", song / "out", base_url="http://api", token="t",
                       progress=lambda stage, fraction=None: fractions.append(fraction) if stage == "upload" else None)
    assert fractions == pytest.approx([n / 7 for n in (0, 1, 2, 3, 4, 5, 5, 6, 7)])


def test_a_new_job_uploads_only_what_is_missing_then_starts_and_waits(song, monkeypatch):
    upload = {"url": "https://r2/put", "headers": {"x-amz-checksum-sha256": "c"}}
    service = Service(Response(body={"job": "j1", "state": "upload", "uploads": {"pack": upload}}),
                      [Response(body={"job": "j1", "state": "running", "revision": "running.25"}),
                       Response(body={"job": "j1", "state": "done", "files": FILES})])
    result = prepare(song, service, monkeypatch)
    assert not result["cached"] and sorted(result["files"]) == sorted(set(FILES) - {"vocals.opus"})
    assert service.calls == [("POST", "uploads"), ("PUT", "https://r2/put", 2, "2"), ("POST", "jobs"),
                             ("GET", "jobs/j1?after=starting.25"), ("GET", "jobs/j1?after=running.25")]
    assert list(dict.fromkeys(service.stages)) == ["upload", "starting", "running", "download"]


@pytest.mark.parametrize("first, polls, code", [
    (Response(402, {"error": "subscription_required"}), [], "subscription_required"),  # the service's own body
    (Response(429, {"error": "daily_limit"}), [], "daily_limit"),
    (Response(401, {"error": "invalid_credential"}), [], "invalid_credential"),
    (Response(500), [], "http_500"),
    (Response(200), [], "service_unreachable"),  # a page that is not the service's
    (Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}), [Response(body={"job": "j1", "state": "failed"})], "job_failed"),
    (Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}), [Response(body={"job": "j1", "state": "failed", "error": "audio_too_long"})],
     "audio_too_long"),
    (Response(body={"state": "done", "files": None}), [], "job_failed"),  # a result the service cannot list
])
def test_a_refusal_or_failed_job_raises_the_services_code(song, monkeypatch, first, polls, code):
    from karoki import subscription_client
    rejected = []
    monkeypatch.setattr(subscription_client, "get_subscription_client", lambda: type("Client", (), {"reject_session": rejected.append}))
    monkeypatch.setattr(cloud_song, "REQUEST_ATTEMPTS", 1)
    monkeypatch.setattr(cloud_song, "RECONNECT_SECONDS", 0)
    with pytest.raises(cloud_song.CloudSongError) as failure:
        prepare(song, Service(first, polls), monkeypatch)
    assert rejected == (["t"] if code == "invalid_credential" else [])
    assert failure.value.code == code and not (song / "out").exists()


def test_audio_over_the_limit_is_refused_before_any_request(song, monkeypatch):
    monkeypatch.setattr(cloud_song, "MAX_AUDIO_BYTES", 4)
    service = Service(None)
    with pytest.raises(cloud_song.CloudSongError, match="audio_too_large"):
        prepare(song, service, monkeypatch)
    assert service.calls == []


def test_a_local_timeout_does_not_cancel_the_job(song, monkeypatch):
    service = Service(Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}), [Response(body={"job": "j1", "state": "running", "revision": "running.25"})])
    monkeypatch.setattr(cloud_song, "JOB_DEADLINE", -1)
    with pytest.raises(cloud_song.CloudSongError, match="job_timeout"):
        prepare(song, service, monkeypatch)
    assert all(call[0] != "DELETE" for call in service.calls)


def test_a_finished_or_failed_job_is_not_cancelled(song, monkeypatch):
    service = Service(Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}), [Response(body={"job": "j1", "state": "failed"})])
    with pytest.raises(cloud_song.CloudSongError):
        prepare(song, service, monkeypatch)
    assert ("DELETE", "jobs/j1") not in service.calls


def test_a_service_that_does_not_answer_is_asked_again_and_then_given_up(song, monkeypatch):
    lost = requests.ConnectionError()
    service = Service(Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}),
                      [lost, Response(503, {"error": "jobs_unavailable"}), Response(body={"job": "j1", "state": "done", "files": FILES})])
    assert sorted(prepare(song, service, monkeypatch)["files"]) == sorted(set(FILES) - {"vocals.opus"}) and "waiting" in service.stages
    monkeypatch.setattr(cloud_song, "REQUEST_ATTEMPTS", 1)
    monkeypatch.setattr(cloud_song, "RECONNECT_SECONDS", 0)
    service = Service(Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}), [lost])
    with pytest.raises(cloud_song.CloudSongError, match="service_unreachable"):
        prepare(song, service, monkeypatch)


@pytest.mark.parametrize("files", [
    FILES | {"lyrics.json": item("https://r2/lyrics.json", sha256="0" * 64)},
    FILES | {"lyrics.json": item("https://r2/lyrics.json", bytes=3)},
])
def test_a_file_that_is_not_what_the_service_recorded_is_not_kept(song, monkeypatch, files):
    with pytest.raises(cloud_song.CloudSongError, match="download_failed"):
        prepare(song, Service(Response(body={"state": "done", "files": files})), monkeypatch)
    assert not (song / "out/lyrics.json").exists() and not list((song / "out").glob("*.part"))


def test_a_result_without_a_file_every_result_has_is_a_failed_job(song, monkeypatch):
    files = {name: value for name, value in FILES.items() if name != "check.json"}
    with pytest.raises(cloud_song.CloudSongError, match="job_failed"):
        prepare(song, Service(Response(body={"state": "done", "files": files})), monkeypatch)
    assert not (song / "out").exists()


def test_long_poll_uses_returned_revision_and_skips_legacy_sleep(song, monkeypatch):
    service = Service(Response(body={"job": "j1", "state": "starting", "revision": "starting.25", "percent": 25}),
                      [Response(body={"state": "running", "revision": "running.51", "percent": 51}),
                       Response(body={"state": "done", "files": FILES})])
    monkeypatch.setattr(cloud_song, "_session", lambda: service)
    monkeypatch.setattr(cloud_song.time, "sleep", lambda _: pytest.fail("Unexpected short poll"))
    events = []
    run_song(song / "audio.mka", song / "pack.json", song / "out", base_url="http://api", token="t",
                       progress=lambda *args: events.append(args))
    assert service.calls[2:] == [("GET", "jobs/j1?after=starting.25"), ("GET", "jobs/j1?after=running.51")]
    assert events[:2] == [("starting", .25), ("running", .51)]


def test_cancel_leaves_compute_running_while_long_poll_is_still_blocked(song, monkeypatch):
    import asyncio
    import threading
    import time

    reading, release = threading.Event(), threading.Event()
    service = Service(Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}))
    request = service.request

    def blocked(method, *args, **kwargs):
        if method == "GET":
            reading.set()
            release.wait(3)
            return Response(body={"state": "done", "files": FILES})
        return request(method, *args, **kwargs)

    def check():
        if reading.is_set():
            raise asyncio.CancelledError

    service.request = blocked
    monkeypatch.setattr(cloud_song, "_session", lambda: service)
    started = time.monotonic()
    try:
        with pytest.raises(asyncio.CancelledError):
            run_song(song / "audio.mka", song / "pack.json", song / "out",
                               base_url="http://api", token="t", check_cancelled=check)
        assert time.monotonic() - started < 1
        assert all(call[0] != "DELETE" for call in service.calls)
    finally:
        release.set()


def test_vocal_reference_survives_without_an_expiring_url(song, monkeypatch):
    key = "b" * 64
    files = FILES | {"vocals.opus": {"separation": key}, "vocals.mp3": item("https://r2/legacy"),
                     "instrumental.mp3": item("https://r2/legacy")}
    service = Service(Response(body={"state": "done", "files": files}),
                      [Response(body=item("https://r2/fresh"))])
    result = prepare(song, service, monkeypatch)
    path = song / "out/vocals.opus"
    assert result["separation"] == key and not path.exists()
    assert not list(path.parent.glob("*.mp3"))
    import os
    stale, active = (path.with_name(f"vocals.opus.{name}.part") for name in ("old", "active"))
    stale.touch()
    active.touch()
    os.utime(stale, (0, 0))
    progress = []
    cloud_song.download_vocals(key, path, progress.append, base_url="http://api", token="t")
    assert service.calls == [("POST", "uploads"), ("GET", f"vocals/{key}")]
    assert not stale.exists() and active.exists()
    assert progress == [0, 1] and path.read_bytes() == b"https://r2/fresh"


def test_cancelled_vocal_download_cleans_only_its_own_partial(song):
    def cancel(_):
        raise InterruptedError

    path = song / "vocals.opus"
    with pytest.raises(InterruptedError):
        cloud_song._download(Service(None), item("https://r2/fresh"), path, cancel)
    assert not path.exists() and not list(song.glob("*.part"))


@pytest.mark.parametrize("cached", [False, True])
def test_expired_result_links_refresh_once_without_redownloading_completed_files(song, monkeypatch, cached):
    done = Response(body={"state": "done", "files": FILES})
    service = Service(done if cached else Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}),
                      [] if cached else [done])
    renewed = Response(body={"state": "done", "files": {
        name: entry | {"url": entry["url"] + "?new"} for name, entry in FILES.items()}})
    reads = []

    def get(url, **kwargs):
        reads.append(url)
        if url.endswith("instrumental.opus"):
            service.first = renewed
            service.polls.append(renewed)
            return Response(403)
        return Response(content=url.split("?")[0].encode())

    service.get = get
    result = prepare(song, service, monkeypatch)
    assert result["cached"] == cached
    assert reads == ["https://r2/check.json", "https://r2/instrumental.opus",
                     "https://r2/instrumental.opus?new", "https://r2/lyrics.json?new"]
    assert service.calls[-1] == (("POST", "uploads") if cached else ("GET", "jobs/j1"))


def test_expired_cache_miss_does_not_create_a_job(song, monkeypatch):
    service = Service(Response(body={"state": "done", "files": FILES}))

    def expired(url, **kwargs):
        service.first = Response(body={"job": "replacement", "state": "upload"})
        return Response(403)

    service.get = expired
    with pytest.raises(cloud_song.CloudSongError, match="download_refused"):
        prepare(song, service, monkeypatch)
    assert service.calls == [("POST", "uploads")] * 2


@pytest.mark.parametrize("code, status, tries", [
    ("capacity_busy", 429, 1), ("daily_limit", 429, 1), ("rate_limited", 429, 14),
    ("bad_input", 400, 1), ("http_500", 500, 3), ("http_503", 503, 14),
    ("upload_failed", None, 3), ("download_failed", None, 3),
])
def test_transport_budget_is_separate_from_capacity(monkeypatch, code, status, tries):
    calls = []
    def fail():
        calls.append(1)
        raise cloud_song.CloudSongError(code, status)
    now = [0.]
    monkeypatch.setattr(cloud_song.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(cloud_song.time, "sleep", lambda dt: now.__setitem__(0, now[0] + dt))
    monkeypatch.setattr(cloud_song.random, "uniform", lambda a, b: (a + b) / 2)
    with pytest.raises(cloud_song.CloudSongError, match=code):
        cloud_song._request(fail, lambda *_: None, lambda: None)
    assert len(calls) == tries


def test_poll_server_error_recovers_without_resubmit_or_delete(song, monkeypatch):
    service = Service(Response(body={"job": "j1", "state": "starting", "revision": "starting.25"}),
                      [Response(500), Response(body={"state": "done", "job": "j1", "files": FILES})])
    prepare(song, service, monkeypatch)
    assert [c[0] for c in service.calls] == ["POST", "POST", "GET", "GET"]
    assert service.calls[-1] == service.calls[-2]
