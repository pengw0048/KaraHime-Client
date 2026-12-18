import pytest
import sqlite3

from karoki.queue import KaraokeQueue


@pytest.fixture
def queue(tmp_path):
    instance = KaraokeQueue(tmp_path / "queue.sqlite")
    yield instance
    instance.close()


def add(queue, name):
    return queue.enqueue(request_id=name, source="local", url=f"file:///{name}.mp4", title=name)


def prepare(queue, item, assets=("media", "instrumental", "lyrics")):
    for asset in assets:
        queue.set_asset_ready(item["id"], asset)


def test_ready_song_bypasses_unready_head_without_interrupting_current(queue):
    a, b = add(queue, "A"), add(queue, "B")
    prepare(queue, b)
    assert queue.start_next()["id"] == b["id"]
    generation = queue.snapshot()["generation"]

    prepare(queue, a)
    assert queue.start_next()["id"] == b["id"]
    assert queue.snapshot()["generation"] == generation
    assert queue.finish(generation)
    assert queue.snapshot()["current"]["id"] == a["id"]


def test_duplicate_skip_cannot_skip_next_song(queue):
    a, b = add(queue, "A"), add(queue, "B")
    prepare(queue, a)
    prepare(queue, b)
    queue.start_next()
    generation = queue.snapshot()["generation"]

    assert queue.skip(generation)
    assert queue.snapshot()["current"]["id"] == b["id"]
    assert not queue.skip(generation)
    assert not queue.finish(generation)
    assert queue.snapshot()["current"]["id"] == b["id"]


def test_requeue_returns_an_unplayable_current_song_to_its_waiting_position_once(queue):
    a, b = add(queue, "A"), add(queue, "B")
    prepare(queue, a)
    prepare(queue, b)
    queue.start_next()
    generation = queue.snapshot()["generation"]
    queue.set_asset_ready(a["id"], "instrumental", False)

    assert queue.requeue(generation)
    snapshot = queue.snapshot()
    assert snapshot["current"]["id"] == b["id"]
    assert [(item["id"], item["status"]) for item in snapshot["items"]] == [(a["id"], "queued"), (b["id"], "playing")]
    assert not queue.requeue(generation) and not queue.skip(generation)
    assert queue.snapshot()["current"]["id"] == b["id"]
    queue.set_asset_ready(a["id"], "instrumental")
    assert queue.finish(snapshot["generation"])
    assert queue.snapshot()["current"]["id"] == a["id"]


def test_enqueue_request_id_is_idempotent(queue):
    first = add(queue, "A")
    retry = add(queue, "A")
    assert first == retry
    assert len(queue.snapshot()["items"]) == 1
    with pytest.raises(ValueError):
        queue.enqueue(request_id="", source="local", url="a.mp4", title="A")


def test_reused_request_id_cannot_silently_return_another_video(queue):
    original = add(queue, "A")
    with pytest.raises(ValueError, match="different song request"):
        queue.enqueue(request_id="A", source="local", url="file:///B.mp4", title="B")
    assert queue.snapshot()["items"] == [original]


def test_restart_preserves_current_generation_pending_and_request_ids(tmp_path):
    path = tmp_path / "queue.sqlite"
    queue = KaraokeQueue(path)
    a, b = add(queue, "A"), add(queue, "B")
    prepare(queue, b)
    queue.start_next()
    before = queue.snapshot()
    queue.close()

    queue = KaraokeQueue(path)
    try:
        assert queue.snapshot() == before
        assert add(queue, "A")["id"] == a["id"]
        prepare(queue, a)
        assert queue.start_next()["id"] == b["id"]
        assert queue.skip(before["generation"])
        assert queue.snapshot()["current"]["id"] == a["id"]
    finally:
        queue.close()


def test_missing_lyrics_waits_until_completed_preparation_fallback(queue):
    a = add(queue, "A")
    prepare(queue, a, ("media", "instrumental"))
    assert queue.start_next() is None
    assert queue.allow_without_lyrics(a["id"])["ready"]
    assert queue.start_next()["id"] == a["id"]


@pytest.mark.parametrize("assets", [(), ("media",), ("instrumental",), ("lyrics",)])
def test_lyric_fallback_never_bypasses_media_or_instrumental(queue, assets):
    a = add(queue, "A")
    prepare(queue, a, assets)
    assert not queue.allow_without_lyrics(a["id"])["ready"]
    assert queue.start_next() is None


def test_empty_queue_and_completed_queue_stay_idle(queue):
    assert queue.snapshot()["resume"]["volume"] == 100
    assert queue.start_next() is None
    assert not queue.skip(queue.snapshot()["generation"])
    a = add(queue, "A")
    prepare(queue, a)
    queue.start_next()
    generation = queue.snapshot()["generation"]
    assert queue.finish(generation)
    assert queue.snapshot()["current"] is None
    assert not queue.skip(generation)
    assert queue.start_next() is None


