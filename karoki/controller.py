"""Serve the local phone controls; media work belongs to the supplied pipeline."""

from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from contextlib import asynccontextmanager
import hashlib
import ipaddress
import inspect
import logging
import os
from pathlib import Path
import socket
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Query, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.middleware.gzip import GZipMiddleware

from karoki.learning import CountMode
from karoki.required_resources import RequiredResources
from karoki.version import APP_VERSION


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
LOG = logging.getLogger(__name__)
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StateGZipMiddleware(GZipMiddleware):
    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and (path in {"/api/state", "/api/library"} or (
                not path.startswith("/api/") and path.endswith(("/", ".html", ".js", ".css", ".svg", ".json")))):
            return await super().__call__(scope, receive, send)
        await self.app(scope, receive, send)


class LocalAddressHostMiddleware:
    """Also accept a Host that names an IPv4 address this Mac holds now, so a network change cannot lock phones
    out. Other names still go through the fixed list; an address literal cannot be rebound through DNS."""

    def __init__(self, app, allowed_hosts):
        self.app = app
        self.trusted = TrustedHostMiddleware(app, allowed_hosts=allowed_hosts)

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and _local_address(Headers(scope=scope).get("host", "")):
            await self.app(scope, receive, send)
        else:
            await self.trusted(scope, receive, send)


class PollingAccessFilter(logging.Filter):
    paths = frozenset({
        "/api/health", "/api/state", "/api/library", "/api/player/presentation",
        "/api/resources", "/api/search-settings",
        "/api/download-settings", "/api/cache", "/api/subtitle-style",
        "/api/recording", "/api/microphone",
    })

    def filter(self, record):
        if isinstance(record.args, tuple) and len(record.args) == 5:
            _, method, path, _, status = record.args
            if (method == "GET" and isinstance(path, str) and type(status) is int
                    and 200 <= status < 300 and path.partition("?")[0] in self.paths):
                return False
        return True


class SubscriptionRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credential: Annotated[str, StringConstraints(strip_whitespace=True, min_length=20, max_length=512)]


class SubscriptionEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]
    turnstile_token: Annotated[str, StringConstraints(min_length=1, max_length=2048, pattern=r"\S")] | None = None
    language: Literal["zh", "en"] = "zh"


class SubscriptionEmailCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge_id: Annotated[str, StringConstraints(min_length=16, max_length=200)]
    code: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{6}$")]


class SubscriptionActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SubscriptionPromotionRequest(SubscriptionActionRequest):
    promotion_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    plan: Literal["monthly", "yearly"] = "monthly"


class SubscriptionCheckoutRequest(SubscriptionActionRequest):
    promotion_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    plan: Literal["monthly", "yearly"] = "monthly"
    method: Literal["card", "wechat_pay", "alipay"] = "card"


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: Annotated[Text, Field(max_length=300)]
    kind: Literal["song", "instrumental"] = "song"


class SearchSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    providers: Annotated[list[Literal["youtube", "bilibili", "youtube_music"]], Field(min_length=1, max_length=3)]


class LearnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["enter", "exit", "retry", "select", "start", "stop", "next", "previous", "steps", "settings"]
    line: int | None = Field(default=None, ge=0, le=10000)
    steps: list[dict] | None = Field(default=None, max_length=20)
    padded: bool | None = None
    count_in: StrictBool | CountMode | None = None
    auto_next: bool | None = None
    bars: int | None = Field(default=None, strict=True, ge=0, le=10000)


class ScoringRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    offset_ms: int | None = Field(default=None, ge=-500, le=500)


class AppPreferencesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: Literal["zh", "en"] | None = None
    providers: Annotated[list[Literal["youtube", "bilibili", "youtube_music"]], Field(min_length=1, max_length=3)] | None = None
    complete_onboarding: bool = False
    use_china_mirror: bool | None = None


class DownloadSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profiles: dict[Literal["youtube", "youtube_music", "bilibili"], Literal["360", "480", "720", "1080", "best"]]
    concurrency: Annotated[int, Field(strict=True, ge=1, le=10)] | None = None

    @model_validator(mode="after")
    def require_every_provider(self):
        if set(self.profiles) != {"youtube", "youtube_music", "bilibili"}:
            raise ValueError("Video download settings require every provider")
        return self


class CacheSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_gb: Annotated[int, Field(ge=1, le=500, strict=True)]


class CacheClearRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QueueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result_token: Annotated[Text, Field(max_length=256)]
    request_id: Annotated[Text, Field(max_length=128)]


class LibraryQueueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: Annotated[Text, Field(max_length=100)]


class URLQueueRequest(LibraryQueueRequest):
    url: Annotated[Text, Field(max_length=2048)]


class IdleQueueRequest(LibraryQueueRequest):
    asset_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128,
        pattern=r"^(youtube|bilibili):[A-Za-z0-9_-]+:(single|p[1-9][0-9]*)$")]


class PlaylistCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[Text, Field(max_length=80)]


class PlaylistPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[Text, Field(max_length=2048)]


class PlaylistImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    import_token: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32}$")]


class PlaylistSongRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result_token: Annotated[Text, Field(max_length=256)] | None = None
    queue_item_id: Annotated[int, Field(gt=0, strict=True)] | None = None
    history_id: Annotated[int, Field(gt=0, strict=True)] | None = None

    @model_validator(mode="after")
    def select_one_source(self):
        if sum(value is not None for value in (self.result_token, self.queue_item_id, self.history_id)) != 1:
            raise ValueError("Choose exactly one song reference")
        return self


class PlaylistReorderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    song_ids: list[Annotated[int, Field(gt=0, strict=True)]]


class QueueReorderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_ids: list[Annotated[int, Field(gt=0, strict=True)]]


class ControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pause", "resume", "skip", "vocal_mode", "seek", "volume", "restart", "japanese_display", "pitch", "audio_sync", "lyric_seek", "next_lyric", "lyrics_visibility"]
    generation: Annotated[int, Field(ge=0)] | None = None
    vocal_mode: Literal["original", "instrumental"] | None = None
    position_s: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    volume: Annotated[float, Field(ge=0, le=130, allow_inf_nan=False)] | None = None
    request_id: Annotated[Text, Field(max_length=128)] | None = None
    idle_playback_id: Annotated[Text, Field(max_length=128)] | None = None
    display_mode: Literal["original", "ruby", "hiragana", "romaji", "romaji_original"] | None = None
    pitch_semitones: Annotated[int, Field(ge=-6, le=6, strict=True)] | None = None
    sync_offset_ms: Annotated[int, Field(ge=-500, le=500, strict=True)] | None = None
    line_index: Annotated[int, Field(ge=0, strict=True)] | None = None
    lyrics_visible: Annotated[bool, Field(strict=True)] | None = None

    @model_validator(mode="after")
    def check_mode(self):
        for action, field in (("vocal_mode", "vocal_mode"), ("seek", "position_s"), ("volume", "volume"),
                              ("japanese_display", "display_mode"), ("lyrics_visibility", "lyrics_visible"),
                              ("pitch", "pitch_semitones"), ("audio_sync", "sync_offset_ms"), ("lyric_seek", "line_index")):
            if (self.action == action) != (getattr(self, field) is not None):
                raise ValueError(f"{field} is required only for the {action} action")
        return self


class MicrophoneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["enable", "disable", "mute", "unmute", "gain", "monitor_gain", "monitor_volume", "reverb", "delay", "output"]
    channel: Annotated[int, Field(ge=1, le=2, strict=True)] = 1
    input_device_id: Annotated[int, Field(gt=0, strict=True)] | None = None
    output_device_id: Annotated[int, Field(gt=0, strict=True)] | None = None
    gain: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None = None
    monitor_gain: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None = None
    reverb: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)] | None = None
    delay_ms: Annotated[float, Field(ge=0, le=250, allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def check_parameters(self):
        if self.action == "output":
            if self.channel != 1 or self.model_fields_set & {"input_device_id", "gain", "monitor_gain", "reverb", "delay_ms"}:
                raise ValueError("Output selection accepts only an output device ID")
            return self
        if (self.action == "enable") != (self.input_device_id is not None):
            raise ValueError("An input device ID is required only when enabling monitoring")
        if self.action != "enable" and self.output_device_id is not None:
            raise ValueError("An output device ID is accepted only when enabling monitoring or selecting output")
        setting_action = "monitor_gain" if self.action == "monitor_volume" else self.action
        for action, field in (("gain", "gain"), ("monitor_gain", "monitor_gain"), ("reverb", "reverb"), ("delay", "delay_ms")):
            if (setting_action == action) != (getattr(self, field) is not None):
                raise ValueError(f"{field} is required only for the {action} action")
        return self


class RecordingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "stop"]
    generation: Annotated[int, Field(ge=0, strict=True)]
    request_id: Annotated[Text, Field(max_length=128)]


class SubtitleStyleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    style: dict
    japanese_display: Literal["original", "ruby", "hiragana", "romaji", "romaji_original"] | None = None
    generation: Annotated[int, Field(ge=0, strict=True)]
    request_id: Annotated[Text, Field(max_length=128)]

    @model_validator(mode="after")
    def validate_appearance(self):
        from karoki.subtitle_style import validate_style
        self.style = validate_style(self.style)
        return self


class PresentationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["separate", "split"]


async def _operation(awaitable):
    try:
        return await awaitable
    except KeyError:
        raise HTTPException(404, "Song not found.") from None
    except ValueError as error:
        from karoki.library import LibraryBusy, LibraryError
        if isinstance(error, LibraryBusy):
            raise HTTPException(429, str(error)) from None
        if isinstance(error, LibraryError):
            raise HTTPException(400, str(error)) from None
        raise HTTPException(400, "Request could not be applied.") from None
    except Exception as error:
        from karoki.pipeline import SearchBusy
        if isinstance(error, SearchBusy):
            raise HTTPException(429, "Another search is still running.") from None
        LOG.exception("Local karaoke operation failed")
        raise HTTPException(503, "Local karaoke operation failed.") from None


def _can_sign_shortcut() -> bool:
    return os.name != "nt" and Path("/usr/bin/shortcuts").is_file()


def create_app(pipeline, room_token: str | None = None, *, allowed_hosts=("localhost", "127.0.0.1"), open_browser=False, resources=None,
               lan_url=None) -> FastAPI:
    """`lan_url`, when given, returns the controller's current LAN base URL: the join URL follows it, and any
    address this Mac currently holds is an accepted Host."""
    if not allowed_hosts or any("*" in host or "/" in host or ":" in host for host in allowed_hosts):
        raise ValueError("Supply explicit hostnames or IPv4 addresses without ports")

    resources = resources if resources is not None else RequiredResources(ROOT)
    can_sign_shortcut = _can_sign_shortcut()
    pipeline_started = False
    lifecycle_active = False
    preparation_task = None
    startup_failed = False

    def resource_state():
        state = resources.snapshot()
        if startup_failed:
            return state | {"status": "failed", "error": "准备未完成，请重试。"}
        if not pipeline_started and state["status"] == "ready":
            return state | {"status": "preparing"}
        return state

    def refresh_join_url():
        # Wi-Fi can join after startup and the address can change while the app stays open.
        if lan_url is not None:
            pipeline.join_url = lan_url().rstrip("/") + "/"

    async def start_pipeline():
        nonlocal pipeline_started, startup_failed
        try:
            await pipeline.start()
            pipeline_started = True
            startup_failed = False
        except Exception:
            startup_failed = True
            LOG.exception("Application startup failed after required resource preparation")


    @asynccontextmanager
    async def lifespan(app):
        nonlocal lifecycle_active
        lifecycle_active = True
        await start_pipeline()
        if open_browser:
            import webbrowser

            async def show_controller():
                await asyncio.sleep(0.5)
                refresh_join_url()
                current = await pipeline.state()
                await asyncio.to_thread(webbrowser.open, current["join_url"])

            asyncio.create_task(show_controller())
        try:
            yield
        finally:
            if preparation_task is not None and not preparation_task.done():
                await asyncio.gather(preparation_task, return_exceptions=True)
            await pipeline.close()
            lifecycle_active = False

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    from karoki.subscription_client import SubscriptionError

    @app.exception_handler(SubscriptionError)
    async def subscription_error(request, error):
        return JSONResponse({"error": error.code}, status_code=error.status)

    song_library = None
    song_discovery = None

    def library():
        nonlocal song_library
        if song_library is None:
            from karoki.library import SongLibrary
            song_library = SongLibrary(pipeline)
        return song_library

    async def library_call(function, *args, **kwargs):
        result = function(*args, **kwargs)
        return await result if inspect.isawaitable(result) else result

    def local_peer(request: Request) -> bool:
        # Use the actual peer; forwarded headers never grant host access.
        try:
            peer = ipaddress.ip_address(request.client.host if request.client else "")
        except ValueError:
            return False
        return peer.is_loopback or bool(getattr(peer, "ipv4_mapped", None) and peer.ipv4_mapped.is_loopback)

    # Settings that change this Mac's screen, audio routing, storage or downloads.
    host_only = {("POST", "/api/search-settings"), ("POST", "/api/download-settings"),
                 ("POST", "/api/cache/settings"), ("POST", "/api/cache/clear"),
                 ("POST", "/api/player/presentation")}

    @app.middleware("http")
    async def local_access(request: Request, call_next):
        public_access = request.method == "GET" and request.url.path == "/api/subscription/access"
        if request.url.path.startswith("/api/subscription") and not public_access and not local_peer(request):
            return JSONResponse({"error": "subscription_local_only"}, status_code=403)
        if (request.method, request.url.path) in host_only and not local_peer(request):
            return JSONResponse({"error": "host_only"}, status_code=403)
        origin = request.headers.get("origin")
        if origin:
            try:
                parsed = urlsplit(origin)
            except ValueError:
                return JSONResponse({"error": "Origin is not allowed."}, status_code=403)
            if (parsed.scheme != request.url.scheme or parsed.netloc.lower() != request.headers.get("host", "").lower()
                    or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password):
                return JSONResponse({"error": "Origin is not allowed."}, status_code=403)
        if (lifecycle_active and not pipeline_started and request.url.path.startswith("/api/")
                and not request.url.path.startswith("/api/subscription")
                and request.url.path not in {"/api/health", "/api/resources", "/api/resources/download", "/api/app-preferences", "/api/client"}):
            return JSONResponse({"error": "请先完成必要资源准备。"}, status_code=503)
        response = await call_next(request)
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        # Static files revalidate by ETag (304) instead of downloading again; API answers are never stored.
        response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
        return response

    # Keep host validation outside the authentication middleware.
    app.add_middleware(LocalAddressHostMiddleware if lan_url is not None else TrustedHostMiddleware,
                       allowed_hosts=list(allowed_hosts))
    app.add_middleware(StateGZipMiddleware, minimum_size=1024, compresslevel=1)

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        return JSONResponse({"error": error.detail}, status_code=error.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        return JSONResponse({"error": "Invalid request."}, status_code=422)

    @app.get("/api/subscription")
    async def subscription():
        from karoki.subscription_client import subscription_state
        return await asyncio.to_thread(subscription_state)

    @app.get("/api/subscription/access")
    async def subscription_access_state():
        from karoki.subscription_client import subscription_access
        return await asyncio.to_thread(subscription_access)

    async def require_subscription():
        from karoki.subscription_client import subscription_access
        access = await asyncio.to_thread(subscription_access)
        if not access["entitled"]:
            raise HTTPException(402, "subscription_required")

    async def subscription_action(action, *args):
        from karoki.subscription_client import get_subscription_client
        client = get_subscription_client()
        return await asyncio.to_thread(getattr(client, action), *args)

    @app.post("/api/subscription/register")
    async def subscription_register(body: SubscriptionActionRequest):
        raise HTTPException(410, "email_login_required")

    @app.post("/api/subscription/recover")
    async def subscription_recover(body: SubscriptionRecoveryRequest):
        raise HTTPException(410, "email_login_required")

    @app.post("/api/subscription/email/start")
    async def subscription_email_start(body: SubscriptionEmailRequest):
        return await subscription_action("start_email_login", body.email, body.turnstile_token, body.language)

    @app.post("/api/subscription/email/verify")
    async def subscription_email_verify(body: SubscriptionEmailCodeRequest):
        return await subscription_action("complete_email_login", body.challenge_id, body.code)

    @app.post("/api/subscription/trial/start")
    async def subscription_trial_start(body: SubscriptionActionRequest):
        return await subscription_action("start_trial")

    @app.post("/api/subscription/billing-login")
    async def subscription_billing_login(body: SubscriptionActionRequest):
        return await subscription_action("open_billing_login")

    @app.post("/api/subscription/logout")
    async def subscription_logout(body: SubscriptionActionRequest):
        return await subscription_action("logout")

    @app.post("/api/subscription/promotion")
    async def subscription_promotion(body: SubscriptionPromotionRequest):
        return await subscription_action("preview_promotion", body.promotion_code, body.plan)

    @app.post("/api/subscription/checkout")
    async def subscription_checkout(body: SubscriptionCheckoutRequest):
        return await subscription_action("open_billing", "checkout", body.promotion_code, body.plan, body.method)

    @app.post("/api/subscription/portal")
    async def subscription_portal(body: SubscriptionActionRequest):
        return await subscription_action("open_billing", "portal")

    @app.post("/api/subscription/copy-credential")
    async def subscription_copy_credential(body: SubscriptionActionRequest):
        raise HTTPException(410, "email_login_required")

    @app.post("/api/search")
    async def search(body: SearchRequest):
        result = await _operation(pipeline.search(body.query) if body.kind == "song" else pipeline.search(body.query, body.kind))
        return library().annotate_search(result) if hasattr(pipeline, "db") else result

    @app.get("/api/app-preferences")
    async def app_preferences():
        return await _operation(pipeline.app_preferences())

    @app.post("/api/app-preferences")
    async def set_app_preferences(body: AppPreferencesRequest, request: Request):
        # Language and search sources are host settings; another device may choose them only to finish first-run setup.
        # A phone keeps its own language in its browser.
        if not local_peer(request) and (body.use_china_mirror is not None or not body.complete_onboarding
                                        or (await _operation(pipeline.app_preferences()))["onboarding_complete"]):
            raise HTTPException(403, "host_only")
        return await _operation(pipeline.set_app_preferences(**body.model_dump()))

    @app.get("/api/search-settings")
    async def search_settings():
        return await _operation(pipeline.search_settings())

    @app.post("/api/search-settings")
    async def set_search_settings(body: SearchSettingsRequest):
        return await _operation(pipeline.set_search_settings(body.providers))

    @app.get("/api/download-settings")
    async def download_settings():
        return await _operation(pipeline.download_settings())

    @app.post("/api/download-settings")
    async def set_download_settings(body: DownloadSettingsRequest):
        return await _operation(pipeline.set_download_settings(body.profiles, **(
            {"concurrency": body.concurrency} if body.concurrency is not None else {})))

    @app.get("/api/library")
    async def library_state(request: Request):
        response = JSONResponse(await _operation(library_call(library().state)))
        digest = hashlib.sha256(response.body).hexdigest()
        # The same library document may travel as gzip or identity.
        tag = f'W/"{digest}"'
        validators = request.headers.get("if-none-match", "").split(",")
        if any(value.strip().removeprefix("W/") in {f'"{digest}"', "*"} for value in validators):
            return Response(status_code=304, headers={"ETag": tag, "Vary": "Accept-Encoding"})
        response.headers["ETag"] = tag
        return response

    @app.get("/api/discovery")
    async def discovery(kind: Literal["next", "charts"] = "next",
                        country: Literal["TW", "HK", "JP", "US", "FR"] = "TW",
                        batch: Annotated[int, Query(ge=0)] = 0,
                        exclude: Annotated[list[str] | None, Query(max_length=12)] = None):
        nonlocal song_discovery
        if song_discovery is None:
            from karoki.discovery import SongDiscovery
            song_discovery = SongDiscovery(pipeline, library())
        return await _operation(song_discovery.get(kind, country, batch, exclude or ()))

    async def inspiration_document(refresh: bool):
        nonlocal song_discovery
        if song_discovery is None:
            from karoki.discovery import SongDiscovery
            song_discovery = SongDiscovery(pipeline, library())
        return await _operation(song_discovery.inspiration(refresh))

    @app.get("/api/inspiration")
    async def inspiration():
        return await inspiration_document(False)

    @app.post("/api/inspiration")
    async def inspiration_refresh():
        return await inspiration_document(True)

    @app.post("/api/playlists")
    async def create_playlist(body: PlaylistCreateRequest):
        return await _operation(library_call(library().create, body.name))

    @app.post("/api/playlists/import/preview")
    async def preview_playlist_import(body: PlaylistPreviewRequest):
        return await _operation(library().preview_import(body.url))

    @app.post("/api/playlists/import")
    async def save_playlist_import(body: PlaylistImportRequest):
        return await _operation(library_call(library().save_import, body.import_token))

    @app.post("/api/playlists/history/enqueue")
    async def enqueue_history(body: LibraryQueueRequest):
        await require_subscription()
        return await _operation(library_call(library().enqueue_history, body.request_id))

    @app.post("/api/playlists/history/songs/{song_id}/enqueue")
    async def enqueue_history_song(song_id: Annotated[int, Field(gt=0)], body: LibraryQueueRequest):
        await require_subscription()
        return await _operation(library_call(library().enqueue_history, body.request_id, song_id))

    @app.delete("/api/playlists/history/songs/{song_id}")
    async def remove_history_song(song_id: Annotated[int, Field(gt=0)]):
        return await _operation(library_call(library().remove_history, song_id))

    @app.delete("/api/playlists/{playlist_id}")
    async def delete_playlist(playlist_id: Annotated[int, Field(gt=0)]):
        return await _operation(library_call(library().delete, playlist_id))

    @app.post("/api/playlists/{playlist_id}/songs")
    async def add_playlist_song(playlist_id: Annotated[int, Field(gt=0)], body: PlaylistSongRequest):
        return await _operation(library_call(library().add, playlist_id, result_token=body.result_token,
                                            queue_item_id=body.queue_item_id, history_id=body.history_id))

    @app.delete("/api/playlists/{playlist_id}/songs/{song_id}")
    async def remove_playlist_song(playlist_id: Annotated[int, Field(gt=0)], song_id: Annotated[int, Field(gt=0)]):
        return await _operation(library_call(library().remove, playlist_id, song_id))

    @app.post("/api/playlists/{playlist_id}/reorder")
    async def reorder_playlist(playlist_id: Annotated[int, Field(gt=0)], body: PlaylistReorderRequest):
        return await _operation(library_call(library().reorder, playlist_id, body.song_ids))

    @app.post("/api/playlists/{playlist_id}/songs/{song_id}/enqueue")
    async def enqueue_playlist_song(playlist_id: Annotated[int, Field(gt=0)], song_id: Annotated[int, Field(gt=0)], body: LibraryQueueRequest):
        await require_subscription()
        return await _operation(library_call(library().enqueue_song, playlist_id, song_id, body.request_id))

    @app.post("/api/playlists/{playlist_id}/enqueue")
    async def enqueue_playlist(playlist_id: Annotated[int, Field(gt=0)], body: LibraryQueueRequest):
        await require_subscription()
        return await _operation(library_call(library().enqueue_playlist, playlist_id, body.request_id))

    @app.post("/api/queue/{item_id}/requeue")
    async def requeue(item_id: Annotated[int, Field(gt=0)], body: LibraryQueueRequest):
        await require_subscription()
        return await _operation(library_call(library().requeue, item_id, body.request_id))

    @app.post("/api/queue/url")
    async def enqueue_url(body: URLQueueRequest):
        await require_subscription()
        return await _operation(library_call(library().enqueue_url, body.url, body.request_id))

    @app.post("/api/idle/enqueue")
    async def enqueue_idle(body: IdleQueueRequest):
        await require_subscription()
        return await _operation(library_call(library().enqueue_idle, body.request_id, body.asset_key))

    @app.get("/api/iphone-shortcut")
    async def iphone_shortcut():
        if not can_sign_shortcut:
            raise HTTPException(501, "shortcut_signing_unavailable")
        from urllib.parse import quote
        from karoki.shortcuts import shortcut_bytes
        from karoki.pipeline import ROOT as project_root
        refresh_join_url()
        room_url = pipeline.join_url.split("?", 1)[0]
        # The content, not the shared path, so a later request for another address cannot replace this response.
        content = await _operation(pipeline._worker_call(shortcut_bytes, project_root, room_url))
        return Response(content, media_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment; filename*=utf-8''" + quote("点歌到KaraHime.shortcut")})

    @app.get("/api/cache")
    async def cache_state():
        return await _operation(pipeline.cache_state())

    @app.post("/api/cache/settings")
    async def set_cache_settings(body: CacheSettingsRequest):
        return await _operation(pipeline.set_cache_settings(body.max_gb))

    @app.post("/api/cache/clear")
    async def clear_cache(body: CacheClearRequest):
        return await _operation(pipeline.clear_cache())

    @app.post("/api/queue")
    async def enqueue(body: QueueRequest):
        await require_subscription()
        return await _operation(pipeline.enqueue(body.result_token, body.request_id))

    @app.get("/api/resources")
    async def required_resources():
        return resource_state()

    @app.post("/api/resources/download")
    async def download_resources(body: CacheClearRequest):
        nonlocal preparation_task
        if not pipeline_started and (preparation_task is None or preparation_task.done()):
            preparation_task = asyncio.create_task(start_pipeline())
        return resource_state()

    @app.get("/api/health")
    async def health():
        # Service liveness stays available while required assets are missing; the launcher replaces another version.
        return {"status": "ready", "version": APP_VERSION}

    @app.get("/api/state")
    async def state():
        refresh_join_url()
        result = await _operation(pipeline.state())
        return library().annotate_state(result) if hasattr(pipeline, "db") else result

    @app.post("/api/player/control")
    async def control(body: ControlRequest):
        parameters = body.model_dump(exclude={"action"}, exclude_none=True)
        return await _operation(pipeline.control(body.action, **parameters))

    @app.post("/api/queue/clear")
    async def clear_queue():
        return await _operation(pipeline.clear_queue())

    @app.post("/api/queue/reorder")
    async def reorder_queue(body: QueueReorderRequest):
        return await _operation(pipeline.reorder(body.item_ids))

    @app.post("/api/queue/{item_id}/prioritize")
    async def prioritize(item_id: Annotated[int, Field(gt=0)]):
        return await _operation(pipeline.prioritize(item_id))

    @app.post("/api/queue/{item_id}/retry")
    async def retry(item_id: Annotated[int, Field(gt=0)]):
        return await _operation(pipeline.retry(item_id))

    @app.post("/api/queue/{item_id}/cancel")
    async def cancel(item_id: Annotated[int, Field(gt=0)]):
        return await _operation(pipeline.cancel(item_id))

    @app.get("/api/client")
    async def client(request: Request):
        host = local_peer(request)
        server = request.scope.get("server")
        # A browser on this Mac reaches the server from the address it connected to.
        same_machine = host or bool(request.client and server and request.client.host == server[0])
        return {"host": host, "same_machine": same_machine}

    @app.get("/api/microphone")
    async def microphone_state():
        return await _operation(pipeline.microphone_state())

    @app.post("/api/microphone/control")
    async def microphone_control(body: MicrophoneRequest, request: Request):
        excluded = {"action", "channel"} if body.action == "output" else {"action"}
        if not local_peer(request):
            if body.action == "output":
                raise HTTPException(403, "host_only")
            # Legacy remote controllers may send an output hint. They always use the shared route.
            excluded.add("output_device_id")
        return await _operation(pipeline.microphone_control(body.action, **body.model_dump(exclude=excluded, exclude_none=True)))

    @app.get("/api/recording")
    async def recording_state():
        return await _operation(pipeline.recording_state())

    @app.get("/api/subtitle-style")
    async def subtitle_style():
        return await _operation(pipeline.subtitle_style())

    @app.post("/api/subtitle-style")
    async def set_subtitle_style(body: SubtitleStyleRequest):
        return await _operation(pipeline.set_subtitle_style(body.style, body.generation, body.request_id,
                                                               body.japanese_display))

    @app.post("/api/recording/control")
    async def recording_control(body: RecordingRequest):
        return await _operation(pipeline.recording_control(body.action, body.generation, body.request_id))

    @app.get("/api/recordings")
    async def recordings():
        return await _operation(pipeline.recordings())

    @app.get("/api/recordings/{recording_id}/audio")
    async def recording_audio(recording_id: str):
        path, title = await _operation(pipeline.recording_audio(recording_id))
        return FileResponse(path, media_type="audio/mp4", filename=title + ".m4a")

    @app.post("/api/recordings/{recording_id}/play")
    async def recording_play(recording_id: str):
        return await _operation(pipeline.play_recording(recording_id))

    @app.delete("/api/recordings/{recording_id}")
    async def recording_delete(recording_id: str, request: Request):
        # Deleting is permanent, so only the Mac offers it, as with showing the file in Finder.
        if not local_peer(request):
            raise HTTPException(403, "host_only")
        return await _operation(pipeline.delete_recording(recording_id))

    @app.post("/api/recordings/{recording_id}/reveal")
    async def recording_reveal(recording_id: str, request: Request):
        if not local_peer(request):
            raise HTTPException(403, "host_only")
        return await _operation(pipeline.reveal_recording(recording_id))

    @app.get("/api/scoring")
    async def scoring_state():
        return await _operation(pipeline.scoring_state())

    @app.post("/api/scoring")
    async def set_scoring(body: ScoringRequest):
        return await _operation(pipeline.set_scoring(**body.model_dump(exclude_none=True)))

    @app.get("/api/learn")
    async def learn_state():
        return await _operation(pipeline.learn_state())

    @app.post("/api/learn")
    async def learn(body: LearnRequest):
        return await _operation(pipeline.learn(**body.model_dump(exclude_none=True)))

    @app.websocket("/api/stage/ws")
    async def stage_socket(socket: WebSocket):
        # Only the player window on this Mac draws the stage; it shares the page origin.
        try:
            peer = ipaddress.ip_address(socket.client.host if socket.client else "")
        except ValueError:
            peer = None
        origin = socket.headers.get("origin")
        if (peer is None or not peer.is_loopback or not pipeline_started or not hasattr(pipeline, "stage_frame")
                or (origin and origin.lower() != f"http://{socket.headers.get('host', '').lower()}")):
            await socket.close(code=1008)
            return
        await socket.accept()
        cursor = notes_id = sheet_id = None
        try:
            while True:
                frame = await pipeline.stage_frame(cursor, notes_id, sheet_id)
                scoring, learn = frame.get("scoring") or {}, frame.get("learn") or {}
                # Without a session or sheet the page drops them, so the next one is always sent again.
                cursor, notes_id = scoring.get("cursor", cursor), scoring.get("notes_id")
                sheet_id = learn.get("sheet_id")
                await socket.send_json(frame)
                await asyncio.sleep(0.05)
        except (WebSocketDisconnect, RuntimeError):
            pass

    @app.get("/api/player/presentation")
    async def player_presentation():
        return await _operation(pipeline.presentation())

    @app.post("/api/player/presentation")
    async def player_presentation_set(body: PresentationRequest):
        return await _operation(pipeline.set_presentation(body.mode))

    @app.get("/api/join-qr.svg")
    async def join_qr():
        import qrcode
        from qrcode.image.svg import SvgPathImage

        refresh_join_url()
        current = await _operation(pipeline.state())
        if not current.get("join_url"):
            raise HTTPException(503, "Controller address is unavailable.")
        svg = qrcode.make(current["join_url"], image_factory=SvgPathImage).to_string()
        return Response(svg, media_type="image/svg+xml")

    @app.get("/", response_class=HTMLResponse)
    @app.get("/index.html", response_class=HTMLResponse)
    async def index():
        # Only public builds embed Sparkle, which "Check for Updates" opens.
        bundle = os.environ.get("KARAHIME_APP_BUNDLE")
        updates = bool(bundle) and (Path(bundle) / "Contents/Frameworks/Sparkle.framework").is_dir()
        return HTMLResponse((WEB / "index.html").read_text(encoding="utf-8")
                            .replace("__KAROKI_APP_VERSION__", APP_VERSION)
                            .replace("data-shortcut-placeholder", "" if can_sign_shortcut else "hidden")
                            .replace("__KAROKI_UPDATES__", "true" if updates else "false"))

    app.mount("/", StaticFiles(directory=WEB, html=True, check_dir=False), name="web")
    return app


def _lan_address() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
            connection.connect(("1.1.1.1", 80))
            return connection.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _local_address(host: str) -> bool:
    """Whether a Host header names an IPv4 address assigned to this machine right now."""
    try:
        address = ipaddress.IPv4Address(host.split(":", 1)[0])
    except ipaddress.AddressValueError:
        return False
    if address.is_unspecified or address.is_multicast or address == ipaddress.IPv4Address("255.255.255.255"):
        return False
    try:
        # Binding succeeds only for an address that a local interface holds.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((str(address), 0))
        return True
    except OSError:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--headless", action="store_true", help="Use a silent null video/audio player for automated checks")
    parser.add_argument("--open-browser", action="store_true", help="Open the local song controller after startup")
    args = parser.parse_args()
    if args.host != "localhost":
        try:
            ipaddress.IPv4Address(args.host)
        except ipaddress.AddressValueError:
            parser.error("host must be localhost or an IPv4 address")
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    address = _lan_address() if args.host == "0.0.0.0" else args.host
    base_url = f"http://{address}:{args.port}"
    from karoki.pipeline import make_pipeline
    import uvicorn

    pipeline = make_pipeline(base_url, headless=args.headless)
    lan_url = (lambda: f"http://{_lan_address()}:{args.port}") if args.host == "0.0.0.0" else None
    app = create_app(pipeline, allowed_hosts=tuple({"localhost", "127.0.0.1", address}), open_browser=args.open_browser,
                     lan_url=lan_url)
    print(f"Controller: {base_url}/", flush=True)
    log_config = deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config["filters"] = {"quiet_polling": {"()": PollingAccessFilter}}
    log_config["handlers"]["access"]["filters"] = ["quiet_polling"]
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False, log_config=log_config)


if __name__ == "__main__":
    main()
