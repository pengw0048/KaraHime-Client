"""Exercise the example without MLX, model downloads or access to the user's credentials."""
import json
import socket
import threading
import time

import uvicorn

from examples.reference_server.login import login
from examples.reference_server.server import create_app, lyrics
from karoki import cloud_result, cloud_song, lyric_pack
from karoki.lyric_search_contract import sources_from_metadata
from karoki.lyrics import parse_lrc
from karoki.policy_client import RemotePolicy
from karoki.subscription_client import FileCredentialStore, SubscriptionClient


def test_first_timed_candidate_only():
    plain = {"text": "Plain", "start_ms": 0, "end_ms": 9000, "timing_source": "untimed_library_text"}
    skip = [{"kind": "lrclib_plain", "lines": [plain]},
            {"kind": "youtube_music_lrc", "lines": [plain]},
            {"kind": "provider_subtitle", "lines": [{"text": "Missing end", "start_ms": 100}]}]
    assert lyrics({"candidates": skip})["status"] == "unavailable"
    timed = {"kind": "kugou_lrc", "lines": parse_lrc("[00:01]First\n[00:04]Second", 9)}
    later = {"kind": "provider_subtitle", "lines": parse_lrc("[00:00]Later", 9)}
    result = lyrics({"candidates": [*skip, timed, later]})
    assert result["status"] == "provisional"
    assert result["lines"] == [{"text": "First", "start_ms": 1000, "end_ms": 4000},
                               {"text": "Second", "start_ms": 4000, "end_ms": 9000}]
    assert lyrics({"candidates": [later]})["source"]["kind"] == "provider_subtitle"


def test_client_round_trip(tmp_path):
    def separate(audio, output):
        assert audio.read_bytes() == b"song"
        output.write_bytes(b"accompaniment")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(tmp_path, separate, origin)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(.01)
            client = SubscriptionClient(origin, store=FileCredentialStore(origin, tmp_path / "credentials"))
            login(client)
            policy = RemotePolicy(origin, client.token)
            assert policy.lyric_search_plan(sources_from_metadata("Song", {}))["candidates"] == []
            auth = dict(base_url=origin, token=client.token())
            version = cloud_song.current_version(**auth)
            options = dict(**auth, progress=lambda *_: None, check_cancelled=lambda: None)
            audio, pack = tmp_path / "song", tmp_path / "pack"
            audio.write_bytes(b"song")
            timed = {"kind": "lrclib_lrc", "lines": parse_lrc("[00:01]Demo", 10)}
            for candidates in ([timed], []):
                sources = {"duration": 10, "candidates": candidates}
                pack.write_bytes(lyric_pack.encode(lyric_pack.build("Song", {}, sources, tmp_path)))
                body, _ = cloud_song.upload_inputs(audio, pack, **options)
                job = cloud_song.compute(body, **options)
                out = tmp_path / ("timed" if candidates else "missing")
                result = cloud_song.download_result(body, job, out, **options)
                assert result["version"] == version
                cloud_result.install(out, media={}, version=version, **body)
                assert cloud_result.saved(out) and cloud_result.learning(out) is None
                assert (out / "instrumental.opus").read_bytes() == b"accompaniment"
                if candidates:
                    assert "Demo" in (out / "lyrics.ass").read_text()
                else:
                    assert not (out / "lyrics.ass").exists()
                    assert json.loads((out / "lyrics.json").read_text())["status"] == "unavailable"
            assert client.logout()["logged_out"]
        finally:
            server.should_exit = True
            thread.join(timeout=5)
