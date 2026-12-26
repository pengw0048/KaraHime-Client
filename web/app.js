"use strict";

const $ = (id) => document.getElementById(id);
function t(source, values) { return window.karahimeI18n.t(source, values); }
function translatedLabels(values) {
  return new Proxy(values, { get: (labels, key) => typeof labels[key] === "string" ? t(labels[key]) : labels[key] });
}
const pageUrl = new URL(window.location.href);
const nativeWindow = window.karahimeNativeWindow === true;
$("presentation-toggle").hidden = !nativeWindow;
if (pageUrl.searchParams.get("native") === "1") document.body.dataset.native = "true";
const backToTop = $("back-to-top");
const updateBackToTop = () => { backToTop.hidden = window.scrollY < 160; };
window.addEventListener("scroll", updateBackToTop, { passive: true });
window.addEventListener("pageshow", updateBackToTop);
backToTop.addEventListener("click", () => {
  window.scrollTo({ top: 0, behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
});
updateBackToTop();
try {
  localStorage.removeItem("karoki.room-token");
} catch {
  // Direct LAN access also works when the browser disables local storage.
}
if (pageUrl.searchParams.has("token") || pageUrl.hash) {
  pageUrl.searchParams.delete("token");
  pageUrl.hash = "";
  history.replaceState(null, "", `${pageUrl.pathname}${pageUrl.search}`);
}

function setPlaybackCollapsed(collapsed) {
  document.body.dataset.playbackCollapsed = String(collapsed);
  const button = $("playback-toggle");
  const label = collapsed ? t("展开播放面板") : t("折叠播放面板");
  button.setAttribute("aria-expanded", String(!collapsed));
  button.setAttribute("aria-label", label);
  button.title = label;
}
try {
  setPlaybackCollapsed(localStorage.getItem("karahime.playback-collapsed") === "true");
} catch {
  setPlaybackCollapsed(false);
}
$("playback-toggle").addEventListener("click", () => {
  const collapsed = document.body.dataset.playbackCollapsed !== "true";
  setPlaybackCollapsed(collapsed);
  try { localStorage.setItem("karahime.playback-collapsed", String(collapsed)); } catch { /* Storage is optional. */ }
});
$("query").addEventListener("focus", () => {
  if (window.matchMedia("(max-width: 760px)").matches) setPlaybackCollapsed(true);
});

let resourcesReady = false;
let resourcesState = null;
let resourcesError = false;
let resourcesBusy = false;
let resourcesDownloadBusy = false;
let resourcesTimer = null;
const refreshSchedules = [];
let state = null;
let stateBusy = false;
const stateWaiters = [];
let stateSignature = "";
let searching = false;
let playerBusy = false;
let scoringBusy = false;
let learnBusy = false;
let playerControlRevision = 0;
let idleSingBusy = false;
const pendingIdleRequests = new Map();
let noticeTimer;
let qrUrl = null;
let qrRevision = 0;
let providerFilter = "all";
const searchPageSize = 10;
let searchPage = 1;
let songMode = "next";
let initialDiscovery = true;
let discoveryRevision = 0;
let discoveryContextSignature = "";
let discoveryPending = null;
const discoveryDocuments = new Map();
let visibleDiscovery = null;
let inspirationDocument = null;
let lastSearchResponse = null;
let inspirationBusy = false;
const inspirationPageSize = 10;
const inspirationPages = new Map();
let microphoneState = null;
let microphoneBusy = false;
let microphoneStateBusy = false;
let microphoneControlRevision = 0;
let recordingState = null;
let recordingBusy = false;
let recordingStateBusy = false;
let recordingStateUnavailable = false;
let recordingRevision = 0;
let recordingClock = null;
let recordingAudioUrl = null;
let recordingAudioId = null;
let recordingHistory = [];
let selectedRecordingId = null;
let clientIsHost = false;
let clientAllowsAutomaticShare;
const pendingRecordingRequests = new Map();
let presentationState = null;
let presentationBusy = false;
let presentationStateBusy = false;
let presentationRevision = 0;
let searchSourcesState = null;
let searchSourcesBusy = false;
let searchSourcesStateBusy = false;
let searchSourcesDirty = false;
let searchSourcesRevision = 0;
let searchSourcesError = null;
let downloadState = null;
let downloadBusy = false;
let downloadStateBusy = false;
let downloadDirty = false;
let downloadRevision = 0;
let downloadError = null;
let cacheState = null;
let cacheBusy = false;
let cacheStateBusy = false;
let cacheDirty = false;
let cacheRevision = 0;
let cacheError = null;
let cacheAction = "";
let cacheResult = "";
let libraryState = null;
let lastLibraryResponse = null;
let libraryBusy = false;
let playlistImportBusy = "";
let playlistImportPreview = null;
let playlistImportController = null;
let libraryStateBusy = false;
let libraryRevision = 0;
let libraryError = "";
let selectedPlaylistId = "";
let playlistTarget = null;
let playlistDialogMode = "switch";
const pendingLibraryRequests = new Map();
const buttonSuccessUntil = new Map();
const pendingUrlRequests = new Map();
let sharedUrlBusy = false;
let subtitleState = null;
let subtitleBusy = false;
let subtitleStateBusy = false;
let subtitleDirty = false;
let subtitleRevision = 0;
const pendingSubtitleRequests = new Map();
const pendingPlayerRequests = new Map();
const names = translatedLabels({ youtube: "YouTube", youtube_music: "YouTube Music", bilibili: "哔哩哔哩" });
const chartCountries = [
  ["TW", "中文热门"], ["HK", "粤语热门"], ["JP", "日本热门"],
  ["US", "美国热门"], ["FR", "法国热门"],
];
const completed = new Set(["finished", "skipped", "cancelled"]);
// Keep the generic cloud label for stages the client does not recognize yet.
const stageLabels = new Set(["等待下载", "获取媒体", "准备音频和歌词", "等待上传", "正在上传", "等待云端处理", "云端繁忙，稍后重试", "云端准备中", "读取云端音频", "云端处理中", "等待下载结果", "正在下载结果", "分析音量",
  "正在分离人声", "对齐歌词与分析音高", "生成评分与学唱乐谱", "正在保存结果", "校验并保存", "正在重新连接", "准备中"]);
const badgeSongs = new WeakMap();
const queueSongs = new WeakMap();
const versionLabels = translatedLabels({ instrumental: "伴奏", music_video: "MV", original: "原唱", cover: "翻唱", live: "现场",
  commentary: "解说", tutorial: "教学", collection: "合集", preview: "片段", audio: "纯音频" });

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

function setText(node, value) {
  const text = String(value);
  if (node.textContent !== text) node.textContent = text;
}

function uiIcon(name, className = "") {
  const graphic = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  graphic.setAttribute("class", `ui-icon ${className}`.trim());
  graphic.setAttribute("viewBox", "0 0 24 24");
  graphic.setAttribute("aria-hidden", "true");
  graphic.setAttribute("focusable", "false");
  graphic.dataset.icon = name;
  const reference = document.createElementNS("http://www.w3.org/2000/svg", "use");
  reference.setAttribute("href", `/assets/lucide-sprite.svg#${name}`);
  graphic.append(reference);
  return graphic;
}

function pickerChoice(label, detail, marker, selected = false) {
  const button = element("button", "picker-choice");
  button.type = "button";
  const badge = element("span", "picker-marker");
  badge.setAttribute("aria-hidden", "true");
  badge.append(marker);
  const copy = element("span", "picker-copy");
  copy.append(element("span", "picker-label", label));
  if (detail) copy.append(element("span", "picker-detail", detail));
  button.append(badge, copy);
  if (selected) {
    button.setAttribute("aria-current", "true");
    button.append(uiIcon("check", "picker-check"));
  }
  return button;
}

function setControlIcon(button, name) {
  const icon = button.querySelector(".control-icon");
  if (icon.dataset.icon !== name) icon.replaceWith(uiIcon(name, "control-icon"));
}

function notice(message) {
  clearTimeout(noticeTimer);
  // A modal dialog sits in the top layer; inside it the notice stays visible above the backdrop.
  const open = [...document.querySelectorAll("dialog[open]")];
  const host = open.find((dialog) => dialog.contains(document.activeElement)) || open.pop() || document.body;
  if ($("notice").parentElement !== host) host.append($("notice"));
  $("notice").textContent = message;
  $("notice").hidden = false;
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 4200);
}

function failureMessage(status) {
  if (status === 400) return t("操作未完成，请刷新后重试。");
  if (status === 401 || status === 403) return t("主机拒绝了请求，请刷新后重试。");
  if (status === 402) return t("请在主机上登录并开通试用或订阅。");
  if (status === 404) return t("歌曲或歌单已不存在，请刷新页面。");
  if (status === 409) return t("播放状态刚刚变化，已刷新。请再试一次。");
  if (status === 422) return t("操作未完成，请刷新后重试。");
  if (status >= 500) return t("主机未能完成操作，请稍后重试。");
  if (status) return t("操作未完成，请刷新后重试。");
  return t("无法连接主机，请检查 Mac 和网络连接。");
}

async function api(path, body, options = {}) {
  // A request that hangs (for example after a Wi-Fi switch) must fail so polling and busy controls recover.
  const timeout = options.timeout ?? (body === undefined && !options.method ? 10000 : 60000);
  const controller = new AbortController();
  const abort = () => controller.abort();
  options.signal?.addEventListener("abort", abort, { once: true });
  if (options.signal?.aborted) abort();
  const timer = setTimeout(abort, timeout);
  try {
    return await apiRequest(path, body, options, controller.signal);
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", abort);
  }
}

async function apiRequest(path, body, { binary = false, method, serverErrors = false, subscriptionGuide = true, timeout } = {}, signal) {
  const libraryRead = path === "/api/library" && body === undefined && !method;
  const cached = libraryRead && lastLibraryResponse;
  const headers = body === undefined ? {} : { "Content-Type": "application/json" };
  if (cached) headers["If-None-Match"] = cached.tag;
  let response;
  try {
    response = await fetch(path, {
      method: method || (body === undefined ? "GET" : "POST"),
      headers,
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      cache: "no-store",
      signal,
    });
  } catch {
    throw new Error(failureMessage());
  }
  if (response.status === 304 && cached) return cached.value;
  if (!response.ok) {
    let message = failureMessage(response.status);
    if (response.status === 402) {
      try {
        const value = await response.json();
        if (value.error === "subscription_required" && subscriptionGuide && window.karahimeSubscription) {
          return window.karahimeSubscription.requireForSong(() =>
            api(path, body, { binary, method, serverErrors, subscriptionGuide: false, timeout }));
        }
      } catch { /* Keep the safe message for invalid responses. */ }
    }
    if (serverErrors && (response.status === 400 || response.status === 429)) {
      try {
        const value = await response.json();
        if (response.status === 429) {
          if (value.error === "正在读取其他视频链接，请稍后重试。") message = value.error;
        } else if (typeof value.error === "string" && value.error.length <= 240) message = value.error;
      } catch { /* Keep the generic message for invalid responses. */ }
    }
    const error = new Error(t(message));
    error.status = response.status;
    throw error;
  }
  try {
    const value = binary ? await response.blob() : await response.json();
    if (libraryRead) {
      const tag = response.headers?.get("ETag");
      lastLibraryResponse = tag ? { tag, value } : null;
    }
    return value;
  } catch {
    throw new Error(t("未能读取主机响应，请重试。"));
  }
}

function requestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  // getRandomValues also works on an ordinary HTTP LAN origin.
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function imageUrl(value) {
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

function timeLabel(milliseconds) {
  if (!Number.isFinite(milliseconds) || milliseconds <= 0) return "";
  const seconds = Math.round(milliseconds / 1000);
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function scheduleRefresh(callback, interval) {
  refreshSchedules.push([callback, interval]);
}

async function requestResources(body) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(body === undefined ? "/api/resources" : "/api/resources/download", {
      method: body === undefined ? "GET" : "POST",
      headers: body === undefined ? { Accept: "application/json" } : {
        Accept: "application/json", "Content-Type": "application/json",
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
      signal: controller.signal,
    });
    if (!response.ok) throw new Error("Resource request failed");
    const fresh = await response.json();
    if (!fresh || !["missing", "downloading", "preparing", "failed", "ready"].includes(fresh.status)) {
      throw new Error("Invalid resource status");
    }
    return fresh;
  } finally {
    clearTimeout(timeout);
  }
}

function renderResources() {
  if (resourcesReady) return;
  const status = resourcesState?.status;
  const total = Number.isFinite(resourcesState?.total_bytes) ? Math.max(0, resourcesState.total_bytes) : 0;
  const downloaded = Number.isFinite(resourcesState?.downloaded_bytes) ? Math.max(0, resourcesState.downloaded_bytes) : 0;
  const fraction = Number.isFinite(resourcesState?.fraction) ? Math.max(0, Math.min(1, resourcesState.fraction)) : null;
  const downloading = status === "downloading" || resourcesDownloadBusy;
  const preparing = status === "preparing" || (downloading && fraction === 1);
  const checking = !resourcesState && !resourcesError;
  setText($("resources-heading"), resourcesError ? t("暂时无法检查必要资源") : preparing ? t("正在完成准备…")
    : downloading ? t("正在下载必要资源…") : status === "failed" ? t("必要资源未准备完成")
      : checking ? t("正在检查必要资源…") : t("下载必要资源"));
  setText($("resources-description"), resourcesError ? t("请检查 Mac 和网络连接后重试。")
    : status === "failed" ? t("下载未完成，请重试。")
      : preparing ? t("准备完成后自动进入点歌界面。")
        : downloading ? t("下载完成后自动进入点歌界面。")
          : checking ? t("准备完成后即可开始点歌。") : t("首次使用需下载必要资源。"));
  $("resources-size").hidden = total <= 0;
  setText($("resources-size"), downloading || preparing
    ? `${cacheBytes(Math.min(downloaded, total))} / ${cacheBytes(total)}`
    : t("需要下载约 {0}", [cacheBytes(Math.max(0, total - downloaded))]));
  const progress = $("resources-progress");
  progress.hidden = !downloading && !preparing;
  if (fraction !== null) progress.value = fraction;
  else progress.removeAttribute("value");
  $("resources-progress-label").hidden = progress.hidden;
  setText($("resources-progress-label"), preparing ? t("正在完成准备…") : fraction === null ? t("下载中…") : `${Math.floor(fraction * 100)}%`);
  const button = $("resources-download");
  button.hidden = checking || downloading || preparing;
  button.disabled = resourcesBusy || resourcesDownloadBusy || button.hidden;
  setText(button, resourcesError ? t("重新检查") : status === "failed" ? t("重试下载") : t("下载并开始"));
  $("resources-dialog").setAttribute("aria-busy", String(resourcesBusy || downloading || preparing));
  if (!button.hidden && !button.disabled && document.activeElement === $("resources-dialog")) button.focus();
}

function startApplication() {
  if (resourcesReady) return;
  resourcesReady = true;
  clearTimeout(resourcesTimer);
  document.querySelector(".room").inert = false;
  document.querySelector(".playback-bar").inert = false;
  $("resources-dialog").close();
  $("search-button").disabled = false;
  for (const [callback, interval] of refreshSchedules) setInterval(callback, interval);
  refreshMicrophone();
  refreshRecording();
  refreshPresentation();
  refreshState().finally(() => refreshDiscovery());
  window.dispatchEvent(new CustomEvent("karahime:app-ready"));
}

window.karahimeWalkthroughHost = {
  isReady: () => resourcesReady,
  getSnapshot: () => ({
    view: document.body.dataset.view || "search",
    songMode,
    playbackCollapsed: document.body.dataset.playbackCollapsed === "true",
  }),
  setViewVisual(view) {
    if (!["search", "queue", "library"].includes(view)) return;
    document.body.dataset.view = view;
    for (const button of document.querySelectorAll("[data-view-target]")) {
      const selected = button.dataset.viewTarget === view;
      button.classList.toggle("active", selected);
      button.setAttribute("aria-pressed", String(selected));
    }
  },
  setPlaybackCollapsed,
  restore(snapshot) {
    if (snapshot) {
      setPlaybackCollapsed(snapshot.playbackCollapsed);
      setView(snapshot.view);
      setSongMode(snapshot.songMode);
    }
    if (state) {
      renderState(true);
      renderQueue();
    }
    if (microphoneState) renderMicrophone(true);
    renderSearchButton();
  },
};

async function refreshResources() {
  if (!window.karahimePreferences.isReady()) return;
  if (resourcesReady || resourcesBusy || resourcesDownloadBusy) return;
  clearTimeout(resourcesTimer);
  resourcesBusy = true;
  renderResources();
  try {
    resourcesState = await requestResources();
    resourcesError = false;
    if (resourcesState.status === "ready") startApplication();
  } catch {
    resourcesError = true;
  } finally {
    resourcesBusy = false;
    renderResources();
    if (!resourcesReady) resourcesTimer = setTimeout(refreshResources, 1000);
  }
}

$("resources-download").addEventListener("click", async () => {
  if (resourcesReady || resourcesBusy || resourcesDownloadBusy) return;
  if (resourcesError) { refreshResources(); return; }
  if (!["missing", "failed"].includes(resourcesState?.status)) return;
  clearTimeout(resourcesTimer);
  resourcesDownloadBusy = true;
  renderResources();
  try {
    resourcesState = await requestResources({});
    resourcesError = false;
    if (resourcesState.status === "ready") startApplication();
  } catch {
    resourcesError = true;
  } finally {
    resourcesDownloadBusy = false;
    renderResources();
    if (!resourcesReady) refreshResources();
  }
});
$("resources-dialog").addEventListener("cancel", (event) => event.preventDefault());
$("resources-dialog").addEventListener("close", () => {
  if (!resourcesReady) $("resources-dialog").showModal();
});

function setView(view) {
  if (!["search", "queue", "library"].includes(view)) return;
  document.body.dataset.view = view;
  for (const button of document.querySelectorAll("[data-view-target]")) {
    const selected = button.dataset.viewTarget === view;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  if (!window.matchMedia("(max-width: 760px)").matches) {
    if (view === "search") $("query").focus();
    else $({ queue: "queue-section", library: "library-panel" }[view]).focus();
  }
  if (view === "library") { refreshLibrary(); refreshRecording(); }
  if (view === "search" && ["next", "charts"].includes(songMode)) refreshDiscovery();
  if (view === "search" && songMode === "inspiration") refreshInspiration();
}

function discoveryKind() {
  return songMode;
}

function discoveryKey() {
  const kind = discoveryKind();
  return kind === "charts" ? `charts:${$("chart-country").value}` : `${kind}:${discoveryContextSignature}`;
}

function discoverySeed() {
  return discoveryContextSignature ? JSON.stringify(JSON.parse(discoveryContextSignature).current) : "";
}

// Queue edits drop cached 推荐 lists, but the list on screen stays until the song changes or 刷新.
function visibleNextDiscovery() {
  return discoveryKind() === "next" && visibleDiscovery?.seed === discoverySeed() ? visibleDiscovery.response : undefined;
}

function setSongMode(mode) {
  if (!["next", "charts", "inspiration", "search"].includes(mode)) return;
  initialDiscovery = false;
  if (songMode !== mode) ++discoveryRevision;
  songMode = mode;
  $("search-panel").dataset.songMode = mode;
  for (const button of document.querySelectorAll("button[data-song-mode]")) {
    const selected = button.dataset.songMode === mode;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  $("search-options").hidden = mode !== "search";
  $("search-message").hidden = mode !== "search";
  $("search-results").hidden = mode !== "search";
  $("discovery-content").hidden = !["next", "charts"].includes(mode);
  $("chart-country").hidden = mode !== "charts";
  $("discovery-title").hidden = mode === "charts";
  $("song-inspiration").hidden = mode !== "inspiration";
  if (["next", "charts"].includes(mode)) refreshDiscovery();
  if (mode === "inspiration") refreshInspiration();
}

function setDiscoveryTitle(title) {
  title = t(title);
  setText($("discovery-title"), title);
  setText($("chart-country").querySelector(".picker-label"), title);
  $("chart-country").setAttribute("aria-label", t("选择榜单：{0}", [title]));
}

function renderDiscovery(response) {
  const kind = discoveryKind();
  const results = Array.isArray(response.results) ? response.results : [];
  if (initialDiscovery) {
    initialDiscovery = false;
    if (kind === "next" && response.status === "NO_RESULTS") {
      if (window.karahimeI18n.language() === "en") $("chart-country").value = "US";
      setSongMode("charts");
      return;
    }
  }
  // Only a list that shows recommendations carries a batch to continue from; a failed first load retries batch 0.
  if (kind === "next") visibleDiscovery = results.length ? { seed: discoverySeed(), response } : null;
  setDiscoveryTitle(kind === "next" ? response.title || t("接着唱什么") : chartCountries.find(([country]) => country === $("chart-country").value)?.[1] || t("热门榜单"));
  const failed = response.status === "FAIL";
  setText($("discovery-status"), failed ? t("加载失败，请重试。") : !results.length
    ? kind === "next" ? response.seed ? t("暂无推荐，试试“灵感”。") : t("点一首歌后查看推荐。")
      : t("这个地区暂无可点播的歌曲。")
    : "");
  $("discovery-status").hidden = !!results.length && !failed;
  setText($("discovery-refresh"), failed ? t("重试") : t("刷新"));
  $("discovery-refresh").disabled = false;
  $("discovery-results").removeAttribute("aria-busy");
  const container = $("discovery-results");
  const signature = JSON.stringify([kind, results]);
  if (container.dataset.results !== signature) {
    container.replaceChildren(...results.map((result, index) => resultCard(result, index + 1, { otherVersions: true })));
    container.dataset.results = signature;
  }
}

async function refreshDiscovery(force = false) {
  if (!resourcesReady || !["next", "charts"].includes(songMode) || document.body.dataset.view !== "search") return;
  const key = discoveryKey();
  if (!force && discoveryDocuments.has(key)) { renderDiscovery(discoveryDocuments.get(key)); return; }
  if (discoveryPending?.key === key && discoveryPending.revision === discoveryRevision) return;
  const revision = ++discoveryRevision;
  const kind = discoveryKind();
  const seed = discoverySeed();
  const previous = discoveryDocuments.get(key) || visibleNextDiscovery();
  const fallback = kind === "next" ? previous : null;
  // A queue edit during the request changes only the cache key; the answer still belongs on screen.
  const stillShown = () => revision === discoveryRevision && songMode !== "search"
    && (key === discoveryKey() || (kind === "next" && seed === discoverySeed()));
  const batch = kind === "next" ? (previous?.batch || 0) + (force && previous ? 1 : 0) : 0;
  discoveryPending = { key, revision };
  setDiscoveryTitle(kind === "next" ? t("接着唱什么") : chartCountries.find(([country]) => country === $("chart-country").value)?.[1] || t("热门榜单"));
  $("discovery-status").hidden = false;
  $("discovery-status").textContent = kind === "next" ? t("读取推荐中…") : t("读取榜单中…");
  $("discovery-refresh").disabled = true;
  $("discovery-refresh").textContent = t("读取中");
  $("discovery-results").setAttribute("aria-busy", "true");
  try {
    const country = $("chart-country").value;
    const params = new URLSearchParams({ kind, country, batch });
    if (force && kind === "next") for (const row of previous?.results || []) params.append("exclude", row.asset_key);
    const response = await api(`/api/discovery?${params}`, undefined, { timeout: 30000 });
    if (!stillShown()) return;
    if (response.status !== "FAIL" && key === discoveryKey()) discoveryDocuments.set(key, response);
    renderDiscovery(response.status === "FAIL" && fallback ? { ...fallback, status: "FAIL" } : response);
  } catch (error) {
    if (!stillShown()) return;
    renderDiscovery({ ...fallback, status: "FAIL", results: fallback?.results || [] });
    $("discovery-status").textContent = error.message;
  } finally {
    if (discoveryPending?.revision === revision) discoveryPending = null;
  }
}

function updateDiscoveryContext() {
  const queued = [...new Set((state?.items || []).filter((item) => ["queued", "playing"].includes(item.status)).map(songKey))].sort();
  const current = state?.current ? [state.current.id, songKey(state.current)] : null;
  const signature = JSON.stringify({ current, queued });
  if (signature === discoveryContextSignature) return;
  const seedChanged = !discoveryContextSignature || JSON.stringify(JSON.parse(discoveryContextSignature).current) !== JSON.stringify(current);
  discoveryContextSignature = signature;
  for (const key of discoveryDocuments.keys()) if (!key.startsWith("charts:")) discoveryDocuments.delete(key);
  // Queue edits only invalidate the cache; a visible list is replaced when the song changes or on refresh.
  if (seedChanged && ["next", "charts"].includes(songMode) && discoveryKind() !== "charts") {
    ++discoveryRevision;
    refreshDiscovery();
  }
}

function inspirationSong(song) {
  const button = element("button", "inspiration-song");
  button.type = "button";
  button.dataset.query = song.query || [song.artist, song.title].filter(Boolean).join(" ");
  button.setAttribute("aria-label", t("搜索版本：{0}，{1}", [song.title, song.artist || ""]));
  button.append(element("strong", "", song.title), element("span", "", song.artist || ""));
  button.addEventListener("click", () => searchSongVersions(button.dataset.query));
  return button;
}

function inspirationTheme(theme) {
  const section = element("section", "inspiration-theme");
  section.dataset.collection = theme.id;
  const songs = Array.isArray(theme.songs) ? theme.songs : [];
  const heading = element("div", "inspiration-theme-heading");
  heading.append(element("h3", "", t(theme.title)), element("span", "inspiration-song-count", t("{0} 首", [songs.length])));
  section.append(heading);
  if (!songs.length) {
    section.append(element("p", "inspiration-status muted", theme.status === "FAIL" ? t("歌单加载失败，刷新可重试。") : t("暂无曲目。")));
    return section;
  }
  if (theme.status === "FAIL") section.append(element("p", "inspiration-status muted", t("已加载 {0} 首，部分曲目加载失败。", [songs.length])));

  const totalPages = Math.ceil(songs.length / inspirationPageSize);
  const songList = element("div", "inspiration-song-list");
  const pager = element("nav", "inspiration-pagination");
  pager.setAttribute("aria-label", t("{0}翻页", [t(theme.title)]));
  const previous = element("button", "inspiration-page-prev", t("上一页"));
  const next = element("button", "inspiration-page-next", t("下一页"));
  previous.type = next.type = "button";
  const status = element("span", "inspiration-page-status");
  status.setAttribute("aria-live", "polite");
  const showPage = (requestedPage) => {
    const page = Math.max(1, Math.min(requestedPage, totalPages));
    inspirationPages.set(theme.id, page);
    section.dataset.page = String(page);
    const start = (page - 1) * inspirationPageSize;
    songList.replaceChildren(...songs.slice(start, start + inspirationPageSize).map(inspirationSong));
    status.textContent = `${page} / ${totalPages}`;
    previous.disabled = page === 1;
    next.disabled = page === totalPages;
  };
  previous.addEventListener("click", () => showPage(inspirationPages.get(theme.id) - 1));
  next.addEventListener("click", () => showPage(inspirationPages.get(theme.id) + 1));
  pager.append(previous, status, next);
  section.append(songList, pager);
  showPage(inspirationPages.get(theme.id) || 1);
  return section;
}

function renderInspiration(response) {
  const collections = Array.isArray(response.collections) ? response.collections : [];
  const failures = collections.some((row) => row.status === "FAIL");
  setText($("inspiration-status"), response.status === "FAIL" ? t("歌单加载失败，请重试。")
    : failures ? t("部分歌单加载失败，刷新可重试。")
    : !collections.some((row) => row.songs?.length) ? t("暂无歌单。") : "");
  setText($("inspiration-refresh"), response.status === "FAIL" ? t("重试") : t("刷新"));
  $("inspiration-refresh").disabled = false;
  $("inspiration-themes").setAttribute("aria-busy", "false");
  const container = $("inspiration-themes");
  const signature = JSON.stringify(collections);
  if (container.dataset.collections !== signature) {
    container.replaceChildren(...collections.map(inspirationTheme));
    container.dataset.collections = signature;
  }
}

async function refreshInspiration(force = false) {
  if (songMode !== "inspiration" || document.body.dataset.view !== "search" || inspirationBusy) return;
  if (force) inspirationDocument = null;
  if (inspirationDocument && !force) { renderInspiration(inspirationDocument); return; }
  inspirationBusy = true;
  $("inspiration-status").textContent = t("读取在线歌单中…");
  $("inspiration-refresh").disabled = true;
  $("inspiration-refresh").textContent = t("读取中");
  $("inspiration-themes").setAttribute("aria-busy", "true");
  try {
    const response = await api("/api/inspiration", undefined, { method: force ? "POST" : "GET", timeout: 30000 });
    if (force) {
      // Refreshed source content starts every collection again at its first page, even when unchanged.
      inspirationPages.clear();
      delete $("inspiration-themes").dataset.collections;
    }
    if (response.status !== "FAIL") inspirationDocument = response;
    else inspirationDocument = null;
    if (songMode === "inspiration") renderInspiration(response);
  } catch (error) {
    inspirationDocument = null;
    if (songMode === "inspiration") {
      renderInspiration({ status: "FAIL", collections: [] });
      $("inspiration-status").textContent = error.message;
    }
  } finally {
    inspirationBusy = false;
  }
}

function searchSongVersions(query) {
  if (searching || sharedUrlBusy) { notice(t("正在搜索，请稍候。")); return; }
  $("query").value = query;
  setProviderFilter("all");
  setSongMode("search");
  $("search-form").requestSubmit();
}

function otherVersionQuery(result) {
  const artist = typeof result.artist === "string" ? result.artist.trim() : "";
  const original = typeof result.title === "string" ? result.title.trim() : "";
  const versionTerms = /official|music\s*video|lyric|karaoke|instrumental|audio|\bmv\b|\bhd\b|\b4k\b|官方|字幕|伴奏|纯音频|純音訊/i;
  const title = original.replace(/[([【（]([^\])】）]*)[\])】）]/g, (part, label) => versionTerms.test(label) ? " " : part)
    .replace(/\s+(?:[-|–—]\s*)?(?:official\s+(?:music\s+)?video|music\s+video|official\s+audio|lyrics?\s+video)\s*$/i, "")
    .replace(/\s+/g, " ").trim() || original;
  return artist && !title.toLocaleLowerCase().includes(artist.toLocaleLowerCase()) ? `${artist} ${title}` : title;
}

for (const button of document.querySelectorAll("button[data-song-mode]")) {
  button.addEventListener("click", () => setSongMode(button.dataset.songMode));
}
$("chart-country").addEventListener("click", () => {
  $("chart-choices").replaceChildren(...chartCountries.map(([country, name]) => {
    const marker = { TW: t("中"), HK: t("粤") }[country] || country;
    const button = pickerChoice(t(name), "", marker, $("chart-country").value === country);
    button.dataset.chartCountry = country;
    button.addEventListener("click", () => {
      const changed = $("chart-country").value !== country;
      if (changed) $("chart-country").value = country;
      $("chart-dialog").close();
      if (changed) { ++discoveryRevision; refreshDiscovery(); }
    });
    return button;
  }));
  $("chart-country").setAttribute("aria-expanded", "true");
  $("chart-dialog").showModal();
  $("chart-choices").querySelector('[aria-current="true"]')?.focus({ preventScroll: true });
});
$("chart-close").addEventListener("click", () => $("chart-dialog").close());
$("chart-dialog").addEventListener("close", () => $("chart-country").setAttribute("aria-expanded", "false"));
$("discovery-refresh").addEventListener("click", () => refreshDiscovery(true));
$("inspiration-refresh").addEventListener("click", () => refreshInspiration(true));

function setProviderFilter(provider) {
  if (!["all", "youtube", "youtube_music", "bilibili"].includes(provider)) return;
  if (provider !== providerFilter) searchPage = 1;
  providerFilter = provider;
  $("search-results").dataset.filter = provider;
  for (const button of document.querySelectorAll("[data-provider-filter]")) {
    const selected = button.dataset.providerFilter === provider;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  applyResultFilter();
}

function applyResultFilter() {
  const cards = [...$("search-results").querySelectorAll(".result-card")];
  const matching = cards.filter((card) => providerFilter === "all" || card.dataset.provider === providerFilter);
  // The ranked candidate pool is shown ten at a time; paging never searches again.
  const pager = $("search-results").querySelector(".search-pagination");
  const pages = Math.max(1, Math.ceil(matching.length / searchPageSize));
  searchPage = Math.max(1, Math.min(searchPage, pages));
  const shown = new Set(pager ? matching.slice((searchPage - 1) * searchPageSize, searchPage * searchPageSize) : matching);
  for (const card of cards) card.hidden = !shown.has(card);
  // A source that failed says so instead of looking as if it found nothing.
  const failures = [...$("search-results").querySelectorAll(".source-message[data-provider]")];
  for (const message of failures) message.hidden = providerFilter !== "all" && message.dataset.provider !== providerFilter;
  const failed = failures.some((message) => !message.hidden);
  for (const group of $("search-results").querySelectorAll(".source-group")) {
    const children = [...group.querySelectorAll(".result-card")];
    group.hidden = (group.dataset.provider !== "mixed" && providerFilter !== "all" && group.dataset.provider !== providerFilter)
      || (children.length > 0 && !children.some((card) => shown.has(card)) && !failed);
  }
  $("search-results").querySelector("[data-filter-empty]")?.remove();
  if (cards.length && !shown.size && !failed) {
    const empty = element("p", "empty", t("这个来源没有搜索结果。"));
    empty.dataset.filterEmpty = "true";
    $("search-results").append(empty);
  }
  if (pager) {
    pager.hidden = pages < 2;
    setText(pager.querySelector(".search-page-status"), `${searchPage} / ${pages}`);
    pager.querySelector(".search-page-prev").disabled = searchPage === 1;
    pager.querySelector(".search-page-next").disabled = searchPage === pages;
  }
}

function searchPager() {
  const pager = element("nav", "search-pagination");
  pager.setAttribute("aria-label", t("{0}翻页", [t("搜索结果")]));
  const previous = element("button", "search-page-prev", t("上一页"));
  const next = element("button", "search-page-next", t("下一页"));
  previous.type = next.type = "button";
  const status = element("span", "search-page-status");
  status.setAttribute("aria-live", "polite");
  const turn = (step) => {
    searchPage += step;
    applyResultFilter();
    // A new page starts at the top of the list, not at the pager below it.
    if (pager.parentElement.getBoundingClientRect().top < 0) pager.parentElement.scrollIntoView({ block: "start" });
  };
  previous.addEventListener("click", () => turn(-1));
  next.addEventListener("click", () => turn(1));
  pager.append(previous, status, next);
  return pager;
}

for (const button of document.querySelectorAll("[data-view-target]")) {
  button.addEventListener("click", () => setView(button.dataset.viewTarget));
}
for (const button of document.querySelectorAll("[data-provider-filter]")) {
  button.addEventListener("click", () => setProviderFilter(button.dataset.providerFilter));
}

function songMetadata(item, { includeSource = true } = {}) {
  const text = (value) => typeof value === "string" ? value.trim() : "";
  const catalogueNames = item.music_video_type === "MUSIC_VIDEO_TYPE_OMV" && Array.isArray(item.artists)
    ? item.artists.map((artist) => text(artist?.name)).filter(Boolean).join(" / ") : "";
  const artist = text(item.artist) || catalogueNames;
  const uploader = text(item.uploader);
  const album = text(typeof item.album === "object" && item.album ? item.album.name : item.album);
  const source = includeSource ? names[item.provider || item.source] || "" : "";
  return {
    text: [artist || uploader, album, source].filter(Boolean).join(" · "),
    label: [artist ? t("歌手：{0}", [artist]) : uploader ? t("上传者：{0}", [uploader]) : "",
      album ? t("专辑：{0}", [album]) : "", source ? t("来源：{0}", [source]) : ""].filter(Boolean).join("，"),
  };
}

function songKey(item) {
  if (item.asset_key) return item.asset_key;
  const provider = item.provider || item.source;
  return provider && item.video_id ? `${provider === "youtube_music" ? "youtube" : provider}:${item.video_id}:${item.subitem_id || "single"}` : "";
}

function songVersion(item) {
  return versionLabels[item.version_kind] ? item.version_kind
    : item.instrumental_hint ? "instrumental" : item.media_kind === "audio" ? "audio" : null;
}

function updateSongBadges(row, item) {
  badgeSongs.set(row, item);
  const availability = state?.song_availability?.[songKey(item)] || item;
  const complete = availability.preparation_complete === true;
  const signature = JSON.stringify([complete]);
  if (row.dataset.signature === signature) return;
  row.dataset.signature = signature;
  row.replaceChildren();
  if (complete) {
    const completeBadge = element("span", "availability-badge");
    completeBadge.dataset.availability = "complete";
    completeBadge.setAttribute("role", "img");
    completeBadge.setAttribute("aria-label", t("可直接播放"));
    completeBadge.title = t("已准备好，按点歌顺序播放");
    completeBadge.append(uiIcon("check", "local-check"));
    row.append(completeBadge);
  }
}

function songBadges(item) {
  const row = element("div", "song-badges song-readiness");
  updateSongBadges(row, item);
  return row;
}

function renderSongBadges() {
  for (const row of document.querySelectorAll(".song-badges")) {
    const item = badgeSongs.get(row);
    if (item) updateSongBadges(row, item);
  }
}

function setSongIcon(button, icon, label) {
  const names = { sing: "mic-vocal", up: "arrow-up", trash: "trash", retry: "rotate-ccw", source: "music",
    pending: "loader-circle", success: "check", playlist: "list-plus", play: "play", download: "download",
    player: "tv", reveal: "folder-open", delete: "trash" };
  const graphic = uiIcon(names[icon], `action-icon${icon === "pending" ? " is-loading" : ""}`);
  if (icon === "success") graphic.style.color = "var(--theme-c-73d1b9, #73d1b9)";
  graphic.setAttribute("aria-hidden", "true");
  button.replaceChildren(graphic);
  button.setAttribute("aria-label", label);
  button.title = label;
}

function songAction(icon, label, className = "small-action") {
  const button = element("button", `${className} song-action`);
  button.type = "button";
  setSongIcon(button, icon, label);
  return button;
}

function feedbackButtons(key) {
  return [...document.querySelectorAll("[data-feedback-key]")].filter((button) => button.dataset.feedbackKey === key);
}

function paintButtonSuccess(button, until) {
  setSongIcon(button, "success", button._successLabel);
  button.dataset.feedbackUntil = String(until);
}

function bindButtonFeedback(button, key, restore, successLabel) {
  button.dataset.feedbackKey = key;
  button._restoreFeedback = restore;
  button._successLabel = successLabel;
  restore();
  const until = buttonSuccessUntil.get(key);
  if (until > Date.now()) paintButtonSuccess(button, until);
}

function clearButtonFeedback(key) {
  buttonSuccessUntil.delete(key);
  for (const button of feedbackButtons(key)) {
    delete button.dataset.feedbackUntil;
    button._restoreFeedback();
  }
}

function acknowledgeButton(key) {
  const until = Date.now() + 2000;
  buttonSuccessUntil.set(key, until);
  for (const button of feedbackButtons(key)) paintButtonSuccess(button, until);
  setTimeout(() => {
    if (buttonSuccessUntil.get(key) !== until) return;
    buttonSuccessUntil.delete(key);
    for (const button of feedbackButtons(key)) {
      if (button.dataset.feedbackUntil === String(until)) {
        delete button.dataset.feedbackUntil;
        button._restoreFeedback();
      }
    }
  }, 2000);
}

function queuedSongKeys() {
  return new Set((state?.items || []).filter((item) => ["queued", "playing"].includes(item.status)).map(songKey).filter(Boolean));
}

function bindEnqueueFeedback(button, item, key) {
  button.dataset.enqueueKey = songKey(item);
  const title = item.title || t("歌曲");
  bindButtonFeedback(button, key, () => {
    const queued = queuedSongKeys().has(button.dataset.enqueueKey);
    button.dataset.queued = String(queued);
    setSongIcon(button, queued ? "success" : "sing", t(queued ? "已点：{0}" : "点歌：{0}", [title]));
  }, t("已点：{0}", [title]));
}

function renderEnqueueButtons() {
  const queued = queuedSongKeys();
  for (const button of document.querySelectorAll("[data-enqueue-key]")) {
    if (button.dataset.pending === "true") continue;
    if (button.dataset.queued !== String(queued.has(button.dataset.enqueueKey))) button._restoreFeedback();
  }
}

function playlistFeedbackKey(body) { return `playlist:${JSON.stringify(body)}`; }

function playlistButton(item, body) {
  const label = t("加入歌单：{0}", [item.title || t("歌曲")]);
  const button = songAction("playlist", label);
  bindButtonFeedback(button, playlistFeedbackKey(body), () => setSongIcon(button, "playlist", label), t("已加入歌单：{0}", [item.title || t("歌曲")]));
  button.disabled = !body.result_token && !Number.isInteger(body.queue_item_id) && !Number.isInteger(body.history_id);
  button.addEventListener("click", () => openPlaylistDialog(item, body));
  return button;
}

function libraryLists() {
  const lists = (libraryState?.playlists || []).map(list => list.system && list.id === "history"
    ? { ...list, name: t("唱过的歌") } : list);
  if (!lists.some((list) => list.id === "history")) lists.push({ id: "history", name: t("唱过的歌"), system: true, songs: [] });
  lists.push({ id: "recordings", name: t("我的录音"), system: true });
  return lists;
}

function selectedPlaylist() {
  return libraryLists().find((list) => String(list.id) === selectedPlaylistId);
}

function playlistDetail(list) {
  return list.id === "recordings" ? t("已保存的录音") : t("{0} 首歌曲", [list.songs?.length || 0]);
}

function selectPlaylist(id) {
  selectedPlaylistId = String(id);
  renderLibrary();
  if (selectedPlaylistId === "recordings") refreshRecording();
}

function renderPlaylistChoices(lists) {
  const adding = playlistDialogMode === "add";
  const options = adding ? lists.filter((list) => !list.system) : lists;
  const container = $("playlist-choices");
  const signature = JSON.stringify([playlistDialogMode, selectedPlaylistId, options.map((list) => [list.id, list.name, playlistDetail(list)])]);
  if (container.dataset.lists !== signature) {
    const focusedId = document.activeElement?.dataset.playlistId;
    const scrollTop = container.parentElement.scrollTop;
    container.replaceChildren(...(options.length ? options.map((list) => {
      const button = pickerChoice(list.name, playlistDetail(list), uiIcon(list.id === "recordings" ? "mic" : "list-music"), !adding && String(list.id) === selectedPlaylistId);
      button.dataset.playlistId = list.id;
      button.setAttribute("aria-label", t("{0}：{1}，{2}", [adding ? t("加入歌单") : t("切换到"), list.name, playlistDetail(list)]));
      button.addEventListener("click", () => {
        if (libraryBusy) return;
        if (playlistDialogMode === "add") addToPlaylist(String(list.id));
        else { selectPlaylist(list.id); $("playlist-dialog").close(); }
      });
      return button;
    }) : [element("p", "empty", t("还没有歌单"))]));
    container.dataset.lists = signature;
    if (focusedId) [...container.querySelectorAll("button")].find((button) => button.dataset.playlistId === focusedId)?.focus({ preventScroll: true });
    container.parentElement.scrollTop = scrollTop;
  }
  for (const button of container.querySelectorAll("button")) button.disabled = libraryBusy;
}

let reorderDragging = false;

// Rows follow the pointer; touch starts a drag after a hold so a swipe still scrolls.
function dragToReorder(container, draggable, drop) {
  const sortable = Sortable.create(container, {
    draggable, filter: "button", preventOnFilter: false,
    delay: 300, delayOnTouchOnly: true, touchStartThreshold: 6, fallbackTolerance: 4,
    forceFallback: true, fallbackOnBody: true, scrollSpeed: 14,
    animation: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 150,
    ghostClass: "is-drop-slot", fallbackClass: "is-dragged",
    // The playback bar covers the bottom of the window, so the lower scroll zone starts above the bar.
    scrollFn: (x, y, event, pointer) => (y < 0 && pointer.clientY > 72 ? "" : "continue"),
    onStart: () => {
      reorderDragging = true;
      document.body.dataset.reordering = "true";
      sortable.option("scrollSensitivity", document.querySelector(".playback-bar").offsetHeight + 72);
    },
    onEnd: (event) => {
      reorderDragging = false;
      delete document.body.dataset.reordering;
      drop(event.oldDraggableIndex !== event.newDraggableIndex);
    },
  });
  return sortable;
}

const librarySortable = dragToReorder($("library-songs"), ".library-song", async (moved) => {
  const list = selectedPlaylist();
  if (!moved || !list || list.system) { renderLibrary(); return; }
  // A list that changed during the drag gets the server's stale-order error, not a schema error.
  const songIds = [...$("library-songs").querySelectorAll(".library-song")].map((row) => Number(row.dataset.songId));
  await mutateLibrary(`/api/playlists/${list.id}/reorder`, { song_ids: songIds });
});

function renderLibrary() {
  if (reorderDragging) return;
  const lists = libraryLists();
  if (!lists.some((list) => String(list.id) === selectedPlaylistId)) selectedPlaylistId = lists.length ? String(lists[0].id) : "";
  const list = selectedPlaylist();
  setText($("library-select").querySelector(".picker-label"), list?.name || t("选择歌单"));
  setText($("library-selected-detail"), list ? playlistDetail(list) : "");
  $("library-select").setAttribute("aria-label", t("切换歌单：{0}", [list?.name || t("选择歌单")]));
  $("library-select").disabled = libraryBusy || !lists.length;
  renderPlaylistChoices(lists);
  const recordings = list?.id === "recordings";
  const reorder = !libraryBusy && !!list && !list.system;
  librarySortable.option("disabled", !reorder);
  $("library-songs").dataset.reorder = String(reorder);
  const bulk = $("library-enqueue");
  bindButtonFeedback(bulk, `/api/playlists/${list?.id}/enqueue`, () => {
    setText(bulk, t("全部点歌"));
    bulk.setAttribute("aria-label", t("全部点歌"));
    bulk.title = t("全部点歌");
  }, t("已点：{0}", [list?.name || t("歌单")]));
  $("library-enqueue").disabled = libraryBusy || bulk.dataset.pending === "true" || !list?.songs?.length;
  $("library-enqueue").hidden = recordings;
  $("recording-player").hidden = !recordings || !recordingAudioUrl;
  const remove = $("library-delete");
  remove.hidden = !!list?.system;
  remove.disabled = libraryBusy || !list || !!list.system;
  renderConfirmation(remove, String(list?.id || ""), "删除歌单", "确认删除歌单");
  for (const id of ["library-new", "library-import", "playlist-new", "playlist-create-submit", "playlist-create-cancel", "playlist-create-close", "playlist-name"]) $(id).disabled = libraryBusy;
  $("playlist-create").setAttribute("aria-busy", String(libraryBusy));
  setText($("library-status"), libraryError || (libraryBusy ? t("处理中") : ""));
  setText($("playlist-status"), libraryError || (libraryBusy ? t("处理中") : ""));
  setText($("playlist-create-status"), libraryError || (libraryBusy ? t("处理中") : ""));
  if (recordings) { renderSavedRecordings(); return; }
  const container = $("library-songs");
  delete container.dataset.recordings;
  const existing = new Map([...container.querySelectorAll(".library-song[data-song-id]")].map((row) => [row.dataset.songId, row]));
  const songs = list?.songs || [];
  const rows = songs.map((song) => {
    const signature = JSON.stringify([list.id, list.system, song]);
    const previous = existing.get(String(song.id));
    if (previous?.dataset.song === signature) return previous;
    const row = element("article", "library-song");
    row.dataset.songId = song.id;
    row.dataset.song = signature;
    const info = element("div", "song-info");
    const heading = element("div", "song-heading");
    heading.append(element("h3", "song-title", song.title || t("歌曲")), songBadges(song));
    info.append(heading);
    const metadata = songMetadata(song);
    if (metadata.text) info.append(element("p", "song-detail muted", metadata.text));
    const actions = element("div", "library-actions");
    const enqueue = songAction("sing", t("点歌：{0}", [song.title || t("歌曲")]));
    enqueue.dataset.libraryAction = "enqueue";
    enqueue.disabled = libraryBusy;
    const path = `/api/playlists/${list.id}/songs/${song.id}/enqueue`;
    bindEnqueueFeedback(enqueue, song, path);
    enqueue.addEventListener("click", () => enqueueLibrary(path, enqueue));
    const remove = songAction("trash", t("{0}：{1}", [list.id === "history" ? t("从最近播放移除") : t("移出歌单"), song.title || t("歌曲")]));
    remove.dataset.libraryAction = "remove";
    remove.disabled = libraryBusy;
    remove.addEventListener("click", () => mutateLibrary(`/api/playlists/${list.id}/songs/${song.id}`, undefined, { method: "DELETE" }));
    actions.append(enqueue);
    if (list.id === "history") actions.append(playlistButton(song, { history_id: song.id }));
    if (!list.system || list.id === "history") actions.append(remove);
    row.append(info, actions);
    return row;
  });
  if (!rows.length) {
    const message = list ? t("歌单为空") : t("还没有歌单");
    if (container.children.length !== 1 || !container.firstElementChild.classList.contains("empty")) {
      container.replaceChildren(element("p", "empty", message));
    } else setText(container.firstElementChild, message);
  } else {
    const retained = new Set(rows);
    for (const child of [...container.children]) if (!retained.has(child)) child.remove();
    rows.forEach((row, index) => {
      if (container.children[index] !== row) container.insertBefore(row, container.children[index] || null);
      for (const button of row.querySelectorAll("[data-library-action]")) button.disabled = libraryBusy || button.dataset.pending === "true";
    });
  }
  }

async function refreshLibrary() {
  if (libraryBusy || libraryStateBusy || reorderDragging || document.hidden || (document.body.dataset.view !== "library" && !$("playlist-dialog").open)) return;
  libraryStateBusy = true;
  const revision = libraryRevision;
  try {
    const fresh = await api("/api/library");
    if (revision !== libraryRevision) return;
    libraryState = fresh;
    libraryError = "";
    renderLibrary();
  } catch (error) { if (revision !== libraryRevision) return; libraryError = error.message; renderLibrary(); }
  finally { libraryStateBusy = false; }
}

async function mutateLibrary(path, body, { method, onError } = {}) {
  if (libraryBusy) return null;
  libraryBusy = true;
  ++libraryRevision;
  libraryError = "";
  renderLibrary();
  try {
    libraryState = await api(path, body, { method, serverErrors: true });
    return libraryState;
  } catch (error) {
    if (onError) onError(error.message);
    else libraryError = error.message;
    if (error.status === 400 && path.endsWith("/reorder")) {
      try { libraryState = await api("/api/library"); }
      catch { /* Keep the original ordering error available for retry. */ }
    }
    return null;
  }
  finally { libraryBusy = false; renderLibrary(); }
}

async function enqueueLibrary(path, button) {
  // Only the clicked button waits; enqueueing does not change the playlist, so the list stays usable.
  if (libraryBusy || button.dataset.pending === "true") return;
  clearButtonFeedback(path);
  libraryError = "";
  button.disabled = true;
  button.dataset.pending = "true";
  if (button.classList.contains("song-action")) setSongIcon(button, "pending", button.getAttribute("aria-label"));
  if (!pendingLibraryRequests.has(path)) pendingLibraryRequests.set(path, requestId());
  try {
    await api(path, { request_id: pendingLibraryRequests.get(path) });
    pendingLibraryRequests.delete(path);
    acknowledgeButton(path);
    await refreshState();
  } catch (error) { libraryError = error.message; notice(error.message); button._restoreFeedback(); }
  finally { delete button.dataset.pending; renderLibrary(); if (state) renderState(); }
}

async function openPlaylistDialog(item, body) {
  playlistDialogMode = "add";
  playlistTarget = body;
  libraryError = "";
  setText($("playlist-dialog-heading"), t("加入歌单"));
  $("playlist-target").textContent = item.title || t("歌曲");
  $("playlist-target").hidden = false;
  renderLibrary();
  $("playlist-dialog").showModal();
  await refreshLibrary();
}

function openPlaylistCreate() {
  libraryError = "";
  $("playlist-create").reset();
  renderLibrary();
  $("playlist-create-dialog").showModal();
}

$("playlist-create").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("playlist-name").value.trim();
  if (!name || libraryBusy) { if (!libraryBusy) $("playlist-name").focus(); return; }
  const fresh = await mutateLibrary("/api/playlists", { name });
  if (!fresh) { $("playlist-name").focus(); return; }
  const created = fresh.playlists.filter((list) => !list.system && list.name === name).pop();
  if (created) selectedPlaylistId = String(created.id);
  renderLibrary();
  $("playlist-create-dialog").close();
  if ($("playlist-dialog").open) {
    if (playlistDialogMode === "switch") $("playlist-dialog").close();
    else [...$("playlist-choices").querySelectorAll("button")].find((button) => button.dataset.playlistId === String(created?.id))?.focus();
  }
});
$("library-new").addEventListener("click", openPlaylistCreate);
$("playlist-new").addEventListener("click", openPlaylistCreate);
for (const id of ["playlist-create-cancel", "playlist-create-close"]) {
  $(id).addEventListener("click", () => $("playlist-create-dialog").close());
}
$("playlist-create-dialog").addEventListener("cancel", (event) => { if (libraryBusy) event.preventDefault(); });

function renderPlaylistImport() {
  const preview = playlistImportPreview;
  const busy = !!playlistImportBusy;
  $("playlist-import-results").setAttribute("aria-busy", String(busy));
  $("playlist-import-url").readOnly = busy;
  $("playlist-import-preview").disabled = busy;
  $("playlist-import-save").disabled = busy || !preview?.song_count;
  $("playlist-import-close").disabled = playlistImportBusy === "save";
  $("playlist-import-cancel").disabled = playlistImportBusy === "save";
  $("playlist-import-results").hidden = !preview;
  if (!preview) return;
  setText($("playlist-import-name"), preview.name);
  const skipped = preview.entries.length - preview.song_count;
  setText($("playlist-import-count"), skipped
    ? t("{0} 首可导入，{1} 项跳过", [preview.song_count, skipped])
    : t("{0} 首可导入", [preview.song_count]));
  $("playlist-import-missing").hidden = !preview.missing_count;
  if (preview.missing_count) setText($("playlist-import-missing"), t("来源另有 {0} 项未返回。", [preview.missing_count]));
  $("playlist-import-limit").hidden = !preview.truncated;
  const labels = { unavailable: "视频不可用", needs_video: "需选视频版本", duplicate: "重复视频", first_part: "导入第 1 P" };
  $("playlist-import-entries").replaceChildren(...preview.entries.map((entry) => {
    const row = element("li", "", entry.title || t("未命名视频"));
    if (labels[entry.status]) row.append(element("span", "playlist-import-entry-status", t(labels[entry.status])));
    return row;
  }));
}

$("library-import").addEventListener("click", () => {
  playlistImportController?.abort();
  playlistImportController = null;
  playlistImportBusy = "";
  playlistImportPreview = null;
  $("playlist-import-form").reset();
  $("playlist-import-help").open = false;
  $("playlist-import-bilibili-help").open = false;
  setText($("playlist-import-status"), "");
  renderPlaylistImport();
  $("playlist-import-dialog").showModal();
  $("playlist-import-url").focus();
});
for (const id of ["playlist-import-close", "playlist-import-cancel"]) {
  $(id).addEventListener("click", () => $("playlist-import-dialog").close());
}
$("playlist-import-dialog").addEventListener("cancel", (event) => {
  if (playlistImportBusy === "save") event.preventDefault();
});
$("playlist-import-dialog").addEventListener("close", () => {
  if (!$("playlist-import-dialog").open) playlistImportController?.abort();
});
$("playlist-import-url").addEventListener("input", () => {
  playlistImportPreview = null;
  setText($("playlist-import-status"), "");
  renderPlaylistImport();
});
$("playlist-import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = $("playlist-import-url").value.trim();
  if (!url || playlistImportBusy) return;
  const controller = new AbortController();
  playlistImportController = controller;
  playlistImportPreview = null;
  playlistImportBusy = "preview";
  setText($("playlist-import-status"), t("正在读取歌单…"));
  renderPlaylistImport();
  const isCurrent = () => playlistImportController === controller && $("playlist-import-dialog").open;
  try {
    const preview = await api("/api/playlists/import/preview", { url }, { serverErrors: true, signal: controller.signal });
    if (!isCurrent()) return;
    playlistImportPreview = preview;
    $("playlist-import-help").open = false;
    $("playlist-import-bilibili-help").open = false;
    setText($("playlist-import-status"), preview.song_count ? "" : t("这张歌单没有可导入的视频。"));
  } catch (error) {
    if (!isCurrent()) return;
    setText($("playlist-import-status"), error.message);
    const youtube = error.message === t("无法读取歌单。请检查链接及可见性，或稍后重试。");
    const bilibili = error.message === t("无法读取 B 站收藏夹。请检查链接及公开设置，或稍后重试。");
    if (youtube || bilibili) {
      $("playlist-import-help").open = youtube;
      $("playlist-import-bilibili-help").open = bilibili;
    }
  } finally {
    const current = isCurrent();
    if (playlistImportController === controller) playlistImportController = null;
    if (current) {
      playlistImportBusy = "";
      renderPlaylistImport();
      const focus = document.activeElement;
      if (playlistImportPreview && [document.body, $("playlist-import-url"), $("playlist-import-preview")].includes(focus)) {
        $("playlist-import-name").focus();
      } else if (focus === document.body) {
        $("playlist-import-status").focus();
      }
    }
  }
});
$("playlist-import-save").addEventListener("click", async () => {
  if (!playlistImportPreview?.song_count || playlistImportBusy || libraryBusy) return;
  playlistImportBusy = "save";
  setText($("playlist-import-status"), t("正在保存歌单…"));
  renderPlaylistImport();
  let failure = "";
  const fresh = await mutateLibrary("/api/playlists/import", { import_token: playlistImportPreview.import_token }, {
    onError: (message) => { failure = message; },
  });
  playlistImportBusy = "";
  const expired = failure === t("歌单预览已过期，请重新预览。");
  if (expired) playlistImportPreview = null;
  renderPlaylistImport();
  if (!fresh) {
    setText($("playlist-import-status"), failure);
    if (expired) $("playlist-import-preview").focus();
    else if (document.activeElement === document.body) $("playlist-import-save").focus();
    return;
  }
  const count = playlistImportPreview.song_count;
  $("playlist-import-dialog").close();
  selectPlaylist(fresh.imported_playlist_id);
  notice(t(playlistImportPreview.provider === "bilibili"
    ? "已导入 {0} 首歌曲。如果临时公开过收藏夹，现在可以关闭公开。"
    : "已导入 {0} 首歌曲。如果临时改过可见性，现在可以改回「私享」。", [count]));
});
$("library-select").addEventListener("click", async () => {
  playlistDialogMode = "switch";
  playlistTarget = null;
  libraryError = "";
  setText($("playlist-dialog-heading"), t("切换歌单"));
  $("playlist-target").hidden = true;
  renderLibrary();
  $("library-select").setAttribute("aria-expanded", "true");
  $("playlist-dialog").showModal();
  $("playlist-choices").querySelector('[aria-current="true"]')?.focus();
  await refreshLibrary();
});
$("library-enqueue").addEventListener("click", () => { const list = selectedPlaylist(); if (list) enqueueLibrary(`/api/playlists/${list.id}/enqueue`, $("library-enqueue")); });
$("library-delete").addEventListener("click", () => {
  const button = $("library-delete");
  const list = selectedPlaylist();
  if (button.disabled || !list || list.system) return;
  if (confirmSecondClick(button, String(list.id), renderLibrary)) {
    mutateLibrary(`/api/playlists/${list.id}`, undefined, { method: "DELETE" });
  }
});
$("playlist-close").addEventListener("click", () => $("playlist-dialog").close());
$("playlist-dialog").addEventListener("close", () => $("library-select").setAttribute("aria-expanded", "false"));
async function addToPlaylist(id) {
  if (!id || !playlistTarget || libraryBusy || !libraryState?.playlists?.some((list) => String(list.id) === id && !list.system)) return;
  const target = playlistTarget;
  clearButtonFeedback(playlistFeedbackKey(target));
  if (await mutateLibrary(`/api/playlists/${encodeURIComponent(id)}/songs`, target)) {
    if (playlistTarget === target) $("playlist-dialog").close();
    acknowledgeButton(playlistFeedbackKey(target));
  }
}
for (const id of ["playlist-dialog", "playlist-create-dialog", "playlist-import-dialog", "chart-dialog"]) {
  $(id).addEventListener("click", (event) => {
    if (event.target !== $(id) || (id === "playlist-create-dialog" && libraryBusy)
        || (id === "playlist-import-dialog" && playlistImportBusy === "save")) return;
    const rect = $(id).getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) $(id).close();
  });
}
scheduleRefresh(refreshLibrary, 5000);