def test_ready_items_keep_request_order_and_override_is_per_item(queue):
    a, b = add(queue, "A"), add(queue, "B")
    prepare(queue, a, ("media", "instrumental"))
    prepare(queue, b, ("media", "instrumental"))
    queue.allow_without_lyrics(a["id"])
    assert queue.start_next()["id"] == a["id"]
    queue.finish(queue.snapshot()["generation"])
    assert queue.snapshot()["current"] is None
    prepare(queue, b, ("lyrics",))
    assert queue.start_next()["id"] == b["id"]


def test_priority_changes_only_waiting_order(queue):
    a, b, c = add(queue, "A"), add(queue, "B"), add(queue, "C")
    for item in (a, b, c):
        prepare(queue, item)
    queue.start_next()
    generation = queue.snapshot()["generation"]
    assert queue.prioritize(c["id"])
    assert not queue.prioritize(c["id"])
    assert queue.snapshot()["current"]["id"] == a["id"]
    assert queue.snapshot()["generation"] == generation
    with pytest.raises(ValueError):
        queue.prioritize(a["id"])
    queue.skip(generation)
    assert queue.snapshot()["current"]["id"] == c["id"]


def test_reorder_puts_listed_waiting_songs_first_and_new_songs_last(queue):
    a, b, c, d = add(queue, "A"), add(queue, "B"), add(queue, "C"), add(queue, "D")
    for item in (a, b, c, d):
        prepare(queue, item)
    queue.start_next()
    waiting = lambda: [item["id"] for item in queue.snapshot()["items"] if item["status"] == "queued"]
    # The playing song, an unknown id and a repeat are ignored; D was not listed and stays after the listed songs.
    queue.reorder([c["id"], a["id"], 999, b["id"], c["id"]])
    assert waiting() == [c["id"], b["id"], d["id"]]
    queue.reorder([d["id"], c["id"], b["id"]])
    e = add(queue, "E")
    assert waiting() == [d["id"], c["id"], b["id"], e["id"]]
    assert queue.prioritize(e["id"])
    assert waiting() == [e["id"], d["id"], c["id"], b["id"]]
    assert queue.snapshot()["current"]["id"] == a["id"]


def test_unready_priority_never_blocks_ready_song(queue):
    a, b, c = add(queue, "A"), add(queue, "B"), add(queue, "C")
    prepare(queue, a)
    prepare(queue, c)
    queue.start_next()
    queue.prioritize(b["id"])
    queue.finish(queue.snapshot()["generation"])
    assert queue.snapshot()["current"]["id"] == c["id"]


@pytest.mark.parametrize("mode", ["original", "pure_instrumental"])
def test_priority_survives_reopen_but_playback_controls_and_position_reset(tmp_path, mode):
    path = tmp_path / "queue.sqlite"
    queue = KaraokeQueue(path)
    a, b, c = add(queue, "A"), add(queue, "B"), add(queue, "C")
    for item in (a, b, c):
        prepare(queue, item)
    queue.start_next()
    generation = queue.snapshot()["generation"]
    queue.prioritize(c["id"])
    assert queue.save_playback(generation, position_s=30.25, paused=True, vocal_mode=mode, volume=37)
    assert not queue.save_playback(generation - 1, position_s=0, paused=False, vocal_mode="instrumental", volume=0)
    assert queue.snapshot()["resume"] == {"position_s": 30.25, "paused": True, "vocal_mode": mode, "volume": 37}
    with sqlite3.connect(path) as saved:
        assert not {"position_s", "paused", "vocal_mode", "volume"} & {
            row[1] for row in saved.execute("PRAGMA table_info(playback)")}
    queue.close()
    queue = KaraokeQueue(path)
    try:
        assert queue.snapshot()["resume"] == {"position_s": 0, "paused": False, "vocal_mode": "instrumental", "volume": 100}
        queue.skip(generation)
        assert queue.snapshot()["current"]["id"] == c["id"]
        assert queue.snapshot()["resume"] == {"position_s": 0, "paused": False, "vocal_mode": "instrumental", "volume": 100}
    finally:
        queue.close()


def test_repeated_readiness_flags_do_not_start_write_transactions(queue):
    item = add(queue, "Unchanged flags")
    queue.set_asset_ready(item["id"], "media")
    queue.allow_without_lyrics(item["id"])
    statements = []
    queue._db.set_trace_callback(statements.append)
    changes = queue._db.total_changes

    for _ in range(10):
        assert queue.set_asset_ready(item["id"], "media")["media_ready"]
        assert not queue.set_asset_ready(item["id"], "instrumental", False)["instrumental_ready"]
        assert queue.allow_without_lyrics(item["id"])["allow_without_lyrics"]

    assert queue._db.total_changes == changes
    assert not any(sql.startswith(("UPDATE", "BEGIN IMMEDIATE")) for sql in statements)


