"""Persist the song queue without claiming or running media preparation."""

from contextlib import contextmanager
import sqlite3
from pathlib import Path
from typing import Mapping


_ASSETS = {"media": "media_ready", "instrumental": "instrumental_ready", "lyrics": "lyrics_ready"}


def is_ready(item: Mapping) -> bool:
    """Require media and accompaniment; only lyrics have an explicit override."""
    return bool(
        item["media_ready"]
        and item["instrumental_ready"]
        and (item["lyrics_ready"] or item["allow_without_lyrics"])
    )


class KaraokeQueue:
    def __init__(self, db_path: str | Path):
        # Playback controls and the clock belong only to this application session.
        self._position_s = 0
        self._controls = {"paused": False, "vocal_mode": "instrumental", "volume": 100}
        self._db = sqlite3.connect(db_path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS queue_items (
                id INTEGER PRIMARY KEY,
                request_id TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                media_ready INTEGER NOT NULL DEFAULT 0,
                instrumental_ready INTEGER NOT NULL DEFAULT 0,
                lyrics_ready INTEGER NOT NULL DEFAULT 0,
                allow_without_lyrics INTEGER NOT NULL DEFAULT 0,
                priority INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS playback (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                current_item_id INTEGER,
                generation INTEGER NOT NULL DEFAULT 0
            );
            INSERT OR IGNORE INTO playback (id) VALUES (1);
        """)
        for table, fields in (
            ("queue_items", {"priority": "INTEGER NOT NULL DEFAULT 0"}),
        ):
            existing = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
            for name, declaration in fields.items():
                if name not in existing:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _transaction(self, *, write: bool = True):
        self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
        except BaseException:
            self._db.rollback()
            raise
        else:
            self._db.commit()

    @staticmethod
    def _item(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        item = dict(row)
        for field in (*_ASSETS.values(), "allow_without_lyrics"):
            item[field] = bool(item[field])
        item["ready"] = is_ready(item)
        return item

    def _get(self, item_id: int) -> dict:
        item = self._item(self._db.execute(
            "SELECT * FROM queue_items WHERE id = ?", (item_id,)
        ).fetchone())
        if item is None:
            raise KeyError(item_id)
        return item

    def enqueue(self, *, request_id: str, source: str, url: str, title: str, attach=None) -> dict:
        """Retries with one request ID return the originally created item.

        ``attach(connection, item)`` writes rows that belong to the item in the same transaction.
        """
        if not request_id:
            raise ValueError("request_id must not be empty")
        with self._transaction():
            self._db.execute(
                """INSERT OR IGNORE INTO queue_items (request_id, source, url, title)
                   VALUES (?, ?, ?, ?)""",
                (request_id, source, url, title),
            )
            item = self._item(self._db.execute(
                "SELECT * FROM queue_items WHERE request_id = ?", (request_id,)
            ).fetchone())
            if (item["source"], item["url"], item["title"]) != (source, url, title):
                raise ValueError("request_id was already used for a different song request")
            if attach is not None:
                attach(self._db, item)
            return item

    def set_asset_ready(self, item_id: int, asset: str, ready: bool = True) -> dict:
        if asset not in _ASSETS:
            raise ValueError(f"Unknown asset: {asset}")
        item = self._get(item_id)
        if item[_ASSETS[asset]] == bool(ready):
            return item
        with self._transaction():
            self._get(item_id)
            self._db.execute(
                f"UPDATE queue_items SET {_ASSETS[asset]} = ? WHERE id = ?",
                (int(ready), item_id),
            )
            return self._get(item_id)

    def allow_without_lyrics(self, item_id: int, allowed: bool = True) -> dict:
        """Set the completed-preparation fallback for unavailable lyrics."""
        item = self._get(item_id)
        if item["allow_without_lyrics"] == bool(allowed):
            return item
        with self._transaction():
            self._get(item_id)
            self._db.execute(
                "UPDATE queue_items SET allow_without_lyrics = ? WHERE id = ?",
                (int(allowed), item_id),
            )
            return self._get(item_id)

    def cancel(self, item_id: int) -> bool:
        """Cancel a waiting item; playing songs must use generation-guarded skip."""
        with self._transaction():
            item = self._get(item_id)
            if item["status"] == "playing":
                raise ValueError("Use skip to stop the currently playing song")
            if item["status"] != "queued":
                return False
            self._db.execute(
                "UPDATE queue_items SET status = 'cancelled' WHERE id = ?", (item_id,)
            )
            return True

    def clear_waiting(self) -> int:
        """Cancel all waiting items without changing the active playback."""
        with self._transaction():
            return self._db.execute(
                "UPDATE queue_items SET status = 'cancelled' WHERE status = 'queued'"
            ).rowcount

    def prioritize(self, item_id: int) -> bool:
        """Move a waiting item to the front without blocking ready songs."""
        with self._transaction():
            item = self._get(item_id)
            if item["status"] != "queued":
                raise ValueError("Only waiting songs can be prioritized")
            first = self._db.execute(
                "SELECT id, priority FROM queue_items WHERE status = 'queued' ORDER BY priority, id LIMIT 1"
            ).fetchone()
            if first[0] == item_id:
                return False
            self._db.execute("UPDATE queue_items SET priority = ? WHERE id = ?", (first[1] - 1, item_id))
            return True

    def reorder(self, item_ids: list[int]) -> None:
        """Put the listed waiting items first in the given order; other waiting items follow in their order."""
        with self._transaction():
            waiting = [row[0] for row in self._db.execute(
                "SELECT id FROM queue_items WHERE status = 'queued' ORDER BY priority, id")]
            listed = [item_id for item_id in dict.fromkeys(item_ids) if item_id in waiting]
            order = listed + [item_id for item_id in waiting if item_id not in listed]
            self._db.executemany("UPDATE queue_items SET priority = ? WHERE id = ?",
                                 ((index - len(order), item_id) for index, item_id in enumerate(order)))

    def _next_ready(self) -> dict | None:
        for row in self._db.execute(
            "SELECT * FROM queue_items WHERE status = 'queued' ORDER BY priority, id"
        ):
            item = self._item(row)
            if item["ready"]:
                return item
        return None

    def _activate(self, item: dict | None) -> None:
        next_id = item["id"] if item else None
        if item:
            self._db.execute(
                "UPDATE queue_items SET status = 'playing' WHERE id = ?", (next_id,)
            )
        self._db.execute(
            "UPDATE playback SET current_item_id = ?, generation = generation + 1 WHERE id = 1", (next_id,)
        )
        self._position_s = 0
        self._controls.update(paused=False, vocal_mode="instrumental")

    def start_next(self) -> dict | None:
        """Select the earliest ready item only when no song is currently playing."""
        with self._transaction():
            current_id = self._db.execute(
                "SELECT current_item_id FROM playback WHERE id = 1"
            ).fetchone()[0]
            if current_id is not None:
                return self._get(current_id)
            item = self._next_ready()
            if item is not None:
                self._activate(item)
                return self._get(item["id"])
            return None

    def _advance(self, generation: int, status: str) -> bool:
        with self._transaction():
            current_id, actual_generation = self._db.execute(
                "SELECT current_item_id, generation FROM playback WHERE id = 1"
            ).fetchone()
            if current_id is None or generation != actual_generation:
                return False
            self._db.execute(
                "UPDATE queue_items SET status = ? WHERE id = ?", (status, current_id)
            )
            self._activate(self._next_ready())
            return True

    def skip(self, generation: int) -> bool:
        """A stale or repeated command cannot skip the following song."""
        return self._advance(generation, "skipped")

    def finish(self, generation: int) -> bool:
        """Advance after an end event, ignoring duplicate or stale end events."""
        return self._advance(generation, "finished")

    def requeue(self, generation: int) -> bool:
        """Return a current song that cannot play to its waiting position, exactly once."""
        return self._advance(generation, "queued")

    def restart(self, generation: int) -> bool:
        """Begin a new playback generation for the same song exactly once."""
        with self._transaction():
            current_id, actual_generation = self._db.execute(
                "SELECT current_item_id, generation FROM playback WHERE id=1"
            ).fetchone()
            if current_id is None or actual_generation != generation:
                return False
            self._db.execute("UPDATE playback SET generation=generation+1 WHERE id=1")
            self._position_s = 0
            return True

    def save_playback(self, generation: int, *, position_s: float, paused: bool,
                      vocal_mode: str, volume: float) -> bool:
        """Retain the current generation's controls and clock in memory."""
        state = self._db.execute(
            "SELECT current_item_id, generation FROM playback WHERE id=1"
        ).fetchone()
        if state[0] is None or state[1] != generation:
            return False
        self._controls.update(paused=bool(paused), vocal_mode=vocal_mode, volume=volume)
        self._position_s = position_s
        return True

    def snapshot(self) -> dict:
        with self._transaction(write=False):
            current_id, generation = self._db.execute(
                "SELECT current_item_id, generation FROM playback WHERE id = 1"
            ).fetchone()
            return {
                "generation": generation,
                "current": self._get(current_id) if current_id is not None else None,
                "resume": {"position_s": self._position_s, **self._controls},
                "items": [self._item(row) for row in self._db.execute(
                    "SELECT * FROM queue_items WHERE status IN ('queued','playing') ORDER BY priority, id"
                )],
            }