function resultCard(result, index, { otherVersions = false } = {}) {
  const card = element("article", "result-card");
  card.dataset.provider = result.provider;
  const rank = Number.isInteger(result.chart_rank) && result.chart_rank > 0 ? result.chart_rank : index;
  const rankLabel = element("span", "song-rank", String(rank).padStart(2, "0"));
  rankLabel.setAttribute("aria-label", result.chart_rank ? t("榜单第 {0} 名", [rank]) : t("排序第 {0} 条", [rank]));
  const cover = element("div", "cover");
  const url = imageUrl(result.thumbnail_url);
  if (url) {
    const image = element("img");
    image.src = url;
    image.alt = "";
    image.loading = "lazy";
    image.referrerPolicy = "no-referrer";
    image.addEventListener("error", () => { image.remove(); cover.replaceChildren(uiIcon("music", "cover-icon")); });
    cover.append(image);
  } else cover.append(uiIcon("music", "cover-icon"));
  const info = element("div", "song-info");
  const title = element("h4", "song-title", result.title || t("未命名视频"));
  if (Number.isInteger(result.chart_rank) && result.chart_rank > 0) title.prepend(element("span", "chart-position", `#${rank}`));
  const version = songVersion(result);
  if (version) card.dataset.version = version;
  title.title = result.title || t("未命名视频");
  const heading = element("div", "song-heading");
  heading.append(title, songBadges(result));
  info.append(heading);
  const metadata = songMetadata(result, { includeSource: !otherVersions });
  if (result.too_long) {
    info.append(element("p", "song-detail muted", t("超过 10 分钟，无法点歌")));
  } else if (metadata.text) {
    const detail = element("p", "song-detail muted", metadata.text);
    detail.title = metadata.text;
    detail.setAttribute("aria-label", metadata.label);
    info.append(detail);
  }
  const duration = element("span", "song-duration", timeLabel(result.duration_ms) || "—");
  const add = songAction("sing", t("点歌：{0}", [result.title || t("未命名视频")]), "add-song");
  const feedbackKey = `search:${result.result_token}`;
  bindEnqueueFeedback(add, result, feedbackKey);
  add.disabled = !result.result_token;
  let pendingRequestId = null;
  const body = element("div", "result-body");
  body.tabIndex = add.disabled ? -1 : 0;
  body.setAttribute("role", "button");
  body.setAttribute("aria-label", t("点歌：{0}", [result.title || t("歌曲")]));
  body.setAttribute("aria-disabled", String(add.disabled));
  const enqueueResult = async (event) => {
    if (add.disabled || event?.detail > 1) return;
    clearButtonFeedback(feedbackKey);
    add.disabled = true;
    add.dataset.pending = "true";
    body.setAttribute("aria-disabled", "true");
    body.setAttribute("aria-busy", "true");
    setSongIcon(add, "pending", t("点歌中：{0}", [result.title || t("歌曲")]));
    pendingRequestId ||= requestId();
    try {
      await api("/api/queue", { result_token: result.result_token, request_id: pendingRequestId });
      pendingRequestId = null;
      acknowledgeButton(feedbackKey);
      await refreshState();
    } catch (error) {
      // Reuse the same ID when a lost response makes the singer retry.
      setSongIcon(add, "retry", t("重试点歌：{0}", [result.title || t("歌曲")]));
      notice(error.message);
    } finally {
      add.disabled = false;
      delete add.dataset.pending;
      body.setAttribute("aria-disabled", "false");
      body.removeAttribute("aria-busy");
      renderEnqueueButtons();
      if (add.dataset.queued === "true") add._restoreFeedback();
    }
  };
  add.addEventListener("click", enqueueResult);
  body.addEventListener("click", enqueueResult);
  body.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    if (!event.repeat) enqueueResult(event);
  });
  body.append(rankLabel, cover, info, duration);
  const actions = element("div", "result-actions");
  actions.append(add, playlistButton(result, { result_token: result.result_token }));
  if (otherVersions) {
    const versions = element("button", "small-action song-action other-versions");
    versions.type = "button";
    versions.title = t("其他版本");
    versions.setAttribute("aria-label", t("其他版本"));
    versions.dataset.query = otherVersionQuery(result);
    versions.disabled = !versions.dataset.query;
    versions.append(uiIcon("search", "action-icon"));
    versions.addEventListener("click", () => searchSongVersions(versions.dataset.query));
    actions.append(versions);
  }
  card.append(body, actions);
    return card;
}