def test_legacy_database_playback_controls_are_ignored_and_left_untouched(tmp_path):
    path = tmp_path / "legacy-controls.sqlite"
    queue = KaraokeQueue(path)
    item = add(queue, "Legacy controls")
    prepare(queue, item)
    queue.start_next()
    queue.close()
    with sqlite3.connect(path) as legacy:
        legacy.execute("ALTER TABLE playback ADD COLUMN paused INTEGER NOT NULL DEFAULT 1")
        legacy.execute("ALTER TABLE playback ADD COLUMN vocal_mode TEXT NOT NULL DEFAULT 'original'")
        legacy.execute("ALTER TABLE playback ADD COLUMN volume REAL NOT NULL DEFAULT 37")
    queue = KaraokeQueue(path)
    try:
        snapshot = queue.snapshot()
        assert snapshot["current"]["id"] == item["id"]
        assert snapshot["resume"] == {
            "position_s": 0, "paused": False, "vocal_mode": "instrumental", "volume": 100}
        assert queue.save_playback(snapshot["generation"], position_s=12, paused=True,
                                   vocal_mode="instrumental", volume=42)
        queue.skip(snapshot["generation"])
        assert tuple(queue._db.execute("SELECT paused,vocal_mode,volume FROM playback").fetchone()) == (
            1, "original", 37)
    finally:
        queue.close()


def test_playback_controls_and_clock_update_without_write_transactions(queue):
    item = add(queue, "Unchanged controls")
    prepare(queue, item)
    queue.start_next()
    generation = queue.snapshot()["generation"]
    assert queue.save_playback(generation, position_s=0, paused=False, vocal_mode="original", volume=37)
    statements = []
    queue._db.set_trace_callback(statements.append)
    changes = queue._db.total_changes

    for position in range(1, 101):
        assert queue.save_playback(generation, position_s=position, paused=False,
                                   vocal_mode="original", volume=37)

    assert queue._db.total_changes == changes
    assert not any(sql.startswith(("UPDATE", "BEGIN IMMEDIATE")) for sql in statements)
    assert queue.snapshot()["resume"]["position_s"] == 100
    assert not queue.save_playback(generation - 1, position_s=0, paused=True,
                                   vocal_mode="instrumental", volume=0)
    assert queue.snapshot()["resume"]["position_s"] == 100
    assert queue.save_playback(generation, position_s=101, paused=True, vocal_mode="original", volume=38)
    assert queue._db.total_changes == changes
    assert queue.snapshot()["resume"] == {
        "position_s": 101, "paused": True, "vocal_mode": "original", "volume": 38}


def test_restart_generation_prevents_duplicate_and_stale_skip(queue):
    a, b = add(queue, "A"), add(queue, "B")
    for item in (a, b):
        prepare(queue, item)
    queue.start_next()
    old_generation = queue.snapshot()["generation"]
    assert queue.save_playback(old_generation, position_s=20, paused=True, vocal_mode="original", volume=37)
    assert queue.restart(old_generation)
    assert queue.snapshot()["resume"]["position_s"] == 0
    assert not queue.restart(old_generation)
    assert not queue.skip(old_generation)
    assert queue.snapshot()["generation"] == old_generation + 1
    assert queue.snapshot()["current"]["id"] == a["id"]


@pytest.mark.parametrize("saved_position", [None, 81.75])
def test_existing_database_migrates_without_resuming_or_losing_current_song(tmp_path, saved_position):
    path = tmp_path / "previous.sqlite"
    with sqlite3.connect(path) as previous:
        previous.executescript("""
            CREATE TABLE queue_items (
                id INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
                url TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
                media_ready INTEGER NOT NULL DEFAULT 0, instrumental_ready INTEGER NOT NULL DEFAULT 0,
                lyrics_ready INTEGER NOT NULL DEFAULT 0, allow_without_lyrics INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE playback (id INTEGER PRIMARY KEY, current_item_id INTEGER, generation INTEGER NOT NULL DEFAULT 0);
            INSERT INTO queue_items VALUES (1,'original-request','local','a.mp4','A','playing',1,1,1,0);
            INSERT INTO playback VALUES (1,1,9);
        """)
        if saved_position is not None:
            previous.execute("ALTER TABLE playback ADD COLUMN position_s REAL NOT NULL DEFAULT 0")
            previous.execute("UPDATE playback SET position_s=?", (saved_position,))
    queue = KaraokeQueue(path)
    try:
        assert queue.snapshot()["current"]["title"] == "A"
        assert queue.snapshot()["generation"] == 9
        assert queue.snapshot()["resume"]["position_s"] == 0
        assert queue.save_playback(9, position_s=12, paused=True, vocal_mode="original", volume=42)
        assert queue.snapshot()["resume"]["position_s"] == 12
        if saved_position is not None:
            with sqlite3.connect(path) as saved:
                assert saved.execute("SELECT position_s FROM playback").fetchone()[0] == saved_position
    finally:
        queue.close()
    queue = KaraokeQueue(path)
    try:
        assert queue.snapshot()["resume"] == {"position_s": 0, "paused": False, "vocal_mode": "instrumental", "volume": 100}
    finally:
        queue.close()
