"""Song ideas backed by public video discovery and this room's actual history."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
import json
import secrets
import time

from karoki.pipeline import asset_key

# Eight inspiration collections, five chart regions and a group of four recommendation seeds are
# read together; the cache keeps them all and room for several more seed groups.
CACHE_LIMIT = 32


class SongDiscovery:
    def __init__(self, pipeline, library):
        self.pipeline = pipeline
        self.library = library
        self.cache = OrderedDict()
        self.inflight = {}
        self.tokens = {}

    def _history(self):
        return [json.loads(row["selected"]) for row in self.library._history_rows()]

    def _seeds(self):
        candidates = []
        current = self.pipeline.queue.snapshot()["current"]
        if current:
            candidates.append(self.library._selected_queue(current["id"]))
        candidates.extend(self._history())
        seeds, seen = [], set()
        for song in candidates:
            key = asset_key(song)
            if key in seen:
                continue
            seen.add(key)
            seeds.append(song)
        return seeds

    def _register(self, rows, *, origin):
        """Persist native search reports so the normal acquisition path can run."""
        from karoki.pipeline import ROOT
        from scripts.probe_sources import run_id, timestamp
        from karoki.instrumental_detection import instrumental_hint

        new_rows = [dict(row) for row in rows if asset_key(row) not in self.tokens]
        # Existing local records retain their original acquisition report and part.
        remote = [row for row in new_rows if not row.get("search_id") or not row.get("_index")]
        if remote:
            identifier = run_id("search")
            providers = {}
            for row in remote:
                provider = providers.setdefault(row["provider"], {"provider": row["provider"], "status": "PASS", "results": []})
                row.update(search_id=identifier, _index=len(provider["results"]) + 1)
                provider["results"].append(row)
            directory = ROOT / "data/probes"
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / f"{identifier}.json"
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps({"schema_version": 1, "run_id": identifier,
                "created_at": timestamp(), "query": origin, "language": None, "origin": "discovery",
                "providers": providers}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(target)
        for row in new_rows:
            token = secrets.token_urlsafe(24)
            self.pipeline.db.execute("INSERT INTO search_results(token,payload) VALUES (?,?)", (token, json.dumps(row)))
            self.tokens[asset_key(row)] = token
        public = []
        for row in rows:
            key = asset_key(row)
            public.append({name: row.get(name) for name in (
                "provider", "video_id", "subitem_id", "title", "artist", "artists", "album", "uploader",
                "duration_ms", "thumbnail_url", "media_kind", "music_video_type", "chart_rank", "version_kind")}
                | {"result_token": self.tokens[key], "asset_key": key,
                   "instrumental_hint": instrumental_hint(row)["hinted"]})
        return self.library.annotate_search({"results": public})["results"]

    async def _fetch(self, key, function, *args):
        report = await self.pipeline._worker_call(function, *args)
        fetched_at = datetime.now(timezone.utc).isoformat()
        if report.get("status") != "FAIL":
            self.cache[key] = (time.monotonic(), fetched_at, report)
            self.cache.move_to_end(key)
            while len(self.cache) > CACHE_LIMIT:
                self.cache.popitem(last=False)
        return fetched_at, report

    async def _cached(self, key, function, *args):
        saved = self.cache.get(key)
        ttl = 1800 if key[0] == "charts" else 600
        if saved and time.monotonic() - saved[0] < ttl:
            self.cache.move_to_end(key)
            return saved[1], saved[2]
        task = self.inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._fetch(key, function, *args))
            self.inflight[key] = task
            task.add_done_callback(lambda completed: self.inflight.pop(key, None))
        return await asyncio.shield(task)

    async def get(self, kind="next", country="TW", batch=0, exclude=()):
        from karoki import youtube_music
        if kind == "next":
            return await self._next(batch, exclude)
        fetched_at, report = await self._cached(("charts", country), youtube_music.charts, country)
        rows = report.get("results", [])
        rows = [row for row in rows if self.pipeline._search_result_allowed(row)]
        return {"status": "FAIL" if report.get("status") == "FAIL" else "PASS" if rows else "NO_RESULTS",
                "title": report.get("title") or "热门 MV 榜",
                "description": "YouTube Music 热门 MV 榜 · 保留原榜名次，仅保留视频版本。",
                "results": self._register(rows, origin=report.get("source_url") or country), "seed": None,
                "source_url": report.get("source_url"), "fetched_at": fetched_at}

    async def inspiration(self, refresh=False):
        from karoki import holiday_catalogs, inspiration_catalogs

        sources = [(holiday_catalogs.fetch_collection, name) for name in ("holiday-mandarin-top", "holiday-mandarin-new")]
        sources += [(inspiration_catalogs.fetch_collection, name) for name in ("classics", "party", "duets", "english", "anime", "french")]
        if refresh:
            for _, name in sources:
                self.cache.pop(("inspiration", name), None)

        async def collection(function, name):
            fetched_at, report = await self._cached(("inspiration", name), function, name)
            return report | {"fetched_at": fetched_at}

        collections = await asyncio.gather(*(collection(function, name) for function, name in sources))
        status = "PASS" if any(row.get("songs") for row in collections) else "FAIL" if all(row.get("status") == "FAIL" for row in collections) else "NO_RESULTS"
        return {"status": status, "collections": collections, "fetched_at": min(row["fetched_at"] for row in collections)}

    async def _next(self, batch=0, exclude=()):
        from karoki import youtube_music

        candidates = self._seeds()
        groups = max(1, (len(candidates) + 3) // 4)
        start = (batch % groups) * 4
        seeds = candidates[start:start + 4]
        public_seeds = [{"title": row["title"], "asset_key": asset_key(row)} for row in seeds]
        response = {"title": "接着唱什么", "description": "", "seed": public_seeds[0] if seeds else None,
                    "seeds": public_seeds, "batch": batch, "source_url": None, "fetched_at": None, "results": []}
        if not seeds:
            return response | {"status": "NO_RESULTS"}

        async def related(seed):
            if seed["provider"] in ("youtube", "youtube_music"):
                return await self._cached(("next", asset_key(seed)), youtube_music.recommendations, seed["video_id"])
            # Unsupported providers retain a bounded local-history fallback.
            return None, {"status": "NO_RESULTS", "results": self._history()}

        reports = await asyncio.gather(*(related(seed) for seed in seeds))
        seen = {self.pipeline._item_asset_key(item["id"]) for item in self.pipeline.queue.snapshot()["items"]
                if item["status"] in ("queued", "playing")}
        seen.update(asset_key(row) for row in seeds)
        pools = [iter(report.get("results", [])) for _, report in reports]
        pages = []
        # Build distinct batches before selecting one, so filtering and shared
        # recordings do not consume positions in later batches.
        while True:
            rows = []
            # Keep the first three rounds diverse, then fill any empty slots.
            for turn in range(10):
                count = len(rows)
                for seed, pool in zip(seeds, pools):
                    if turn >= 3 and len(rows) >= 10:
                        break
                    for row in pool:
                        key = asset_key(row)
                        if key in seen or not self.pipeline._search_result_allowed(row):
                            continue
                        seen.add(key)
                        rows.append(dict(row, recommended_from=asset_key(seed)))
                        break
                if len(rows) == count:
                    break
            if not rows:
                break
            pages.append(rows)
        rows = []
        if pages:
            page = (batch // groups) % len(pages)
            rows = pages[page]
            if exclude:
                excluded = set(exclude)
                unseen = [row for choices in pages[page:] + pages[:page] for row in choices
                          if asset_key(row) not in excluded]
                rows = unseen[:max(10, len(rows))] or rows
        public = self._register(rows, origin="multi-seed-recommendations")
        for row, selected in zip(public, rows):
            row["recommended_from"] = selected["recommended_from"]
        timestamps = [fetched for fetched, _ in reports if fetched]
        return response | {"status": "PASS" if rows else "FAIL" if any(report.get("status") == "FAIL" for _, report in reports) else "NO_RESULTS",
                           "results": public, "fetched_at": min(timestamps) if timestamps else None}