// Source tabs follow the shown search response, so a source turned off in settings never shows one.
function showSourceTabs(providers) {
  for (const button of document.querySelectorAll("[data-provider-filter]")) {
    button.hidden = button.dataset.providerFilter !== "all" && !providers[button.dataset.providerFilter];
  }
}

function renderResults(response) {
  lastSearchResponse = response;
  const providers = response.providers || {};
  showSourceTabs(providers);
  if (providerFilter !== "all" && !providers[providerFilter]) providerFilter = "all";
  if (Array.isArray(response.results)) {
    const section = element("section", "source-group mixed-results");
    section.dataset.provider = "mixed";
    const heading = element("div", "source-heading");
    heading.append(element("h3", "", t("搜索结果")), element("span", "muted", t("{0} 个版本", [response.results.length])));
    section.append(heading);
    response.results.forEach((result, index) => section.append(resultCard(result, index + 1)));
    if (!response.results.length) section.append(element("p", "source-message muted", t("没有找到匹配版本，试试加上歌手。")));
    for (const provider of Object.keys(providers)) {
      if (providers[provider].status === "PASS") continue;
      const failure = element("p", "source-message muted", t("{0} 暂时无法搜索。", [names[provider]]));
      failure.dataset.provider = provider;
      section.append(failure);
    }
    section.append(searchPager());
    $("search-results").replaceChildren(section);
    $("search-results").classList.add("ranked-results");
    setProviderFilter(providerFilter);
    return;
  }
  $("search-results").classList.remove("ranked-results");
  const groups = [];
  for (const provider of ["youtube", "youtube_music", "bilibili"]) {
    if (!providers[provider]) continue;
    const source = providers[provider];
    const section = element("section", "source-group");
    section.dataset.provider = provider;
    const heading = element("div", "source-heading");
    heading.append(element("h3", "", names[provider]));
    const results = Array.isArray(source?.results) ? source.results : [];
    heading.append(element("span", "muted", source?.status === "PASS" ? t("{0} 个版本", [results.length]) : t("暂不可用")));
    section.append(heading);
    if (source?.status === "PASS" && results.length) {
      results.forEach((result, index) => section.append(resultCard(result, index + 1)));
    } else {
      section.append(element("p", "source-message muted", source?.status === "PASS"
        ? t("没有找到这个歌名，试试加上歌手。") : t("这个平台搜索失败，请重试。")));
    }
    groups.push(section);
  }
  $("search-results").replaceChildren(...groups);
  setProviderFilter(providerFilter);
}

function playbackUrl(text) {
  const match = text.match(/https?:\/\/[^\s<>"'，。]+/i);
  if (!match) return null;
  try { return new URL(match[0].replace(/[).,\]）】]+$/, "")).href; }
  catch { return null; }
}

function finishSharedUrl(url) {
  if (playbackUrl(pageUrl.searchParams.get("shared_url") || "") !== url) return;
  const current = new URL(window.location.href);
  current.searchParams.delete("shared_url");
  current.searchParams.delete("share_request");
  history.replaceState(null, "", `${current.pathname}${current.search}${current.hash}`);
  pageUrl.searchParams.delete("shared_url");
  try { sessionStorage.removeItem("karoki.shared-request"); } catch { /* Storage can be disabled. */ }
}

async function enqueueUrl(url) {
  if (!pendingUrlRequests.has(url)) pendingUrlRequests.set(url, requestId());
  const item = await api("/api/queue/url", { url, request_id: pendingUrlRequests.get(url) }, { serverErrors: true });
  pendingUrlRequests.delete(url);
  finishSharedUrl(url);
  await refreshState();
  return item;
}

let sharedUrlAttempted = false;
async function queueSharedUrl() {
  const url = playbackUrl(pageUrl.searchParams.get("shared_url") || "");
  if (!resourcesReady || !state || !url || sharedUrlAttempted || clientAllowsAutomaticShare === undefined) return;
  sharedUrlAttempted = true;
  setSongMode("search");
  $("query").value = url;
  if (!clientAllowsAutomaticShare) {
    renderSearchButton();
    return;
  }
  sharedUrlBusy = true;
  let id = pageUrl.searchParams.get("share_request");
  if (!id || !/^[a-z0-9_-]{8,100}$/i.test(id)) {
    id = null;
    try { const saved = JSON.parse(sessionStorage.getItem("karoki.shared-request") || "null"); if (saved?.url === url && typeof saved.id === "string" && /^[a-z0-9_-]{8,100}$/i.test(saved.id)) id = saved.id; } catch { /* Storage can be disabled. */ }
  }
  id ||= requestId();
  pendingUrlRequests.set(url, id);
  try { sessionStorage.setItem("karoki.shared-request", JSON.stringify({ url, id })); } catch { /* Storage can be disabled. */ }
  $("search-message").textContent = t("读取链接");
  $("search-button").disabled = true;
  $("search-spinner").toggleAttribute("hidden", false);
  setSearchLabel("读取链接");
  try {
    const item = await enqueueUrl(url);
    if ($("query").value === url) $("query").value = "";
    notice(t("已点：{0}", [item.title || t("歌曲")]));
    $("search-message").textContent = "";
    setView("queue");
  } catch (error) { $("search-message").textContent = error.message; }
  finally {
    sharedUrlBusy = false;
    $("search-button").disabled = false;
    $("search-spinner").toggleAttribute("hidden", true);
    renderSearchButton();
  }
}

function renderSearchButton() {
  if (window.karahimeWalkthrough?.isActive()) return;
  if (searching || sharedUrlBusy) return;
  setSearchLabel(playbackUrl($("query").value.trim()) ? "加入队列" : "搜索");
}

// The i18n marker follows the text, so a language change keeps the current state.
function setSearchLabel(key) {
  $("search-button-label").dataset.i18n = key;
  $("search-button-label").textContent = t(key);
}

$("query").addEventListener("input", () => {
  $("paste-hint").hidden = true;
  $("search-added").hidden = true;
  renderSearchButton();
});

$("paste-link").addEventListener("click", async () => {
  const input = $("query");
  const hint = $("paste-hint");
  let message = "无法读取剪贴板，请在搜索框中手动粘贴视频链接。";
  let url;
  try {
    url = playbackUrl(await navigator.clipboard.readText());
    if (!url) message = "剪贴板中没有视频链接，请先复制视频链接。";
  } catch {
    // Clipboard access may be unavailable on LAN pages or denied by the user.
  }
  if (input.value) return;
  if (url) {
    input.value = url;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    return;
  }
  input.focus();
  hint.dataset.i18n = message;
  hint.textContent = t(message);
  hint.hidden = false;
});

$("view-added").addEventListener("click", () => setView("queue"));

let queuedSearch = null;
let readingUrl = null;
$("search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = $("query").value.trim();
  if (!resourcesReady || !query || sharedUrlBusy) return;
  const url = playbackUrl(query);
  if (searching && url && url === readingUrl) {
    // A second press on the link being read would add the same song twice.
    queuedSearch = null;
    $("search-message").textContent = "";
    return;
  }
  if (searching) {
    // The host runs one search at a time; the newest query or playback URL runs next and replaces stale results.
    queuedSearch = query;
    $("search-message").textContent = url ? t("当前搜索完成后读取链接。") : t("当前搜索完成后搜索“{0}”。", [query]);
    return;
  }
  setSongMode("search");
  setView("search");
  searching = true;
  readingUrl = url;
  $("search-added").hidden = true;
  $("paste-hint").hidden = true;
  // Old results, their page and their language re-render go away before the new request starts.
  lastSearchResponse = null;
  searchPage = 1;
  $("search-results").replaceChildren();
  showSourceTabs({});
  setSearchLabel(url ? "读取链接" : "搜索中");
  $("search-spinner").toggleAttribute("hidden", false);
  $("search-results").setAttribute("aria-busy", "true");
  $("search-message").textContent = "";
  try {
    if (url) {
      const item = await enqueueUrl(url);
      $("added-title").textContent = item.title || t("歌曲");
      $("search-added").hidden = false;
      // A cleared box keeps a second press from adding the same song again.
      if ($("query").value.trim() === query) $("query").value = "";
    } else {
      // The host may first wait up to 45 s for other phones' searches, then search for up to 65 s and rank.
      const result = await api("/api/search", { query }, { timeout: 130000 });
      if (!queuedSearch) {
        renderResults(result);
        $("search-message").textContent = "";
      }
    }
  } catch (error) {
    if (!queuedSearch) $("search-message").textContent = !url && error.status === 429 ? t("主机正在为其他手机搜索，请稍候再试。") : error.message;
  } finally {
    searching = false;
    readingUrl = null;
    $("search-button").disabled = false;
    $("search-spinner").toggleAttribute("hidden", true);
    renderSearchButton();
    $("search-results").removeAttribute("aria-busy");
    if (queuedSearch) {
      $("query").value = queuedSearch;
      queuedSearch = null;
      $("search-form").requestSubmit();
    }
  }
});

function queueStatus(item) {
  if (item.status === "playing") return t("正在唱");
  if (item.ready || item.prepare_state === "ready") return t("可以唱");
  if (item.prepare_state === "failed") return t("暂不可用");
  if (item.prepare_state === "partial") return t("准备完成");
  if (stageLabels.has(item.stage)) return t(item.stage);
  return item.prepare_state === "preparing" ? t("准备中") : t("等待准备");
}

function updateQueueStatus(badge, item) {
  const ready = !!item.ready;
  badge.hidden = item.prepare_state === "preparing";
  const noLyrics = ready && !item.lyrics_ready && item.lyric_has_text === false;
  const label = noLyrics ? t("可以唱 · 无歌词") : queueStatus(item);
  if (ready) {
    if (!badge.querySelector(".local-check")) badge.replaceChildren(uiIcon("check", "local-check"));
    const missing = badge.querySelector(".no-lyrics");
    if (noLyrics && !missing) badge.append(uiIcon("captions-off", "no-lyrics"));
    else if (!noLyrics && missing) missing.remove();
    badge.setAttribute("role", "img");
  } else {
    setText(badge, label);
    badge.removeAttribute("role");
  }
  badge.title = label;
  badge.setAttribute("aria-label", label);
  badge.classList.toggle("ready", ready);
  badge.classList.toggle("failed", item.prepare_state === "failed");
}

function preparationProgress(item, strip = element("div", "preparation-progress")) {
  strip.hidden = item.prepare_state !== "preparing";
  if (strip.hidden) return strip;

  const percent = Number.isInteger(item.prepare_percent) ? item.prepare_percent : null;
  const label = stageLabels.has(item.stage) ? t(item.stage) : t("准备中");
  if (!strip.firstChild) strip.append(element("span"), element("span"));
  setText(strip.firstChild, label);
  setText(strip.lastChild, percent === null ? "" : `${percent}%`);
  strip.style.setProperty("--completion", `${percent ?? 0}%`);
  strip.classList.toggle("indeterminate", percent === null);
  strip.setAttribute("role", "progressbar");
  strip.setAttribute("aria-label", label);
  if (percent === null) strip.removeAttribute("aria-valuenow");
  else strip.setAttribute("aria-valuenow", String(percent));
  return strip;
}

function queueCard(item, index) {
  const card = element("article", "queue-card");
  card.dataset.itemId = item.id;
  const song = { ...item };
  queueSongs.set(card, song);
  const rank = element("span", "queue-rank");
  const info = element("div", "song-info");
  const heading = element("div", "song-heading");
  heading.append(element("h3", "song-title"), element("span", "queue-status"));
  info.append(heading, element("p", "song-detail muted"), element("p", "queue-reason muted"));
  const actions = element("div", "queue-actions");
  const prioritize = songAction("up", "");
  prioritize.dataset.action = "prioritize";
  prioritize.addEventListener("click", () => queueAction(prioritize, item.id, "prioritize", t("已顶歌")));
  const playlist = playlistButton(song, { queue_item_id: item.id });
  playlist.dataset.action = "playlist";
  playlist.dataset.songTitle = item.title || "";
  const cancel = songAction("trash", "");
  cancel.dataset.action = "cancel";
  cancel.addEventListener("click", () => queueAction(cancel, item.id, "cancel", t("已取消候场。")));
  actions.append(prioritize, playlist, cancel);
  const footer = element("div", "queue-footer");
  footer.append(preparationProgress(item), actions);
  info.append(footer);
  card.append(rank, info);
  updateQueueCard(card, item, index);
  return card;
}

function updateQueueCard(card, item, index) {
  Object.assign(queueSongs.get(card), item);
  setText(card.querySelector(".queue-rank"), index + 1);
  setText(card.querySelector(".song-title"), item.title || t("未命名歌曲"));
  const metadata = songMetadata(item);
  const detail = card.querySelector(".song-detail");
  setText(detail, metadata.text);
  detail.hidden = !metadata.text;
  detail.setAttribute("aria-label", metadata.label);
  updateQueueStatus(card.querySelector(".queue-status"), item);
  const reason = card.querySelector(".queue-reason");
  const hint = item.ready ? "" : item.error_hint;
  setText(reason, t(hint || ""));
  reason.hidden = !hint;
  const actions = card.querySelector(".queue-actions");
  const cancel = actions.querySelector('[data-action="cancel"]');
  const showRetry = item.prepare_state === "failed" || (!item.ready && !!item.last_error);
  let retry = actions.querySelector('[data-action="retry"]');
  if (showRetry && !retry) {
    retry = songAction("retry", "", "small-action queue-retry");
    retry.dataset.action = "retry";
    retry.addEventListener("click", () => queueAction(retry, item.id, "retry", t("已重新排队准备。")));
    actions.insertBefore(retry, cancel);
  } else if (!showRetry && retry) retry.remove();
  if (showRetry) {
    retry.setAttribute("aria-label", t("重试准备：{0}", [item.title || t("歌曲")]));
    retry.title = retry.getAttribute("aria-label");
  }
  const playlist = actions.querySelector('[data-action="playlist"]');
  if (playlist.dataset.songTitle !== (item.title || "")) {
    playlist.dataset.songTitle = item.title || "";
    bindButtonFeedback(playlist, playlistFeedbackKey({ queue_item_id: item.id }),
      () => setSongIcon(playlist, "playlist", t("加入歌单：{0}", [item.title || t("歌曲")])), t("已加入歌单：{0}", [item.title || t("歌曲")]));
  }
  for (const [action, label] of [["prioritize", t("顶歌")], ["cancel", t("取消候场")]]) {
    const button = actions.querySelector(`[data-action="${action}"]`);
    button.setAttribute("aria-label", t("{0}：{1}", [label, item.title || t("歌曲")]));
    button.title = button.getAttribute("aria-label");
  }
  for (const button of actions.querySelectorAll("button")) button.disabled = button.dataset.pending === "true";
  const prioritize = actions.querySelector('[data-action="prioritize"]');
  prioritize.disabled ||= index === 0;
  preparationProgress(item, card.querySelector(".preparation-progress"));
}

function waitingQueueItems() {
  const current = state.current || state.idle_preview;
  return (Array.isArray(state.items) ? state.items : [])
    .filter((item) => !completed.has(item.status) && item.id !== current?.id);
}

function queueConfirmationTarget(waiting) {
  return JSON.stringify(waiting.map(item => item.id).sort());
}

function renderConfirmation(button, target, label, confirmation, accessibleLabel = label) {
  if (button.dataset.armed && button.dataset.armed !== target) delete button.dataset.armed;
  const armed = button.dataset.armed === target;
  button.dataset.i18n = armed ? confirmation : label;
  button.dataset.i18nAriaLabel = armed ? confirmation : accessibleLabel;
  setText(button, t(button.dataset.i18n));
  button.setAttribute("aria-label", t(button.dataset.i18nAriaLabel));
}

function confirmSecondClick(button, target, render) {
  if (button.dataset.armed === target) {
    delete button.dataset.armed;
    return true;
  }
  button.dataset.armed = target;
  clearTimeout(button.confirmationTimer);
  button.confirmationTimer = setTimeout(() => {
    if (button.dataset.armed === target) delete button.dataset.armed;
    render();
  }, 8000);
  render();
  return false;
}

function renderQueue() {
  if (window.karahimeWalkthrough?.isActive()) return;
  const waiting = waitingQueueItems();
  setText($("queue-count"), t("{0} 首候场", [waiting.length]));
  setText($("nav-queue-count"), waiting.length);
  $("nav-queue-count").hidden = waiting.length === 0;
  const clear = $("queue-clear");
  clear.disabled = waiting.length === 0 || clear.dataset.pending === "true";
  renderConfirmation(clear, queueConfirmationTarget(waiting), "清空", "确认清空候场", "清空候场歌曲");
  if (reorderDragging) return;
  const container = $("queue-items");
  const focused = container.contains(document.activeElement) ? document.activeElement : null;
  if (!waiting.length) {
    if (!container.querySelector(".empty")) container.replaceChildren(element("p", "empty", t("还没有已点歌曲")));
    return;
  }
  container.querySelector(".empty")?.remove();
  const cards = new Map([...container.children].map((card) => [card.dataset.itemId, card]));
  const holding = Date.now() < queueHoldUntil;
  waiting.forEach((item, index) => {
    let card = cards.get(String(item.id));
    if (card) updateQueueCard(card, item, index);
    else card = queueCard(item, index);
    cards.delete(String(item.id));
    if (holding) {
      if (!card.isConnected) container.append(card);
      return;
    }
    const next = container.children[index] || null;
    if (card !== next) container.insertBefore(card, next);
  });
  if (holding) {
    clearTimeout(queueHoldTimer);
    queueHoldTimer = setTimeout(() => { if (state) renderQueue(); }, queueHoldUntil - Date.now());
  } else {
    for (const card of cards.values()) card.remove();
  }
  if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
}

// Another phone's edit must not move a card while this guest is touching the queue.
let queueHoldUntil = 0;
let queueHoldTimer = null;
$("queue-items").addEventListener("pointerdown", () => { queueHoldUntil = Date.now() + 1500; });

dragToReorder($("queue-items"), ".queue-card", async (moved) => {
  try {
    if (moved) {
      const itemIds = [...$("queue-items").querySelectorAll(".queue-card")].map((card) => Number(card.dataset.itemId));
      await api("/api/queue/reorder", { item_ids: itemIds });
      await refreshState();
    }
  } catch (error) { notice(error.message); }
  finally { if (state) renderQueue(); }
});

function renderPreparation() {
  const current = $("current-preparation");
  current.hidden = !state.current;
  if (state.current) {
    const strip = current.querySelector(".preparation-progress");
    if (strip) preparationProgress(state.current, strip);
    else current.append(preparationProgress(state.current));
  } else if (current.firstChild) current.replaceChildren();
  const items = new Map((state.items || []).map((item) => [String(item.id), item]));
  for (const card of $("queue-items").querySelectorAll(".queue-card")) {
    const item = items.get(card.dataset.itemId);
    if (item) {
      preparationProgress(item, card.querySelector(".preparation-progress"));
      updateQueueStatus(card.querySelector(".queue-status"), item);
    }
  }
}

async function queueAction(button, id, action, message) {
  if (button.disabled || !Number.isInteger(id)) return;
  button.disabled = true;
  button.dataset.pending = "true";
  try {
    const hold = queueHoldUntil;
    await api(`/api/queue/${id}/${action}`, {});
    // The hold guards against other phones' edits; this guest's own change shows at once unless another press began.
    if (queueHoldUntil === hold) queueHoldUntil = 0;
    if (!["prioritize", "cancel"].includes(action)) notice(message);
    await refreshState();
  } catch (error) {
    notice(error.message);
  } finally {
    delete button.dataset.pending;
    button.disabled = false;
    if (state) renderQueue();
  }
}

async function clearQueue() {
  const button = $("queue-clear");
  if (button.disabled || !confirmSecondClick(button, queueConfirmationTarget(waitingQueueItems()), renderQueue)) return;
  button.disabled = true;
  button.dataset.pending = "true";
  renderQueue();
  try {
    await api("/api/queue/clear", {});
    notice(t("已清空候场歌曲。"));
    await refreshState();
  } catch (error) {
    notice(error.message);
  } finally {
    delete button.dataset.pending;
    button.disabled = false;
    if (state) renderQueue();
  }
}

$("queue-clear").addEventListener("click", clearQueue);

function availableVocalModes(player = {}) {
  if (!Array.isArray(player?.available_vocal_modes)) return ["original", "instrumental"];
  const supported = new Set(["original", "pure_instrumental", "instrumental"]);
  return [...new Set(player.available_vocal_modes.filter(mode => supported.has(mode)))];
}

function nextVocalMode(player = {}) {
  const modes = availableVocalModes(player);
  if (player.vocal_mode !== "original") return modes.includes("original") ? "original" : undefined;
  return modes.includes("instrumental") ? "instrumental" : modes.find(mode => mode !== "original");
}

function vocalModeIcon(mode) {
  return mode === "original" ? "user-round" : "music";
}

// The transport button is narrow; English gets short words there and the full ones in its tooltip.
function vocalButtonLabel(mode) {
  if (globalThis.window?.karahimeI18n?.language() !== "en") return vocalModeLabel(mode);
  return mode === "original" ? "Vocals" : "Backing";
}

function vocalModeLabel(mode) {
  return mode === "original" ? t("原唱") : t("伴奏");
}

function renderState(forceVolume = false) {
  if (window.karahimeWalkthrough?.isActive()) return;
  const karaoke = state.current;
  const current = karaoke || state.idle_preview;
  const player = state.player || {};
  const playedRecording = !karaoke && state.idle_preview?.media_kind === "recording";
  setText($("current-heading"), playedRecording ? t("录音回放") : !karaoke && state.idle_preview ? t("空闲 MV") : t("当前歌曲"));
  setText($("current-title"), current?.title || t("当前没有播放歌曲"));
  $("current-title").title = current?.title || "";
  const currentMetadata = playedRecording ? { text: t("我的录音"), label: t("我的录音") } : current ? songMetadata(current) : null;
  setText($("current-description"), current ? currentMetadata.text : t("点歌后在这里控制播放"));
  if (current) $("current-description").setAttribute("aria-label", currentMetadata.label);
  else $("current-description").removeAttribute("aria-label");
  $("current-description").hidden = player.status === "failed";
  const playbackError = $("current-error");
  playbackError.hidden = player.status !== "failed";
  setText(playbackError, playbackError.hidden ? "" : t(player.error || "播放中断，请切歌"));
  const songActions = $("current-song-actions");
  songActions.hidden = !Number.isInteger(karaoke?.id);
  const actionSignature = JSON.stringify([karaoke?.id, karaoke?.title]);
  if (songActions.dataset.song !== actionSignature) {
    songActions.dataset.song = actionSignature;
    songActions.replaceChildren(...(songActions.hidden ? [] : [playlistButton(karaoke, { queue_item_id: karaoke.id })]));
  }
  const learnPaused = karaoke && state.learning?.item_id === karaoke.id ? !state.learning.running : null;
  const shownPaused = learnPaused ?? player.status === "paused";
  setText($("pause").querySelector(".control-label"), shownPaused ? t("继续") : t("暂停"));
  setControlIcon($("pause"), shownPaused ? "play" : "pause");
  const sourceAccompaniment = karaoke?.source_accompaniment === true;
  const vocalModes = availableVocalModes(player);
  setText($("vocal").querySelector(".control-label"), vocalButtonLabel(sourceAccompaniment ? "instrumental" : player.vocal_mode));
  setControlIcon($("vocal"), sourceAccompaniment ? "music" : vocalModeIcon(player.vocal_mode));
  const vocalLabel = sourceAccompaniment ? t("使用此版本的音轨作为伴奏")
    : t("当前{0}，切换{1}", [vocalModeLabel(player.vocal_mode), vocalModeLabel(nextVocalMode(player))]);
  $("vocal").title = vocalLabel;
  $("vocal").setAttribute("aria-label", vocalLabel);
  const lyricsVisible = player.lyrics_visible !== false;
  const lyricsAvailable = typeof player.lyrics_visible === "boolean";
  const lyricsLabel = lyricsAvailable ? lyricsVisible ? t("隐藏歌词") : t("显示歌词") : t("歌词开关不可用");
  $("lyrics-toggle").setAttribute("aria-pressed", String(lyricsVisible));
  $("lyrics-toggle").setAttribute("aria-label", lyricsLabel);
  $("lyrics-toggle").title = lyricsLabel;
  $("lyrics-toggle").disabled = !current || !lyricsAvailable || playerBusy
    || Boolean(karaoke && state.learning?.item_id === karaoke.id);  // the learn page covers the lyrics
  // Only a chosen song on the player is scored or learned; demo playback and a loading song are not.
  const songPlaying = Boolean(karaoke) && ["playing", "paused"].includes(player.status);
  const learning = Boolean(karaoke && state.learning && state.learning.item_id === karaoke.id);
  // Both need timed lyrics and the vocal pitch to write the song's notes.
  const notesMissing = songPlaying && (state.notes_available === false || state.scoring?.status === "unavailable");
  const learnLabel = learning ? t("退出学唱") : notesMissing ? t("没有带时间的歌词或人声音高，无法学唱") : t("学唱这首歌");
  $("learn-control").setAttribute("aria-pressed", String(learning));
  $("learn-control").setAttribute("aria-label", learnLabel);
  $("learn-control").title = learnLabel;
  $("learn-control").disabled = !learning && (!songPlaying || notesMissing);  // exit stays available
  const scoringOn = state.scoring?.enabled === true;
  const scoringLabel = scoringOn ? t("关闭评分") : notesMissing ? t("没有带时间的歌词或人声音高，无法评分") : t("打开评分");
  $("scoring-toggle").setAttribute("aria-pressed", String(scoringOn));
  $("scoring-toggle").setAttribute("aria-label", scoringLabel);
  $("scoring-toggle").title = scoringLabel;
  // Learn mode plays each line itself, with its own vocal and scoring; scoring that is on can still be turned off.
  $("scoring-toggle").disabled = !songPlaying || learning || (!scoringOn && notesMissing);
  for (const id of ["pause", "skip"]) $(id).disabled = !current || playerBusy;
  $("vocal").disabled = !karaoke || playerBusy || sourceAccompaniment || vocalModes.length < 2
    || Boolean(karaoke && state.learning?.item_id === karaoke.id);
  $("vocal").hidden = !karaoke && !!state.idle_preview;
  const idleSing = $("idle-sing");
  idleSing.hidden = !!karaoke || !state.idle_preview || playedRecording;
  setText($("skip").querySelector(".control-label"), playedRecording ? t("结束回放") : t("切歌"));
  idleSing.disabled = idleSingBusy;
  const idleSignature = JSON.stringify([state.idle_preview?.asset_key, state.idle_preview?.title]);
  if (!idleSing.hidden && idleSing.dataset.song !== idleSignature) {
    idleSing.dataset.song = idleSignature;
    const title = state.idle_preview.title || t("歌曲");
    bindButtonFeedback(idleSing, `idle:${state.idle_preview.asset_key}`, () => {
      const icon = uiIcon("mic-vocal", "control-icon");
      idleSing.replaceChildren(icon, element("span", "control-label", t("点唱")));
      idleSing.setAttribute("aria-label", t("点唱这首歌：{0}", [title]));
      idleSing.title = t("点唱这首歌：{0}", [title]);
    }, t("已点：{0}", [title]));
  }
  if (!["playing", "paused"].includes(player.status)) {
    $("pause").disabled = !state.idle_preview || !!karaoke || playerBusy;
    $("vocal").disabled = true;
  }
  if (!karaoke && state.idle_preview?.paused) {
    setText($("pause").querySelector(".control-label"), t("继续"));
    setControlIcon($("pause"), "play");
  }
  renderQueue();
  renderCurrentCover(current);
  setText($("mv-current-title"), current?.title || t("歌曲画面与声音在主机播放"));
  renderPreparation();
  $("mv-current-title").title = current?.title || "";
  renderPlaybackSettings(forceVolume);
    renderEnqueueButtons();
}

function renderCurrentCover(current) {
  const url = imageUrl(current?.thumbnail_url);
  for (const id of ["current-cover", "dock-cover"]) {
    const image = $(id);
    if (url && image.dataset.failedSource !== url) {
      if (image.getAttribute("src") !== url) image.src = url;
      image.hidden = false;
    } else {
      image.hidden = true;
      if (!url) image.removeAttribute("src");
    }
  }
  $("mv-empty").hidden = !$("current-cover").hidden;
  $("mv-cover-label").hidden = $("current-cover").hidden;
  setText($("mv-empty").querySelector("p"), current ? t("暂无封面") : t("当前没有播放歌曲"));
}

for (const id of ["current-cover", "dock-cover"]) {
  $(id).addEventListener("error", () => {
    $(id).dataset.failedSource = $(id).getAttribute("src") || "";
    $(id).hidden = true;
    if (id === "current-cover") {
      $("mv-empty").hidden = false;
      $("mv-cover-label").hidden = true;
      $("mv-empty").querySelector("p").textContent = t("封面加载失败");
    }
  });
}

async function refreshState(forPlayer = false) {
  if (!resourcesReady || playerBusy || (document.hidden && !forPlayer)) return;
  // A read already in flight can predate the caller's change, so the caller waits for the next one.
  if (stateBusy) return new Promise((resolve) => stateWaiters.push({resolve, forPlayer}));
  stateBusy = true;
  const revision = playerControlRevision;
  const connectionWasDown = !$("connection").classList.contains("connected");
  try {
    const fresh = await api("/api/state");
    if (revision !== playerControlRevision) return;
    if (state && fresh.generation < state.generation) return;
    state = fresh;
    updateDiscoveryContext();
    // Progress changes update existing nodes without remounting controls or restarting animations.
    const signature = JSON.stringify({ generation: fresh.generation, current: fresh.current, idlePreview: fresh.idle_preview, items: fresh.items,
      playerStatus: fresh.player?.status, vocalMode: fresh.player?.vocal_mode,
      playerError: fresh.player?.error,
      availableVocalModes: fresh.player?.available_vocal_modes,
      lyricsVisible: fresh.player?.lyrics_visible, scoring: fresh.scoring, learning: fresh.learning,
      notesAvailable: fresh.notes_available },
    (key, value) => key === "prepare_percent" ? undefined : value);
    if (signature !== stateSignature || connectionWasDown) { stateSignature = signature; renderState(); }
    else renderPreparation();
    renderPlaybackSettings();
    $("connection").hidden = true;
    $("connection").classList.add("connected");
        renderSongBadges();
    queueSharedUrl();
    return true;
  } catch (error) {
    $("connection").hidden = false;
    $("connection").classList.remove("connected");
    setText($("current-description"), error.message);
  } finally {
    stateBusy = false;
    if (stateWaiters.length) {
      const waiting = stateWaiters.splice(0);
      refreshState(waiting.some(w => w.forPlayer)).then(ok => { for (const w of waiting) w.resolve(ok); });
    }
  }
}

async function playerControl(action, options = {}) {
  const current = state?.current || state?.idle_preview;
  if (!current || playerBusy || (!state.current && !["pause", "resume", "skip", "volume", "lyrics_visibility"].includes(action))) return;
  const idlePlaybackControl = !state.current && ["pause", "resume", "skip", "lyrics_visibility"].includes(action);
  const idlePlaybackId = current.playback_id;
  if (idlePlaybackControl && (typeof idlePlaybackId !== "string" || !idlePlaybackId.trim())) {
    await refreshState();
    return;
  }
  if (typeof options === "string") options = { vocal_mode: options };
  const key = JSON.stringify([state.current ? current.id : `idle:${idlePlaybackControl ? idlePlaybackId : current.asset_key}`, action, options]);
  // A failed control may still have reached the host. As on the native toolbar, a retry within 10 s of the failure
  // keeps its request ID; a later press is a new action, which the host would otherwise drop as a repeat.
  if (!(pendingPlayerRequests.get(key)?.retryUntil > Date.now())) pendingPlayerRequests.set(key, {
    request_id: requestId(), generation: state.generation,
    ...(idlePlaybackControl ? { idle_playback_id: idlePlaybackId } : {}),
  });
  const kept = pendingPlayerRequests.get(key);
  const { retryUntil, ...pending } = kept;
  const previousVolume = state.player?.volume;
  if (action === "volume" && state.player) state.player.volume = options.volume;
  playerBusy = true;
  playerControlRevision += 1;
  renderState();
  let responseApplied = false;
  try {
    const fresh = await api("/api/player/control", { action, ...options, ...pending });
    // Only an unanswered action is retried with its request ID; once another is answered, a repeat is new.
    pendingPlayerRequests.clear();
    if (fresh && Array.isArray(fresh.items) && Number.isInteger(fresh.generation) && fresh.generation >= state.generation) {
      state = withLibraryFields(fresh);
      responseApplied = true;
    }
  } catch (error) {
    if (action === "volume" && state.player) state.player.volume = previousVolume;
    if (error.status === 409) pendingPlayerRequests.delete(key);
    else kept.retryUntil = Date.now() + 10000;
    notice(error.message);
  } finally {
    playerBusy = false;
    if (state) renderState(true);
    if (!responseApplied) await refreshState();
  }
}

// Control responses omit the library fields /api/state adds; keep them so queued songs keep their checks.
function withLibraryFields(fresh) {
  const keys = new Map((state?.items || []).map((item) => [item.id, item.asset_key]));
  for (const item of fresh.items) item.asset_key ??= keys.get(item.id);
  fresh.song_availability = { ...state?.song_availability, ...fresh.song_availability };
  return fresh;
}
$("pause").addEventListener("click", () => {
  // In learn mode the button starts and pauses the learn run, whose steps pause the player between lines.
  const learn = state?.current && state.learning?.item_id === state.current.id ? state.learning : null;
  const paused = learn ? !learn.running : state?.player?.status === "paused" || (!state?.current && state?.idle_preview?.paused);
  playerControl(paused ? "resume" : "pause");
});
$("vocal").addEventListener("click", () => {
  const mode = nextVocalMode(state?.player);
  if (mode && availableVocalModes(state?.player).length > 1) playerControl("vocal_mode", mode);
});
$("lyrics-toggle").addEventListener("click", () => playerControl("lyrics_visibility", { lyrics_visible: state?.player?.lyrics_visible === false }));
$("learn-control").addEventListener("click", async () => {
  if (!state?.current || learnBusy) return;
  learnBusy = true;
  const learning = state.learning && state.learning.item_id === state.current.id;
  try {
    await api("/api/learn", { action: learning ? "exit" : "enter" });
  } catch (error) {
    if (error.message !== t("已取消点歌。")) notice(error.message);
  } finally {
    learnBusy = false;
    await refreshState();
  }
});
$("scoring-toggle").addEventListener("click", async () => {
  if (scoringBusy) return;
  scoringBusy = true;
  try {
    state.scoring = await api("/api/scoring", { enabled: !state.scoring?.enabled });
    renderState();
  } catch (error) {
    if (error.message !== t("已取消点歌。")) notice(error.message);
  } finally {
    scoringBusy = false;
    await refreshState();
  }
});
$("skip").addEventListener("click", () => playerControl("skip"));
$("idle-sing").addEventListener("click", async () => {
  if (idleSingBusy || state?.current || !state?.idle_preview) return;
  const key = state.idle_preview.asset_key;
  // A retry on the same playback reuses its request; the same MV shown again later is a new request.
  const pendingKey = JSON.stringify([key, state.idle_preview.playback_id ?? null]);
  if (!pendingIdleRequests.has(pendingKey)) pendingIdleRequests.set(pendingKey, requestId());
  idleSingBusy = true;
  renderState();
  try {
    await api("/api/idle/enqueue", { asset_key: key, request_id: pendingIdleRequests.get(pendingKey) }, { serverErrors: true });
    pendingIdleRequests.delete(pendingKey);
    acknowledgeButton(`idle:${key}`);
  } catch (error) {
    if (error.status && error.status < 500) pendingIdleRequests.delete(pendingKey);
    notice(error.message);
  } finally {
    idleSingBusy = false;
    await refreshState();
    if (state) renderState();
  }
});
$("next-lyric").addEventListener("click", () => playerControl("next_lyric"));
function stepPitch(direction) {
  const pitch = state?.player?.pitch_semitones;
  const next = pitch + direction * 2;
  if (Number.isInteger(pitch) && next >= -6 && next <= 6) playerControl("pitch", { pitch_semitones: next });
}
$("pitch-down").addEventListener("click", () => stepPitch(-1));
$("pitch-up").addEventListener("click", () => stepPitch(1));
$("pitch-reset").addEventListener("click", () => playerControl("pitch", { pitch_semitones: 0 }));
$("join-close").addEventListener("click", () => { $("join").open = false; });
document.addEventListener("keydown", (event) => { if (event.key === "Escape") $("join").open = false; });

// A touch drag never focuses a range input, so a held slider counts as being edited too.
let pressedRange = null;
document.addEventListener("pointerdown", (event) => {
  pressedRange = event.target instanceof HTMLInputElement && event.target.type === "range" ? event.target : null;
}, true);
// The release ends the hold; a browser that cancels the pointer for its own slider still sends change or touchend.
for (const type of ["pointerup", "change", "touchend", "touchcancel"]) {
  document.addEventListener(type, () => { pressedRange = null; }, true);
}
function editing(element) { return document.activeElement === element || pressedRange === element; }

function renderPlaybackSettings(forceVolume = false) {
  if (!state) return;
  const player = state.player || {};
  for (const id of ["quick-volume"]) {
    $(id).disabled = !(state.current || state.idle_preview) || !Number.isFinite(player.volume) || playerBusy;
    if ((forceVolume || !editing($(id))) && Number.isFinite(player.volume)) $(id).value = player.volume;
    setText($(`${id}-label`), Number.isFinite(player.volume) ? `${Math.round(player.volume)}%` : "—");
  }
  const pitch = player.pitch_semitones;
  const pitchAvailable = !!state.current && Number.isInteger(pitch) && !playerBusy;
  setText($("pitch-value"), Number.isInteger(pitch) ? pitch === 0 ? t("原调") : `${pitch > 0 ? "+" : ""}${pitch / 2}` : "—");
  $("pitch-down").disabled = !pitchAvailable || pitch - 2 < -6;
  $("pitch-up").disabled = !pitchAvailable || pitch + 2 > 6;
  $("pitch-reset").disabled = !pitchAvailable || pitch === 0;
  const sync = player.sync_offset_ms;
  $("audio-sync").disabled = !state.current || !Number.isInteger(sync) || playerBusy;
  $("audio-sync-reset").disabled = $("audio-sync").disabled || sync === 0;
  if (!editing($("audio-sync")) && Number.isInteger(sync)) $("audio-sync").value = sync;
  setText($("audio-sync-label"), Number.isInteger(sync) ? `${sync > 0 ? "+" : ""}${sync} ms` : "—");
  renderNextLyricControl();
  renderRecording();
}

for (const id of ["quick-volume"]) {
  $(id).addEventListener("input", () => { $(`${id}-label`).textContent = `${$(id).value}%`; });
  $(id).addEventListener("change", () => playerControl("volume", { volume: Number($(id).value) }));
}
$("audio-sync").addEventListener("input", () => { const value = Number($("audio-sync").value); $("audio-sync-label").textContent = `${value > 0 ? "+" : ""}${value} ms`; });
$("audio-sync").addEventListener("change", () => playerControl("audio_sync", { sync_offset_ms: Number($("audio-sync").value) }));
$("audio-sync-reset").addEventListener("click", () => playerControl("audio_sync", { sync_offset_ms: 0 }));

function renderPresentation() {
  const button = $("presentation-toggle");
  const available = presentationState?.available === true && ["separate", "split"].includes(presentationState.mode);
  const combined = presentationState?.mode === "split";
  if (available && window.karahimeWindows && !presentationBusy)
    window.chrome.webview.postMessage(presentationState.mode);
  const icon = presentationBusy ? "loader-circle" : combined ? "copy" : "columns-2";
  if (button.firstElementChild?.dataset.icon !== icon)
    button.replaceChildren(uiIcon(icon, `button-icon action-icon${presentationBusy ? " is-loading" : ""}`));
  button.setAttribute("aria-label", presentationBusy ? t("正在切换窗口模式") : combined ? t("分离窗口") : t("合并窗口"));
  button.disabled = presentationBusy || !available;
  button.setAttribute("aria-busy", String(presentationBusy));
  button.title = presentationBusy ? t("正在切换窗口模式") : !presentationState ? t("正在读取窗口模式")
    : !available ? t("窗口模式不可用") : combined ? t("将播放与控制分成两个窗口") : t("将播放与控制合并到同一窗口");
}

async function refreshPresentation() {
  if (!nativeWindow || presentationBusy || presentationStateBusy || document.hidden) return;
  presentationStateBusy = true;
  const revision = presentationRevision;
  try {
    const fresh = await api("/api/player/presentation");
    if (revision !== presentationRevision) return;
    presentationState = fresh;
    renderPresentation();
  } catch (error) { $("presentation-toggle").title = error.message; }
  finally { presentationStateBusy = false; }
}

$("presentation-toggle").addEventListener("click", async () => {
  if (!nativeWindow || presentationBusy || presentationState?.available !== true || !["separate", "split"].includes(presentationState.mode)) return;
  const mode = presentationState.mode === "split" ? "separate" : "split";
  presentationBusy = true;
  ++presentationRevision;
  renderPresentation();
  try {
    presentationState = await api("/api/player/presentation", { mode });
  } catch (error) { notice(error.message); }
  finally { presentationBusy = false; renderPresentation(); }
});
scheduleRefresh(refreshPresentation, 2000);

function selectedSearchSources() {
  return [...document.querySelectorAll('[name="search-provider"]:checked')].map((input) => input.value);
}

function searchSourcesChanged() {
  const selected = selectedSearchSources();
  const saved = searchSourcesState?.providers || [];
  return selected.length !== saved.length || selected.some((provider) => !saved.includes(provider));
}

function renderSearchSources() {
  for (const input of document.querySelectorAll('[name="search-provider"]')) {
    if (!searchSourcesDirty && searchSourcesState) input.checked = searchSourcesState.providers.includes(input.value);
    input.disabled = searchSourcesBusy || !searchSourcesState;
  }
  if (searchSourcesState) searchSourcesDirty = searchSourcesChanged();
  const empty = searchSourcesState && !selectedSearchSources().length;
  const retry = !searchSourcesState && searchSourcesError;
  setText($("search-sources-save"), retry ? t("重新读取") : t("保存"));
  $("search-sources-save").disabled = searchSourcesBusy || (retry ? searchSourcesStateBusy : !searchSourcesDirty || empty);
  setText($("search-sources-status"), searchSourcesError || (searchSourcesBusy ? t("保存中") : empty
    ? t("至少选择一个搜索源") : searchSourcesDirty ? t("未保存") : searchSourcesState ? t("已保存") : t("读取中")));
}

async function refreshSearchSources() {
  if (searchSourcesBusy || searchSourcesStateBusy || !$("settings").open || $("settings-search").hidden || document.hidden) return;
  searchSourcesStateBusy = true;
  const revision = searchSourcesRevision;
  renderSearchSources();
  try {
    const fresh = await api("/api/search-settings");
    if (revision !== searchSourcesRevision) return;
    searchSourcesState = fresh;
    if (!searchSourcesDirty) searchSourcesError = null;
  } catch (error) {
    if (revision !== searchSourcesRevision) return;
    searchSourcesError = error.message;
  } finally {
    searchSourcesStateBusy = false;
    renderSearchSources();
  }
}

for (const input of document.querySelectorAll('[name="search-provider"]')) {
  input.addEventListener("change", () => {
    searchSourcesDirty = searchSourcesChanged();
    searchSourcesError = null;
    renderSearchSources();
  });
}
$("search-sources-save").addEventListener("click", async () => {
  if (!searchSourcesState) { refreshSearchSources(); return; }
  const providers = selectedSearchSources();
  if (searchSourcesBusy || !searchSourcesDirty || !providers.length) return;
  searchSourcesBusy = true;
  searchSourcesRevision += 1;
  searchSourcesError = null;
  renderSearchSources();
  try {
    searchSourcesState = await api("/api/search-settings", { providers });
    searchSourcesDirty = false;
  } catch (error) {
    searchSourcesError = error.message;
  } finally {
    searchSourcesBusy = false;
    renderSearchSources();
  }
});
scheduleRefresh(refreshSearchSources, 2000);

const downloadFields = { youtube: "download-youtube", youtube_music: "download-youtube-music", bilibili: "download-bilibili" };
const downloadQualities = ["360", "480", "720", "1080", "best"];

function downloadSelections() {
  return Object.fromEntries(Object.entries(downloadFields).map(([provider, id]) => [provider, $(id).value]));
}

function downloadSettingsChanged() {
  const selected = downloadSelections();
  return Object.keys(downloadFields).some((provider) => selected[provider] !== downloadState?.profiles?.[provider])
    || Number($("download-concurrency").value) !== downloadState?.concurrency;
}

function validDownloadSettings(document) {
  if (!Object.keys(downloadFields).every((provider) => downloadQualities.includes(document?.profiles?.[provider]))
    || !Number.isInteger(document?.concurrency) || document.concurrency < 1 || document.concurrency > 10
    || !Array.isArray(document?.choices)
    || !downloadQualities.every((id) => document.choices.some((choice) => choice.id === id && typeof choice.label === "string"))) {
    throw new Error(t("无法读取下载设置，请重试。"));
  }
  return document;
}

function renderDownloadSettings() {
  const choices = (downloadState?.choices || []).filter((choice) => downloadQualities.includes(choice.id));
  const signature = JSON.stringify(choices.map((choice) => [choice.id, choice.label]));
  for (const [provider, id] of Object.entries(downloadFields)) {
    const selector = $(id);
    if (choices.length && selector.dataset.choices !== signature) {
      const previous = selector.value;
      selector.replaceChildren(...choices.map((choice) => {
        const option = element("option", "", t(choice.label));
        option.value = choice.id;
        return option;
      }));
      selector.value = downloadDirty && choices.some((choice) => choice.id === previous) ? previous : downloadState.profiles[provider];
      selector.dataset.choices = signature;
    }
    if (!downloadDirty && downloadState) selector.value = downloadState.profiles[provider];
    selector.disabled = downloadBusy || !downloadState;
  }
  const concurrency = $("download-concurrency");
  if (!downloadDirty && downloadState && concurrency.value !== String(downloadState.concurrency)) concurrency.value = downloadState.concurrency;
  concurrency.disabled = downloadBusy || !downloadState;
  if (downloadState) downloadDirty = downloadSettingsChanged();
  const retry = !downloadState && downloadError;
  setText($("download-save"), retry ? t("重新读取") : t("保存"));
  $("download-save").disabled = downloadBusy || (retry ? downloadStateBusy : !downloadState || !downloadDirty || !concurrency.validity.valid);
  setText($("download-status"), downloadError || (downloadBusy ? t("保存中") : downloadDirty ? t("未保存") : downloadState ? t("已保存") : t("读取中")));
}

async function refreshDownloadSettings() {
  if (downloadBusy || downloadStateBusy || !$("settings").open || $("settings-search").hidden || document.hidden) return;
  downloadStateBusy = true;
  const revision = downloadRevision;
  renderDownloadSettings();
  try {
    const fresh = validDownloadSettings(await api("/api/download-settings"));
    if (revision !== downloadRevision) return;
    downloadState = fresh;
    if (!downloadDirty) downloadError = null;
  } catch (error) {
    if (revision !== downloadRevision) return;
    downloadError = error.message;
  } finally {
    downloadStateBusy = false;
    renderDownloadSettings();
  }
}

for (const id of [...Object.values(downloadFields), "download-concurrency"]) {
  $(id).addEventListener(id === "download-concurrency" ? "input" : "change", () => {
    ++downloadRevision;
    downloadDirty = downloadSettingsChanged();
    downloadError = null;
    renderDownloadSettings();
  });
}
$("download-save").addEventListener("click", async () => {
  if (!downloadState) { refreshDownloadSettings(); return; }
  const profiles = downloadSelections();
  const concurrency = Number($("download-concurrency").value);
  if (downloadBusy || !downloadDirty || !$("download-concurrency").validity.valid
    || !Number.isInteger(concurrency) || concurrency < 1 || concurrency > 10
    || !Object.values(profiles).every((value) => downloadQualities.includes(value))) return;
  downloadBusy = true;
  ++downloadRevision;
  downloadError = null;
  renderDownloadSettings();
  try {
    downloadState = validDownloadSettings(await api("/api/download-settings", { profiles, concurrency }));
    downloadDirty = false;
  } catch (error) {
    downloadError = error.message;
  } finally {
    downloadBusy = false;
    renderDownloadSettings();
  }
});
scheduleRefresh(refreshDownloadSettings, 2000);

function cacheBytes(value) {
  if (!Number.isFinite(value) || value < 0) return "—";
  for (const [unit, size] of [["GiB", 1024 ** 3], ["MiB", 1024 ** 2], ["KiB", 1024]]) {
    if (value >= size) return `${(value / size).toFixed(1)} ${unit}`;
  }
  return `${Math.floor(value)} B`;
}

function cacheLimit() {
  const raw = $("cache-max").value.trim();
  const value = Number(raw);
  return raw && Number.isInteger(value) && value >= 1 && value <= 500 ? value : null;
}

function renderCache() {
  const available = Number.isInteger(cacheState?.max_gb);
  const busy = cacheBusy;
  const input = $("cache-max");
  if (available && !cacheDirty && input.value !== String(cacheState.max_gb)) input.value = cacheState.max_gb;
  if (cacheDirty && cacheLimit() === cacheState?.max_gb) cacheDirty = false;
  input.disabled = busy || !available;
  $("cache-save").disabled = busy || !available || !cacheDirty || cacheLimit() === null;
  $("cache-clear").disabled = busy || cacheState?.busy === true || !cacheState || !(cacheState.reclaimable_bytes > 0);
  setText($("cache-usage"), cacheState
    ? `${cacheBytes(cacheState.used_bytes)} / ${available ? cacheState.max_gb : "—"} GiB${cacheState.over_limit ? t(" · 超上限") : ""}` : t("读取中"));
  $("cache-usage").classList.toggle("over-limit", cacheState?.over_limit === true);
  const status = [cacheError || (cacheBusy ? cacheAction : cacheResult)];
  if (cacheDirty && !cacheBusy && !cacheError) status.push(t("未保存"));
  if (cacheState) {
    if (cacheState.busy && !cacheBusy) status.push(t("处理中"));
    status.push(t("保留 {0}", [cacheBytes(cacheState.protected_bytes)]));
    if (!cacheResult) status.push(t("可清理 {0}", [cacheBytes(cacheState.reclaimable_bytes)]));
  }
  setText($("cache-status"), status.filter(Boolean).join(" · "));
  setText($("cache-other-size"), cacheState
    ? t("模型 {0} · 录音 {1}", [cacheBytes(cacheState.model_bytes), cacheBytes(cacheState.recording_bytes)]) : t("读取中"));
}

async function refreshCache() {
  if (cacheBusy || cacheStateBusy || !$("settings").open || $("settings-search").hidden || document.hidden) return;
  cacheStateBusy = true;
  const revision = cacheRevision;
  try {
    const fresh = await api("/api/cache");
    if (revision !== cacheRevision) return;
    cacheState = fresh;
    cacheError = null;
    renderCache();
  } catch (error) {
    if (revision !== cacheRevision) return;
    cacheError = error.message;
    renderCache();
  } finally { cacheStateBusy = false; }
}

$("cache-max").addEventListener("input", () => {
  cacheDirty = cacheLimit() !== cacheState?.max_gb;
  cacheError = null;
  cacheResult = "";
  renderCache();
});
$("cache-save").addEventListener("click", async () => {
  const limit = cacheLimit();
  if (cacheBusy || !cacheDirty || limit === null) return;
  cacheBusy = true;
  ++cacheRevision;
  cacheAction = t("保存中");
  cacheError = null;
  cacheResult = "";
  renderCache();
  try {
    cacheState = await api("/api/cache/settings", { max_gb: limit });
    cacheDirty = false;
    cacheResult = t("已保存");
  } catch (error) { cacheError = error.message; }
  finally { cacheBusy = false; renderCache(); }
});
$("cache-clear").addEventListener("click", async () => {
  if (cacheBusy || cacheState?.busy || !(cacheState?.reclaimable_bytes > 0)) return;
  cacheBusy = true;
  ++cacheRevision;
  cacheAction = t("清理中");
  cacheError = null;
  cacheResult = "";
  renderCache();
  try {
    cacheState = await api("/api/cache/clear", {}, { timeout: 120000 });
    cacheResult = t("已释放 {0}", [cacheBytes(cacheState.freed_bytes)]);
  } catch (error) { cacheError = error.message; }
  finally { cacheBusy = false; renderCache(); }
});
scheduleRefresh(refreshCache, 5000);

// The native app deletes and quits; only its managed installation offers this.
$("local-reset").hidden = window.karahimeLocalReset !== true;
function renderLocalReset() {
  const level = $("local-reset-level").value;
  $("local-reset-start").href = `karahime://reset-local-data?level=${level}`;
  for (const note of document.querySelectorAll("[data-local-reset]")) note.hidden = note.dataset.localReset !== level;
}
$("local-reset-level").addEventListener("change", renderLocalReset);
renderLocalReset();

const JAPANESE_DISPLAY_LABELS = { original: "原文", ruby: "原文＋平假名注音", hiragana: "全部平假名", romaji: "全部罗马音", romaji_original: "罗马音＋原文" };

function renderSubtitleStyle() {
  const style = subtitleState?.style;
  const fonts = Array.isArray(subtitleState?.fonts) ? subtitleState.fonts : [];
  const selector = $("subtitle-font");
  const signature = JSON.stringify(fonts);
  if (selector.dataset.fonts !== signature) {
    const previous = selector.value;
    selector.replaceChildren(...(fonts.length ? fonts.map((font) => {
      const option = element("option", "", t(font.label));
      option.value = font.id;
      return option;
    }) : [element("option", "", t("暂无可用字体"))]));
    if (subtitleDirty && fonts.some((font) => font.id === previous)) selector.value = previous;
    selector.dataset.fonts = signature;
  }
  const japanese = $("japanese-display");
  if (!japanese.dataset.choices) {
    const previous = japanese.value;
    japanese.replaceChildren(...Object.entries(JAPANESE_DISPLAY_LABELS).map(([id, label]) => {
      const option = element("option", "", t(label));
      option.value = id;
      return option;
    }));
    if (previous) japanese.value = previous;
    japanese.dataset.choices = "ready";
  }
  for (const id of ["subtitle-font", "subtitle-size", "subtitle-position", "subtitle-primary", "subtitle-highlight", "subtitle-ruby", "subtitle-background", "japanese-display"]) $(id).disabled = !style || !fonts.length || subtitleBusy;
  if (style && !subtitleDirty) {
    selector.value = style.font_family;
    if (Object.hasOwn(JAPANESE_DISPLAY_LABELS, subtitleState.japanese_display)) japanese.value = subtitleState.japanese_display;
    $("subtitle-size").value = style.font_size;
    $("subtitle-position").value = style.vertical_position;
    $("subtitle-ruby").value = Math.round(style.ruby_scale * 100);
    $("subtitle-background").value = style.background_opacity ?? 30;
    for (const [id, value] of [["subtitle-primary", style.primary_color], ["subtitle-highlight", style.highlight_color]]) {
      if (typeof value === "string" && /^[0-9a-f]{6}$/i.test(value)) $(id).value = `#${value}`;
    }
  }
  setText($("subtitle-size-label"), $("subtitle-size").value);
  setText($("subtitle-position-label"), t("距顶部 {0}%", [Math.round(Number($("subtitle-position").value) / 1080 * 100)]));
  setText($("subtitle-ruby-label"), `${$("subtitle-ruby").value}%`);
  setText($("subtitle-background-label"), `${$("subtitle-background").value}%`);
  $("subtitle-apply").disabled = subtitleBusy || !style || !state || selector.value === "";
  setText($("subtitle-status"), !style ? t("加载中…") : subtitleDirty ? t("未保存") : "");
}

async function refreshSubtitleStyle() {
  if (subtitleBusy || subtitleStateBusy || !$("settings").open || $("settings-subtitles").hidden || document.hidden) return;
  subtitleStateBusy = true;
  const revision = subtitleRevision;
  try {
    const fresh = await api("/api/subtitle-style");
    if (revision !== subtitleRevision) return;
    subtitleState = fresh;
    renderSubtitleStyle();
  } catch {
    $("subtitle-status").textContent = t("字幕设置加载失败，请重试。");
  } finally {
    subtitleStateBusy = false;
  }
}

for (const id of ["subtitle-font", "subtitle-size", "subtitle-position", "subtitle-primary", "subtitle-highlight", "subtitle-ruby", "subtitle-background", "japanese-display"]) {
  $(id).addEventListener("input", () => { subtitleDirty = true; renderSubtitleStyle(); });
}
$("subtitle-apply").addEventListener("click", async () => {
  if (subtitleBusy || !state || $("subtitle-font").value === "") return;
  const style = { font_family: $("subtitle-font").value, font_size: Number($("subtitle-size").value),
    vertical_position: Number($("subtitle-position").value), primary_color: $("subtitle-primary").value.slice(1).toUpperCase(),
    highlight_color: $("subtitle-highlight").value.slice(1).toUpperCase(), ruby_scale: Number($("subtitle-ruby").value) / 100,
    background_opacity: Number($("subtitle-background").value) };
  const japaneseDisplay = $("japanese-display").value;
  const key = JSON.stringify([state.generation, style, japaneseDisplay]);
  if (!pendingSubtitleRequests.has(key)) pendingSubtitleRequests.set(key, requestId());
  subtitleBusy = true;
  subtitleRevision += 1;
  renderSubtitleStyle();
  try {
    subtitleState = await api("/api/subtitle-style", { style, japanese_display: japaneseDisplay, generation: state.generation,
      request_id: pendingSubtitleRequests.get(key) });
    pendingSubtitleRequests.delete(key);
    // After a song change the host returns its unchanged style; the edits stay for another try.
    if (Object.entries(style).every(([name, value]) => subtitleState?.style?.[name] === value)
        && subtitleState?.japanese_display === japaneseDisplay) {
      subtitleDirty = false;
      notice(t("字幕样式已保存。"));
    } else notice(failureMessage(409));
  } catch (error) {
    if ([400, 409, 422].includes(error.status)) pendingSubtitleRequests.delete(key);
    notice(error.message);
  } finally {
    subtitleBusy = false;
    renderSubtitleStyle();
    refreshState();
  }
});
scheduleRefresh(() => { if ($("settings").open && !$("settings-subtitles").hidden) refreshSubtitleStyle(); }, 2000);

function renderNextLyricControl() {
  if (!state) return;
  const lines = (Array.isArray(state.lyric_lines) ? state.lyric_lines : []).filter((line) =>
    Number.isInteger(line.index) && Number.isFinite(line.start_ms) && Number.isFinite(line.end_ms));
  const position = (state.player?.position_s || 0) * 1000;
  const endingCue = state.lyric_ending_cue;
  const active = lines.find((line) => line.start_ms <= position && position < line.end_ms);
  const upcoming = lines.find((line) => line.start_ms > position);
  const positionKnown = Number.isFinite(state.player?.position_s) && state.player.position_s >= 0;
  const gap = !active && !!upcoming && upcoming.start_ms - position > 3000;
  const ending = !active && !upcoming && endingCue?.kind === "section_end"
    && Number.isFinite(endingCue.start_ms) && position >= endingCue.start_ms;
  const nextLyric = $("next-lyric");
  nextLyric.disabled = !state.current || playerBusy || !positionKnown || state.learning?.item_id === state.current?.id
    || !["playing", "paused"].includes(state.player?.status) || !(gap || ending);
  const outro = !!state.current && ending;
  setText(nextLyric.querySelector(".control-label"), outro ? t("片尾") : t("间奏"));
  nextLyric.setAttribute("aria-label", outro ? t("跳过片尾") : t("跳过间奏"));
  nextLyric.title = nextLyric.getAttribute("aria-label");
}

function renderSavedRecordings() {
  if (selectedPlaylistId !== "recordings") return;
  const container = $("library-songs");
  const focused = container.contains(document.activeElement) ? document.activeElement : null;
  if (!recordingHistory.length) {
    const empty = container.querySelector(":scope > .empty") || element("p", "empty");
    setText(empty, recordingStateUnavailable ? t("录音暂时不可用") : recordingStateBusy ? t("读取中…") : t("还没有录音"));
    if (container.firstChild !== empty || container.childNodes.length !== 1) container.replaceChildren(empty);
    return;
  }
  const previous = new Map([...container.querySelectorAll("[data-recording-id]")].map((row) => [row.dataset.recordingId, row]));
  const rows = recordingHistory.map((entry) => {
    let row = previous.get(entry.recording_id);
    if (!row) {
      row = element("article", "library-song");
      row.dataset.recordingId = entry.recording_id;
      const info = element("div", "song-info");
      info.append(element("h3", "song-title"), element("p", "song-detail muted"));
      const actions = element("div", "library-actions");
      const listen = songAction("play", "");
      listen.addEventListener("click", () => listenRecording(entry.recording_id));
      const player = songAction("player", "");
      player.addEventListener("click", () => playRecordingOnPlayer(entry.recording_id));
      const reveal = songAction("reveal", "");
      reveal.addEventListener("click", () => revealRecording(entry.recording_id));
      const remove = songAction("delete", "");
      remove.addEventListener("click", () => deleteRecording(entry.recording_id, remove));
      actions.append(listen, player, reveal, remove);
      row.append(info, actions);
    }
    setText(row.querySelector(".song-title"), entry.title || t("本地演唱"));
    const created = Number(entry.created_at_ns) / 1000000;
    const date = Number.isFinite(created) && created > 0 ? new Date(created).toLocaleString(window.karahimeI18n.language() === "en" ? "en-US" : "zh-CN", {
      month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
    const statuses = { recording: t("录音中"), processing: t("保存中"), failed: t("录音未完成") };
    const detail = [date, timeLabel((entry.duration_s || 0) * 1000), t(entry.notice) || statuses[entry.status]].filter(Boolean).join(" · ");
    const description = row.querySelector(".song-detail");
    setText(description, detail);
    description.hidden = !detail;
    const songPlaying = !!state?.current;
    const title = entry.title || t("本地演唱");
    const remove = row.querySelector(".library-actions").children[3];
    const labels = [t("{0}录音：{1}", [t("播放"), title]),
      songPlaying ? t("请先结束当前歌曲再在播放器回放") : t("在播放器播放录音：{0}", [title]),
      t("在 Finder 中显示录音：{0}", [title]),
      remove.dataset.armed ? t("再点一次删除录音：{0}", [title]) : t("删除录音：{0}", [title])];
    for (const [index, label] of labels.entries()) {
      const button = row.querySelector(".library-actions").children[index];
      if (button.getAttribute("aria-label") !== label) {
        button.setAttribute("aria-label", label);
        button.title = label;
      }
      button.disabled = recordingBusy || (index >= 2 ? !["ready", "failed"].includes(entry.status)
        : entry.status !== "ready" || (index === 1 && songPlaying));
    }
    row.querySelector(".library-actions").children[2].hidden = !clientIsHost;
    remove.hidden = !clientIsHost;
    remove.classList.toggle("is-armed", !!remove.dataset.armed);
    return row;
  });
  const retained = new Set(rows);
  for (const child of [...container.children]) if (!retained.has(child)) child.remove();
  rows.forEach((row, index) => { if (container.children[index] !== row) container.insertBefore(row, container.children[index] || null); });
  if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
}

function renderRecording() {
  const status = recordingState?.status;
  const recording = status === "recording";
  const saved = selectedRecording();
  const labels = { idle: t("本地录音"), recording: t("录音中"), processing: t("保存中"), ready: t("已保存"), failed: t("录音未完成") };
  const dock = $("dock-recording");
  const dockLabel = recording ? t("停止录音") : status === "processing" ? labels.processing : t("开始录音");
  const unavailableReason = recordingStateUnavailable ? t("录音状态读取失败，请重试。")
    : !state?.current && !recording ? t("请先点歌") : !recordingState?.can_start && !recording && status !== "processing" ? t("请先启用麦克风") : "";
  dock.disabled = recordingBusy || recordingStateUnavailable || (recording ? !Number.isInteger(recordingState?.generation)
    : !state?.current || recordingState?.can_start !== true || status === "processing");
  dock.setAttribute("aria-pressed", String(recording));
  dock.setAttribute("aria-label", `${dockLabel}${unavailableReason ? `，${unavailableReason}` : ""}`);
  const dockReason = (recordingStateUnavailable ? unavailableReason : t(recordingState?.last_error) || unavailableReason);
  dock.title = `${dockLabel}${dockReason ? `，${dockReason}` : ""}`;
  renderRecordingStatus();
  const selectedNote = $("recording-selected-note");
  setText(selectedNote, saved?.title || t("本地演唱"));
  selectedNote.hidden = !recordingAudioUrl;
  if (recordingAudioUrl && (saved?.recording_id !== recordingAudioId || saved?.status !== "ready")) {
    $("recording-audio").pause();
    $("recording-audio").removeAttribute("src");
    $("recording-audio").hidden = true;
    URL.revokeObjectURL(recordingAudioUrl);
    recordingAudioUrl = recordingAudioId = null;
  }
  $("recording-player").hidden = selectedPlaylistId !== "recordings" || !recordingAudioUrl || $("recording-audio").hidden;
  renderSavedRecordings();
}

// The bottom-bar button shows the take's elapsed time, then saving and, for this song's take, saved.
function renderRecordingStatus() {
  const status = recordingState?.status;
  let text = "";
  if (status === "recording") {
    const reading = Number.isFinite(recordingState.duration_s) ? Math.max(0, recordingState.duration_s) : 0;
    // The time runs locally between polls while the song plays, as the take does; a slower response never steps it back.
    const running = state?.player?.status === "playing" ? (Date.now() - (recordingClock?.at ?? Date.now())) / 1000 : 0;
    const elapsed = recordingClock?.id === recordingState.recording_id
      ? Math.max(reading, recordingClock.elapsed + running) : reading;
    recordingClock = { id: recordingState.recording_id, elapsed, at: Date.now() };
    text = timeLabel(Math.floor(elapsed) * 1000) || "0:00";
  } else {
    recordingClock = null;
    text = status === "processing" ? t("保存中")
      : status === "ready" && Number.isInteger(recordingState.generation) && recordingState.generation === state?.generation ? t("已保存") : "";
  }
  const label = $("dock-recording-status");
  setText(label, text);
  label.hidden = !text;
  $("dock-recording").classList.toggle("has-status", !!text);
}

function selectedRecording() {
  return recordingHistory.find((entry) => entry.recording_id === selectedRecordingId)
    || (recordingState?.status === "ready" ? recordingState : null);
}

async function refreshRecording() {
  if (recordingBusy || recordingStateBusy || document.hidden) return;
  recordingStateBusy = true;
  const revision = recordingRevision;
  try {
    const includeHistory = (document.body.dataset.view === "library" && selectedPlaylistId === "recordings")
      || ["recording", "processing"].includes(recordingState?.status);
    const [fresh, history] = await Promise.all([api("/api/recording"), includeHistory ? api("/api/recordings") : null]);
    if (revision !== recordingRevision) return;
    // Observed transitions confirm requests even when their control responses were lost.
    if (["recording", "processing"].includes(fresh.status)
      || (fresh.status === "ready" && fresh.recording_id !== recordingState?.recording_id)) pendingRecordingRequests.delete("start");
    if (["processing", "ready", "failed"].includes(fresh.status)) pendingRecordingRequests.delete("stop");
    recordingState = fresh;
    recordingStateUnavailable = false;
    if (history) recordingHistory = (Array.isArray(history.recordings) ? history.recordings : []).filter((entry) =>
      typeof entry.recording_id === "string" && typeof entry.status === "string");
    if (!recordingHistory.some((entry) => entry.recording_id === selectedRecordingId)) {
      selectedRecordingId = recordingHistory.find((entry) => entry.recording_id === fresh.recording_id)?.recording_id
        || recordingHistory[0]?.recording_id || null;
    }
    renderRecording();
  } catch {
    if (revision !== recordingRevision) return;
    recordingStateUnavailable = true;
    renderRecording();
  } finally {
    recordingStateBusy = false;
    renderSavedRecordings();
  }
}

async function recordingControl(action) {
  if (recordingBusy || !state) return;
  const generation = action === "stop" ? recordingState?.generation : state.generation;
  if (!Number.isInteger(generation)) { refreshRecording(); return; }
  // Only the same song's take retries its request; an older song's unanswered start is not reused.
  if (pendingRecordingRequests.get(action)?.generation !== generation) pendingRecordingRequests.set(action, { generation, request_id: requestId() });
  const pending = pendingRecordingRequests.get(action);
  if (action === "start") { $("recording-audio").pause(); $("recording-audio").hidden = true; }
  recordingBusy = true;
  recordingRevision += 1;
  renderRecording();
  try {
    recordingState = await api("/api/recording/control", { action, ...pending });
    recordingStateUnavailable = false;
    pendingRecordingRequests.delete(action);
  } catch (error) {
    if ([400, 409, 422].includes(error.status)) pendingRecordingRequests.delete(action);
    notice(error.message);
  } finally {
    recordingBusy = false;
    renderRecording();
    refreshRecording();
  }
}

async function loadRecordingAudio(id) {
  const selection = recordingHistory.find((entry) => entry.recording_id === id)
    || (recordingState?.recording_id === id ? recordingState : null);
  if (selection?.status !== "ready" || typeof id !== "string") throw new Error(t("请选择已保存的录音。"));
  const blob = await api(`/api/recordings/${encodeURIComponent(id)}/audio`, undefined, { binary: true, timeout: 60000 });
  return { id, blob };
}

$("dock-recording").addEventListener("click", (event) => {
  if (event.detail > 1) return;
  recordingControl(recordingState?.status === "recording" ? "stop" : "start");
});

async function listenRecording(id) {
  if (recordingBusy) return;
  selectedRecordingId = id;
  recordingBusy = true;
  renderRecording();
  try {
    if (recordingAudioId !== id || !recordingAudioUrl) {
      const { blob } = await loadRecordingAudio(id);
      if (recordingAudioUrl) URL.revokeObjectURL(recordingAudioUrl);
      recordingAudioUrl = URL.createObjectURL(blob);
      recordingAudioId = id;
      $("recording-audio").src = recordingAudioUrl;
    }
    $("recording-audio").hidden = false;
    $("recording-player").hidden = selectedPlaylistId !== "recordings";
    await $("recording-audio").play().catch(() => {});
  } catch (error) { notice(error.message); }
  finally { recordingBusy = false; renderRecording(); }
}

// A WKWebView answers window.confirm with false, so the button itself asks for a second click.
async function deleteRecording(id, button) {
  if (recordingBusy) return;
  if (!button.dataset.armed) {
    button.dataset.armed = "1";
    setTimeout(() => { delete button.dataset.armed; renderSavedRecordings(); }, 3000);
    renderSavedRecordings();
    return;
  }
  delete button.dataset.armed;
  recordingBusy = true;
  recordingRevision += 1;  // a list read before the delete must not bring the take back
  renderRecording();
  try {
    const fresh = await api(`/api/recordings/${encodeURIComponent(id)}`, undefined, { method: "DELETE" });
    recordingHistory = (Array.isArray(fresh?.recordings) ? fresh.recordings : []).filter((entry) =>
      typeof entry.recording_id === "string" && typeof entry.status === "string");
    if (selectedRecordingId === id) {
      selectedRecordingId = recordingHistory[0]?.recording_id || null;
      $("recording-audio").pause();
      $("recording-audio").removeAttribute("src");
    }
  } catch (error) { notice(error.message); }
  finally { recordingBusy = false; renderRecording(); renderSavedRecordings(); refreshRecording(); }
}

async function revealRecording(id) {
  try { await api(`/api/recordings/${encodeURIComponent(id)}/reveal`, {}); }
  catch (error) { notice(error.message); }
}

async function playRecordingOnPlayer(id) {
  if (recordingBusy || state?.current) return;
  recordingBusy = true;
  renderRecording();
  try {
    const fresh = await api(`/api/recordings/${encodeURIComponent(id)}/play`, {});
    if (fresh && Array.isArray(fresh.items)) { state = withLibraryFields(fresh); renderState(true); }
  } catch (error) { notice(error.message); }
  finally { recordingBusy = false; renderRecording(); }
}

scheduleRefresh(refreshRecording, 2000);
scheduleRefresh(() => { if (recordingState?.status === "recording") renderRecordingStatus(); }, 500);

function microphoneChannel(channel) {
  if (Array.isArray(microphoneState?.channels)) return microphoneState.channels.find((item) => item.channel === channel);
  return channel === 1 ? microphoneState : null;
}

function microphoneActive(channel) {
  return !!channel && (channel.enabled === true || channel.running === true || channel.status === "starting");
}

function microphoneRunning(channel) {
  return !!channel && (channel.running === true || ["muted", "monitoring"].includes(channel.status));
}

function microphoneId(name, channel) {
  return `mic-${name}${channel === 1 ? "" : "-2"}`;
}

function deviceOptions(id, devices, selected, placeholder, preferred) {
  const selector = $(id);
  const signature = JSON.stringify(devices.map((device) => [device.id, device.name, device.transport]));
  if (selector.dataset.devices !== signature) {
    const previous = Number(selector.value);
    const options = devices.map((device) => {
      const option = element("option", "", device.transport === "Bluetooth" ? t("{0} · 蓝牙", [device.name]) : device.name);
      option.value = device.id;
      return option;
    });
    selector.replaceChildren(...(options.length ? options : [element("option", "", placeholder)]));
    if (devices.some((device) => device.id === selected)) selector.value = selected;
    else if (devices.some((device) => device.id === previous)) selector.value = previous;
    else if (devices.some((device) => device.id === preferred)) selector.value = preferred;
    selector.dataset.devices = signature;
  }
}

function renderMicrophone(forceSliders = false) {
  if (window.karahimeWalkthrough?.isActive()) return;
  if (!microphoneState) return;
  const devices = Array.isArray(microphoneState.devices) ? microphoneState.devices : [];
  const inputs = devices.filter((device) => ["Built-in", "USB", "Bluetooth", "WASAPI"].includes(device.transport) && device.input?.channels > 0);
  const output = devices.find((device) => device.id === microphoneState.output_device_id);
  const canMonitorOutput = output?.output?.channels > 0 &&
    ["Built-in", "USB", "HDMI", "DisplayPort", "Bluetooth", "WASAPI"].includes(output.transport);
  const channels = [microphoneChannel(1), microphoneChannel(2)];
  const activeCount = channels.filter(microphoneActive).length;
  setText($("mic-badge"), activeCount ? t("{0} 路已启用", [activeCount]) : t("未启用"));
  setText($("mic-status"), !inputs.length ? t("未找到麦克风，请检查设备连接。")
    : output && !canMonitorOutput ? t("当前输出不支持麦克风监听，请在系统声音设置里切换输出设备。")
    : t("两支麦克风可分别调节音量，与伴奏共用系统输出。"));
  setText($("mic-route"), output ? t("共同输出：{0}（跟随系统）", [output.name])
    : t("系统默认输出暂时无法使用，请检查声音设置。"));
  for (const channel of [1, 2]) {
    const current = microphoneChannel(channel);
    const other = microphoneChannel(channel === 1 ? 2 : 1);
    const active = microphoneActive(current);
    const running = microphoneRunning(current);
    const available = inputs.filter((device) => !microphoneActive(other) || device.id !== other.input_device_id);
    const otherChoice = Number($(microphoneId("input", channel === 1 ? 2 : 1)).value);
    const preferred = available.find((device) => device.id !== otherChoice)?.id;
    const inputId = microphoneId("input", channel);
    deviceOptions(inputId, available, current?.input_device_id, t("没有可用的输入设备"), preferred);
    $(inputId).disabled = active || microphoneBusy || !available.length;
    if (active && available.some((device) => device.id === current.input_device_id)) $(inputId).value = current.input_device_id;
    const enable = $(microphoneId("enable", channel));
    setText(enable, active ? t("关闭麦克风 {0}", [channel]) : t("启用麦克风 {0}", [channel]));
    enable.disabled = microphoneBusy || !current || (!active && (!available.length || !canMonitorOutput));
    const mute = $(microphoneId("mute", channel));
    const listening = running && current?.muted === false;
    const muteLabel = running ? t("麦克风 {0} {1}", [channel, listening ? t("将监听静音") : t("取消监听静音")]) : `${t("选择麦克风")} ${channel}`;
    setControlIcon(mute, running && !listening ? "mic-off" : "mic");
    mute.setAttribute("aria-label", muteLabel);
    mute.title = muteLabel;
    if (running) mute.setAttribute("aria-pressed", String(listening));
    else mute.removeAttribute("aria-pressed");
    mute.disabled = microphoneBusy;
    for (const [name, property, scale, unit] of [["monitor-gain", "monitor_gain", 100, "%"],
      ["reverb", "reverb", 1, "%"], ["delay", "delay_ms", 1, " ms"]]) {
      const id = microphoneId(name, channel);
      const slider = $(id);
      const monitorGain = name === "monitor-gain";
      let value = current?.[property];
      if (monitorGain && !listening) value = 0;
      slider.disabled = microphoneBusy || !running || !Number.isFinite(value);
      if (monitorGain && pressedRange === slider && !forceSliders && !slider.disabled) continue;
      if ((forceSliders || monitorGain || !editing(slider)) && Number.isFinite(value)) slider.value = Math.round(value * scale);
      setText($(`${id}-label`), Number.isFinite(value) ? `${Math.round(value * scale)}${unit}` : "—");
    }
    const labels = { starting: t("启动中"), monitoring: t("监听中"), muted: t("监听静音"), disabled: t("未启用"), blocked: t("检查连接") };
    setText($(`mic${channel}-badge`), labels[current?.status] || t("未启用"));
    setText($(`mic${channel}-status`), t(current?.last_error) || (current?.status === "starting"
      ? t("请在 Mac 上授权使用麦克风。") : running ? current.muted ? t("监听已静音，录音包含此麦克风的声音。") : t("正在监听所选麦克风。")
        : t("选择输入设备后，点击“启用麦克风 {0}”。", [channel])));
  }
  renderRecording();
}
async function refreshMicrophone() {
  if (microphoneStateBusy || microphoneBusy || document.hidden) return;
  microphoneStateBusy = true;
  const revision = microphoneControlRevision;
  try {
    const fresh = await api("/api/microphone");
    if (revision !== microphoneControlRevision) return;
    microphoneState = fresh;
    renderMicrophone();
  } catch (error) {
    $("mic-status").textContent = error.message;
  } finally {
    microphoneStateBusy = false;
  }
}

async function microphoneControl(action, options = {}) {
  if (microphoneBusy) return;
  const channel = microphoneChannel(options.channel);
  const monitorVolume = action === "monitor_volume";
  const property = { monitor_volume: "monitor_gain", reverb: "reverb", delay: "delay_ms" }[action];
  const previousValue = channel?.[property];
  const previousMuted = channel?.muted;
  if (channel && property && !(monitorVolume && options.monitor_gain === 0)) channel[property] = options[property];
  if (channel && monitorVolume) channel.muted = options.monitor_gain === 0;
  microphoneBusy = true;
  microphoneControlRevision += 1;
  renderMicrophone();
  try {
    microphoneState = await api("/api/microphone/control", { action, ...options });
  } catch (error) {
    if (channel && property) channel[property] = previousValue;
    if (channel && monitorVolume) channel.muted = previousMuted;
    notice(error.message);
  } finally {
    microphoneBusy = false;
    renderMicrophone(true);
    refreshMicrophone();
  }
}

let settingsSectionId = "settings-sound";
let settingsScrollTop = 0;

function activateSettingsSection(sectionId) {
  const body = $("settings").querySelector(".settings-body");
  const target = $(sectionId);
  if (!target || target.parentElement !== body) return;
  settingsSectionId = sectionId;
  for (const page of body.querySelectorAll("[data-settings-page]")) page.hidden = page !== target;
  for (const button of $("settings").querySelectorAll("[data-settings-target]")) {
    const selected = button.dataset.settingsTarget === sectionId;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
  }
  $("settings").querySelector(".settings-nav").setAttribute("aria-orientation",
    window.matchMedia("(max-width: 760px)").matches ? "horizontal" : "vertical");
  if ($("settings").open) {
    const refresh = { "settings-sound": [refreshMicrophone], "settings-subtitles": [refreshSubtitleStyle],
      "settings-search": [refreshSearchSources, refreshDownloadSettings, refreshCache] }[sectionId] || [];
    for (const load of refresh) load();
  }
}

function navigateSettingsSection(sectionId) {
  const target = $(sectionId);
  const body = $("settings").querySelector(".settings-body");
  if (!target || target.parentElement !== body || sectionId === settingsSectionId) return;
  activateSettingsSection(sectionId);
  body.scrollTop = settingsScrollTop = 0;
}

for (const button of document.querySelectorAll("[data-settings-target]")) {
  button.addEventListener("click", () => navigateSettingsSection(button.dataset.settingsTarget));
  button.addEventListener("keydown", (event) => {
    const tabs = [...$("settings").querySelectorAll("[data-settings-target]")];
    const index = tabs.indexOf(button);
    let next;
    if (["ArrowDown", "ArrowRight"].includes(event.key)) next = (index + 1) % tabs.length;
    else if (["ArrowUp", "ArrowLeft"].includes(event.key)) next = (index + tabs.length - 1) % tabs.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = tabs.length - 1;
    else return;
    event.preventDefault();
    navigateSettingsSection(tabs[next].dataset.settingsTarget);
    tabs[next].focus();
  });
}
function rememberSettingsScroll() {
  if ($("settings").open) settingsScrollTop = $("settings").querySelector(".settings-body").scrollTop;
}
$("settings").addEventListener("cancel", rememberSettingsScroll);

$("settings-open").addEventListener("click", () => {
  if (!resourcesReady) return;
  $("settings").showModal();
  renderPlaybackSettings();
  refreshPresentation();
  activateSettingsSection(settingsSectionId);
  requestAnimationFrame(() => { $("settings").querySelector(".settings-body").scrollTop = settingsScrollTop; });
});
$("settings-close").addEventListener("click", () => { rememberSettingsScroll(); $("settings").close(); });
// Settings that change this Mac appear only in its own browser; the server enforces the same rule.
api("/api/client").then((client) => {
  clientAllowsAutomaticShare = client?.same_machine === false;
  queueSharedUrl();
  if (client?.host !== true) return;
  clientIsHost = true;
  for (const node of document.querySelectorAll("[data-host-only]")) node.hidden = false;
  renderSavedRecordings();
}).catch(() => {
  clientAllowsAutomaticShare = false;
  queueSharedUrl();
});
window.addEventListener("karahime:subscription-guide-open", () => {
  const dialog = $("settings");
  dialog.dataset.subscriptionGuide = "true";
  $("settings-heading").textContent = t("开始点唱");
  $("settings-close").setAttribute("aria-label", t("关闭订阅引导"));
  activateSettingsSection("settings-subscription");
  if (!dialog.open) dialog.showModal();
  dialog.querySelector(".settings-body").scrollTop = 0;
});
window.addEventListener("karahime:subscription-guide-finish", () => $("settings").close());
$("settings").addEventListener("close", () => {
  if (!$("settings").dataset.subscriptionGuide) return;
  delete $("settings").dataset.subscriptionGuide;
  $("settings-heading").textContent = t("设置");
  $("settings-close").setAttribute("aria-label", t("关闭设置"));
  window.dispatchEvent(new CustomEvent("karahime:subscription-guide-close"));
});
$("iphone-share").addEventListener("click", async () => {
  const button = $("iphone-share");
  if (button.disabled) return;
  button.disabled = true;
  try {
    // The host may spend up to its 20 s limit having Apple sign the shortcut.
    const blob = await api("/api/iphone-shortcut", undefined, { binary: true, timeout: 30000 });
    const url = URL.createObjectURL(blob);
    const link = element("a");
    link.href = url;
    link.download = t("点歌到KaraHime.shortcut");
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  } catch (error) { notice(error.message); }
  finally { button.disabled = false; }
});
for (const channel of [1, 2]) {
  $(microphoneId("enable", channel)).addEventListener("click", () => {
    const active = microphoneActive(microphoneChannel(channel));
    microphoneControl(active ? "disable" : "enable", active ? { channel } : {
      channel, input_device_id: Number($(microphoneId("input", channel)).value),
    });
  });
  $(microphoneId("mute", channel)).addEventListener("click", () => {
    const current = microphoneChannel(channel);
    if (microphoneRunning(current)) microphoneControl(current.muted ? "unmute" : "mute", { channel });
    else {
      $("settings-open").click();
      navigateSettingsSection("settings-sound");
      requestAnimationFrame(() => {
        const input = $(microphoneId("input", channel));
        input.scrollIntoView({ block: "nearest" });
        input.focus({ preventScroll: true });
      });
    }
  });
  for (const [name, action, field, scale, unit] of [["monitor-gain", "monitor_volume", "monitor_gain", 100, "%"],
    ["reverb", "reverb", "reverb", 1, "%"], ["delay", "delay", "delay_ms", 1, " ms"]]) {
    const id = microphoneId(name, channel);
    $(id).addEventListener("input", () => { $(`${id}-label`).textContent = `${$(id).value}${unit}`; });
    $(id).addEventListener("change", () => {
      if (!$(id).disabled) microphoneControl(action, { channel, [field]: Number($(id).value) / scale });
    });
  }
}
scheduleRefresh(refreshMicrophone, 2000);

window.addEventListener("karahime:languagechange", () => {
  stateSignature = "";
  for (const selector of [".song-badges", "#playlist-choices", "#japanese-display",
      "#download-youtube", "#download-youtube-music", "#download-bilibili", "#mic-input", "#mic-input-2", "#subtitle-font"]) {
    for (const node of document.querySelectorAll(selector)) {
      delete node.dataset.signature;
      delete node.dataset.lists;
      delete node.dataset.choices;
      delete node.dataset.devices;
      delete node.dataset.fonts;
    }
  }
  for (const id of ["queue-items", "library-songs", "discovery-results", "inspiration-themes", "current-song-actions"]) {
    $(id).replaceChildren();
    $(id).removeAttribute("data-results");
    $(id).removeAttribute("data-collections");
    $(id).removeAttribute("data-song");
  }
  $("idle-sing").removeAttribute("data-song");
  $("notice").hidden = true;
  setPlaybackCollapsed(document.body.dataset.playbackCollapsed === "true");
  renderResources();
  if (state) renderState();
  if (libraryState) renderLibrary();
  if ($("playlist-import-dialog").open) renderPlaylistImport();
  if (lastSearchResponse) renderResults(lastSearchResponse);
  const discovery = discoveryDocuments.get(discoveryKey()) || visibleNextDiscovery();
  if (discovery) renderDiscovery(discovery);
  if (inspirationDocument) renderInspiration(inspirationDocument);
  renderMicrophone();
  renderPresentation();
  renderSearchSources();
  renderDownloadSettings();
  renderCache();
  renderSubtitleStyle();
  renderRecording();
});

$("join").addEventListener("toggle", async () => {
  if (!$("join").open) return;
  const revision = ++qrRevision;
  try {
    // The Mac's address can change while this page stays open; each opening shows the current one.
    const blob = await api("/api/join-qr.svg", undefined, { binary: true });
    if (revision !== qrRevision) return;
    if (qrUrl) URL.revokeObjectURL(qrUrl);
    qrUrl = URL.createObjectURL(blob);
    $("join-qr").src = qrUrl;
    $("join-qr").hidden = false;
    $("join-message").textContent = t("手机和 Mac 连同一个 Wi-Fi，用手机相机扫码。");
  } catch (error) {
    if (revision !== qrRevision) return;
    // A QR from an earlier opening may show an old address, so a failed read hides it.
    $("join-qr").hidden = true;
    if (qrUrl) URL.revokeObjectURL(qrUrl);
    qrUrl = null;
    $("join-message").textContent = error.message;
  }
});

// A slow poll is not chained to the next one; only callers after a change wait for a fresh read.
scheduleRefresh(() => { if (!stateBusy) refreshState(); }, 2000);
window.karahimePreferences.ready.then(() => {
  $("resources-dialog").showModal();
  refreshResources();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    if (resourcesReady) { refreshState(); refreshPresentation(); refreshLibrary(); }
    else refreshResources();
  }
});
