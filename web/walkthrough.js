"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const t = (source, values) => window.karahimeI18n?.t(source, values) ?? String(source);

  window.karahimeI18n?.register({
    "示例": "Sample",
    "跳过": "Skip",
    "上一步": "Back",
    "下一步": "Next",
    "开始点歌": "Start singing",
    "新手引导": "Feature tour",
    "搜索想唱的歌": "Search for any song",
    "输入歌名、歌手或直接粘贴视频链接搜索，点右侧 **话筒图标** 就能点歌。不知道唱什么时，也可以直接逛推荐、榜单和灵感。":
      "Type a song title, artist, or paste a video link to search, then tap the **microphone button** to add it. You can also browse For you, Charts, and Inspiration.",
    "自动备好伴奏与歌词": "Backing tracks & lyrics prepared automatically",
    "点完的歌会进入 **已点队列**，歌罗姬会自动下载、分离伴奏并匹配歌词，很快就能开唱。候场歌曲可拖拽排序或一键顶歌。":
      "Added songs appear in **Queue**. KaraHime downloads the video, separates vocals, and syncs lyrics so you can sing right away. Drag to reorder or bump a song to the top.",
    "切原唱、切歌与学唱评分": "Switch vocals, skip, score & learn",
    "播放时可一键切换 **原唱 / 伴奏**、**切歌** 或跳过间奏，也能打开 **评分** 和 **学唱** 模式；上方还可调节升降调与音量。":
      "While singing, toggle **Vocals / Backing**, **Skip**, or jump past interludes, and try **Score** or **Learn** mode. Use the bar above to change key and volume.",
    "启用麦克风一起唱": "Connect microphones to sing together",
    "点击 **选择麦克风** 前往设置启用本机麦克风（最多支持双麦合唱）。启用后，可在这里快速静音或调节监听音量。":
      "Tap **Choose microphone** to enable up to two microphones in Settings. Once enabled, mute them or adjust monitor volume right here.",
    "手机扫码，多人一起点歌": "Scan on phones to queue songs together",
    "手机和电脑连接同一个 Wi-Fi，用相机扫描这里的 **二维码**，就能在手机上搜歌、点歌、切原唱，聚会不用挤在电脑前。":
      "On the same Wi-Fi, scan this **QR code** with any phone camera to search, queue songs, and switch vocals without crowding around the computer.",
    "单屏合并，大屏可拆分": "Split windows for TV or second screen",
    "默认是合并单窗口；接电视或外接显示器时，点这里可将 **播放画面** 和 **点歌台** 拆成两个独立窗口，把画面拖到大屏全屏唱。":
      "KaraHime starts in a single combined window. When connected to a TV or second display, click here to split the **stage** and **controls** into separate windows.",
    "晴天 周杰伦": "Bohemian Rhapsody Queen",
    "晴天 — 周杰伦 Official MV": "Bohemian Rhapsody — Queen (Official Video)",
    "YouTube · 杰威尔音乐 · 4:29": "YouTube · Queen Official · 5:55",
    "晴天（Live 演唱会版）— 周杰伦": "Bohemian Rhapsody (Live Aid) — Queen",
    "哔哩哔哩 · 音乐现场 · 4:52": "YouTube · Live Concert · 6:02",
    "稻香 — 周杰伦": "Don't Stop Me Now — Queen",
    "YouTube · 3:43 · 伴奏与歌词已就绪": "YouTube · 3:29 · Backing track & lyrics ready",
    "后来 — 刘若英": "Yesterday — The Beatles",
    "哔哩哔哩 · 5:41": "YouTube · 2:05",
    "正在分离伴奏与歌词": "Separating vocals & syncing lyrics",
    "晴天 — 周杰伦": "Bohemian Rhapsody — Queen",
    "YouTube · 正在播放（伴奏模式）": "YouTube · Now playing (Backing track)",
  });

  const SVG_NS = "http://www.w3.org/2000/svg";
  const NARROW_QUERY = "(max-width: 760px)";
  const isNarrow = () => window.matchMedia(NARROW_QUERY).matches;

  let active = false;
  let autoStarted = false;
  let stepIndex = 0;
  let activeSteps = [];
  let snapshot = null;
  let previousFocus = null;
  let blockerEl = null;
  let spotlightEl = null;
  let cardEl = null;
  let searchMockEl = null;
  let queueMockEl = null;
  let demoBadges = [];
  let rafId = null;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function icon(name, className = "ui-icon") {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", className);
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    const use = document.createElementNS(SVG_NS, "use");
    use.setAttribute("href", `/assets/lucide-sprite.svg#${name}`);
    svg.append(use);
    return svg;
  }

  function appendFormatted(parent, text) {
    const parts = String(text).split(/\*\*([^*]+)\*\*/g);
    parts.forEach((part, index) => {
      if (!part) return;
      if (index % 2 === 1) parent.append(el("strong", "", part));
      else parent.append(document.createTextNode(part));
    });
  }

  function createDemoBadge() {
    const badge = el("span", "walkthrough-demo-badge", t("示例"));
    demoBadges.push(badge);
    return badge;
  }

  function mockActionButton(iconName, className = "small-action song-action") {
    const btn = el("button", className);
    btn.type = "button";
    btn.tabIndex = -1;
    btn.append(icon(iconName, "ui-icon action-icon"));
    return btn;
  }

  function buildMockSearchResults() {
    const wrapper = el("div", "source-groups ranked-results");
    wrapper.id = "walkthrough-search-mock";
    const group = el("section", "source-group mixed-results");
    group.id = "walkthrough-mock-search-group";
    const heading = el("div", "source-heading");
    const h3 = el("h3", "", t("搜索结果"));
    h3.append(createDemoBadge());
    heading.append(h3, el("span", "muted", t("{0} 个版本", [2])));
    group.append(heading);

    const items = [
      {
        rank: "01",
        title: t("晴天 — 周杰伦 Official MV"),
        detail: t("YouTube · 杰威尔音乐 · 4:29"),
        duration: window.karahimeI18n?.language() === "en" ? "5:55" : "4:29",
        alt: false,
        ring: true,
      },
      {
        rank: "02",
        title: t("晴天（Live 演唱会版）— 周杰伦"),
        detail: t("哔哩哔哩 · 音乐现场 · 4:52"),
        duration: window.karahimeI18n?.language() === "en" ? "6:02" : "4:52",
        alt: true,
        ring: false,
      },
    ];

    for (const item of items) {
      const card = el("article", "result-card");
      const body = el("div", "result-body");
      const cover = el("div", "cover");
      const mockCover = el("div", `walkthrough-mock-cover${item.alt ? " alt" : ""}`);
      mockCover.append(icon("music", "ui-icon cover-icon"));
      cover.append(mockCover);
      const info = el("div", "song-info");
      const titleRow = el("div", "song-heading");
      titleRow.append(el("h4", "song-title", item.title));
      info.append(titleRow, el("p", "song-detail muted", item.detail));
      body.append(el("span", "song-rank", item.rank), cover, info, el("span", "song-duration", item.duration));

      const actions = el("div", "result-actions");
      const singBtn = mockActionButton("mic-vocal", `add-song song-action${item.ring ? " walkthrough-highlight-ring" : ""}`);
      const listBtn = mockActionButton("list-plus");
      actions.append(singBtn, listBtn);
      card.append(body, actions);
      group.append(card);
    }

    wrapper.append(group);
    return wrapper;
  }

  function buildMockQueue() {
    const wrapper = el("div", "queue-items");
    wrapper.id = "walkthrough-queue-mock";

    // Card 1: ready
    const card1 = el("article", "queue-card");
    const info1 = el("div", "song-info");
    const head1 = el("div", "song-heading");
    const readyStatus = el("span", "queue-status ready");
    readyStatus.append(icon("check", "ui-icon local-check"));
    head1.append(el("h4", "song-title", t("稻香 — 周杰伦")), readyStatus);
    const footer1 = el("div", "queue-footer");
    const actions1 = el("div", "queue-actions");
    const up1 = mockActionButton("arrow-up");
    up1.disabled = true;
    actions1.append(up1, mockActionButton("list-plus"), mockActionButton("trash"));
    footer1.append(actions1);
    info1.append(head1, el("p", "song-detail muted", t("YouTube · 3:43 · 伴奏与歌词已就绪")), footer1);
    card1.append(el("span", "queue-rank", "1"), info1);

    // Card 2: preparing 68%
    const card2 = el("article", "queue-card");
    const info2 = el("div", "song-info");
    const head2 = el("div", "song-heading");
    head2.append(el("h4", "song-title", t("后来 — 刘若英")), el("span", "queue-status", t("准备中")));
    const footer2 = el("div", "queue-footer");
    const progress = el("div", "preparation-progress");
    progress.style.setProperty("--completion", "68%");
    progress.append(el("span", "", t("正在分离伴奏与歌词")), el("span", "", "68%"));
    const actions2 = el("div", "queue-actions");
    actions2.append(mockActionButton("arrow-up"), mockActionButton("list-plus"), mockActionButton("trash"));
    footer2.append(progress, actions2);
    info2.append(head2, el("p", "song-detail muted", t("哔哩哔哩 · 5:41")), footer2);
    card2.append(el("span", "queue-rank", "2"), info2);

    wrapper.append(card1, card2);
    return wrapper;
  }

  function clearStepMocks() {
    document.body.removeAttribute("data-walkthrough-mock-playback");
    if (searchMockEl) { searchMockEl.remove(); searchMockEl = null; }
    if (queueMockEl) { queueMockEl.remove(); queueMockEl = null; }
    for (const badge of demoBadges) badge.remove();
    demoBadges = [];
    if (!snapshot) return;

    $("query").value = snapshot.query;
    $("search-panel").removeAttribute("data-walkthrough-search");
    for (const tab of document.querySelectorAll("button[data-song-mode]")) {
      const selected = tab.dataset.songMode === $("search-panel").dataset.songMode;
      tab.classList.toggle("active", selected);
      tab.setAttribute("aria-pressed", String(selected));
    }
    $("queue-items").hidden = false;
    $("queue-count").textContent = snapshot.queueCount;
    $("nav-queue-count").textContent = snapshot.navQueueCount;
    $("nav-queue-count").hidden = snapshot.navQueueCountHidden;
    $("current-title").textContent = snapshot.currentTitle;
    $("current-title").title = snapshot.currentTitleAttr;
    $("current-description").textContent = snapshot.currentDescription;
    $("current-description").hidden = snapshot.currentDescriptionHidden;
    $("quick-volume-label").textContent = snapshot.quickVolumeLabel;
    const vocalLabel = $("vocal")?.querySelector(".control-label");
    if (vocalLabel) vocalLabel.textContent = snapshot.vocalLabel;
    window.karahimeWalkthroughHost?.setViewVisual("search");
  }

  function applyMockSearch() {
    window.karahimeWalkthroughHost?.setViewVisual("search");
    $("query").value = t("晴天 周杰伦");
    for (const tab of document.querySelectorAll("button[data-song-mode]")) {
      const selected = tab.dataset.songMode === "search";
      tab.classList.toggle("active", selected);
      tab.setAttribute("aria-pressed", String(selected));
    }
    $("search-panel").dataset.walkthroughSearch = "true";
    searchMockEl = buildMockSearchResults();
    $("search-panel").append(searchMockEl);
  }

  function applyMockQueue() {
    if (isNarrow()) window.karahimeWalkthroughHost?.setViewVisual("queue");
    $("queue-heading").append(createDemoBadge());
    $("queue-count").textContent = t("{0} 首候场", [2]);
    $("nav-queue-count").textContent = "2";
    $("nav-queue-count").hidden = false;
    $("queue-items").hidden = true;
    queueMockEl = buildMockQueue();
    $("queue-items").after(queueMockEl);
  }

  function applyMockPlayback() {
    window.karahimeWalkthroughHost?.setPlaybackCollapsed(false);
    document.body.setAttribute("data-walkthrough-mock-playback", "true");
    $("current-title").textContent = t("晴天 — 周杰伦");
    $("current-title").append(createDemoBadge());
    $("current-description").hidden = false;
    $("current-description").textContent = t("YouTube · 正在播放（伴奏模式）");
    $("quick-volume-label").textContent = "100%";
    const vocalLabel = $("vocal")?.querySelector(".control-label");
    if (vocalLabel) vocalLabel.textContent = window.karahimeI18n?.language() === "en" ? "Backing" : t("伴奏");
  }

  function unionRects(rects) {
    return {
      left: Math.min(...rects.map((r) => r.left)),
      top: Math.min(...rects.map((r) => r.top)),
      right: Math.max(...rects.map((r) => r.right)),
      bottom: Math.max(...rects.map((r) => r.bottom)),
    };
  }

  function buildSteps() {
    const steps = [
      {
        id: "search",
        title: "搜索想唱的歌",
        body: "输入歌名、歌手或直接粘贴视频链接搜索，点右侧 **话筒图标** 就能点歌。不知道唱什么时，也可以直接逛推荐、榜单和灵感。",
        setup() { applyMockSearch(); },
        rect() {
          const form = $("search-form").getBoundingClientRect();
          const group = $("walkthrough-mock-search-group").getBoundingClientRect();
          if (isNarrow()) {
            const nav = document.querySelector(".nav-rail").getBoundingClientRect();
            return { left: 10, top: nav.top + 4, right: window.innerWidth - 10, bottom: group.bottom };
          }
          return unionRects([form, group]);
        },
        prefer: "bottom",
      },
      {
        id: "queue",
        title: "自动备好伴奏与歌词",
        body: "点完的歌会进入 **已点队列**，歌罗姬会自动下载、分离伴奏并匹配歌词，很快就能开唱。候场歌曲可拖拽排序或一键顶歌。",
        setup() {
          applyMockPlayback();
          applyMockQueue();
        },
        rect() {
          const toolbar = document.querySelector(".queue-toolbar").getBoundingClientRect();
          const items = $("walkthrough-queue-mock").getBoundingClientRect();
          if (isNarrow()) {
            const nav = document.querySelector(".nav-rail").getBoundingClientRect();
            return { left: 10, top: nav.top + 4, right: window.innerWidth - 10, bottom: items.bottom };
          }
          return unionRects([toolbar, items]);
        },
        prefer: "bottom",
      },
      {
        id: "playback",
        title: "切原唱、切歌与学唱评分",
        body: "播放时可一键切换 **原唱 / 伴奏**、**切歌** 或跳过间奏，也能打开 **评分** 和 **学唱** 模式；上方还可调节升降调与音量。",
        setup() {
          applyMockPlayback();
          applyMockQueue();
          if (isNarrow()) window.karahimeWalkthroughHost?.setViewVisual("search");
        },
        rect() {
          return $("playback-controls").getBoundingClientRect();
        },
        prefer: "top",
      },
      {
        id: "microphones",
        title: "启用麦克风一起唱",
        body: "点击 **选择麦克风** 前往设置启用本机麦克风（最多支持双麦合唱）。启用后，可在这里快速静音或调节监听音量。",
        setup() {
          applyMockPlayback();
        },
        rect() {
          return $("playback-microphones").getBoundingClientRect();
        },
        prefer: "top",
      },
      {
        id: "qr",
        title: "手机扫码，多人一起点歌",
        body: "手机和电脑连接同一个 Wi-Fi，用相机扫描这里的 **二维码**，就能在手机上搜歌、点歌、切原唱，聚会不用挤在电脑前。",
        setup() {},
        rect() {
          return document.querySelector("#join > summary").getBoundingClientRect();
        },
        prefer: "bottom",
      },
    ];

    const presentationButton = $("presentation-toggle");
    if (window.karahimeNativeWindow === true && presentationButton && !presentationButton.hidden) {
      steps.push({
        id: "presentation",
        title: "单屏合并，大屏可拆分",
        body: "默认是合并单窗口；接电视或外接显示器时，点这里可将 **播放画面** 和 **点歌台** 拆成两个独立窗口，把画面拖到大屏全屏唱。",
        setup() {},
        rect() {
          return presentationButton.getBoundingClientRect();
        },
        prefer: "bottom",
      });
    }
    return steps;
  }

  function positionOverlay(step) {
    if (!active || !spotlightEl || !cardEl) return;
    const raw = step.rect();
    const pad = 6;
    const sLeft = Math.max(4, raw.left - pad);
    const sTop = Math.max(4, raw.top - pad);
    const sRight = Math.min(window.innerWidth - 4, raw.right + pad);
    const sBottom = Math.min(window.innerHeight - 4, raw.bottom + pad);
    const sWidth = Math.max(24, sRight - sLeft);
    const sHeight = Math.max(24, sBottom - sTop);

    spotlightEl.style.left = `${sLeft}px`;
    spotlightEl.style.top = `${sTop}px`;
    spotlightEl.style.width = `${sWidth}px`;
    spotlightEl.style.height = `${sHeight}px`;

    const cRect = cardEl.getBoundingClientRect();
    const gap = 14;
    let placement = step.prefer;
    if (placement === "bottom" && sBottom + gap + cRect.height > window.innerHeight - 8) {
      placement = "top";
    } else if (placement === "top" && sTop - gap - cRect.height < 8) {
      placement = "bottom";
    }
    const targetCenterX = sLeft + sWidth / 2;
    const cLeft = Math.max(12, Math.min(window.innerWidth - cRect.width - 12, targetCenterX - cRect.width / 2));
    const cTop = placement === "bottom"
      ? Math.min(window.innerHeight - cRect.height - 12, sBottom + gap)
      : Math.max(12, sTop - gap - cRect.height);
    const arrowX = Math.max(20, Math.min(cRect.width - 20, targetCenterX - cLeft));

    cardEl.dataset.placement = placement;
    cardEl.style.left = `${cLeft}px`;
    cardEl.style.top = `${cTop}px`;
    cardEl.style.setProperty("--arrow-x", `${arrowX}px`);
  }

  function renderStep(focusPrimary = false) {
    if (!active || !activeSteps.length) return;
    stepIndex = Math.max(0, Math.min(stepIndex, activeSteps.length - 1));
    const step = activeSteps[stepIndex];
    const isLast = stepIndex === activeSteps.length - 1;

    if (window.scrollY > 0) window.scrollTo(0, 0);
    clearStepMocks();
    step.setup();

    cardEl.replaceChildren();
    cardEl.dataset.step = step.id;

    const header = el("div", "walkthrough-header");
    const meta = el("div", "walkthrough-meta");
    meta.append(el("span", "walkthrough-step-pill", `${stepIndex + 1} / ${activeSteps.length}`));
    const dots = el("span", "walkthrough-dots");
    dots.setAttribute("aria-hidden", "true");
    activeSteps.forEach((_, idx) => {
      dots.append(el("span", `walkthrough-dot${idx === stepIndex ? " active" : idx < stepIndex ? " done" : ""}`));
    });
    meta.append(dots);
    const skipBtn = el("button", "walkthrough-skip", t("跳过"));
    skipBtn.type = "button";
    skipBtn.id = "walkthrough-skip";
    skipBtn.addEventListener("click", () => finish(true));
    header.append(meta, skipBtn);

    const title = el("h3", "walkthrough-title", t(step.title));
    title.id = "walkthrough-title";
    const body = el("p", "walkthrough-body");
    body.id = "walkthrough-body";
    appendFormatted(body, t(step.body));

    const footer = el("div", "walkthrough-footer");
    if (stepIndex > 0) {
      const prevBtn = el("button", "walkthrough-btn walkthrough-btn-secondary", t("上一步"));
      prevBtn.type = "button";
      prevBtn.id = "walkthrough-prev";
      prevBtn.addEventListener("click", () => {
        stepIndex -= 1;
        renderStep(true);
      });
      footer.append(prevBtn);
    }
    const nextBtn = el("button", "walkthrough-btn walkthrough-btn-primary", t(isLast ? "开始点歌" : "下一步"));
    nextBtn.type = "button";
    nextBtn.id = "walkthrough-next";
    nextBtn.addEventListener("click", () => {
      if (isLast) {
        finish(true);
      } else {
        stepIndex += 1;
        renderStep(true);
      }
    });
    footer.append(nextBtn);

    cardEl.append(header, title, body, footer);
    positionOverlay(step);
    if (focusPrimary) nextBtn.focus({ preventScroll: true });
  }

  function onKeyDown(event) {
    if (!active) return;
    if (event.key === "Tab" && cardEl.contains(document.activeElement)) {
      const first = $("walkthrough-skip");
      const last = $("walkthrough-next");
      if (document.activeElement === (event.shiftKey ? first : last)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus({ preventScroll: true });
      }
    } else if (event.key === "Escape") {
      event.preventDefault();
      finish(true);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      if (stepIndex < activeSteps.length - 1) {
        stepIndex += 1;
        renderStep(true);
      }
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      if (stepIndex > 0) {
        stepIndex -= 1;
        renderStep(true);
      }
    }
  }

  function onViewportChange() {
    if (!active || rafId !== null) return;
    rafId = requestAnimationFrame(() => {
      rafId = null;
      if (!active) return;
      renderStep(cardEl.contains(document.activeElement));
    });
  }

  function captureSnapshot() {
    const hostSnapshot = window.karahimeWalkthroughHost?.getSnapshot() || {
      view: document.body.dataset.view || "search",
      playbackCollapsed: document.body.dataset.playbackCollapsed === "true",
    };
    return {
      ...hostSnapshot,
      query: $("query").value,
      queueCount: $("queue-count").textContent,
      navQueueCount: $("nav-queue-count").textContent,
      navQueueCountHidden: $("nav-queue-count").hidden,
      currentTitle: $("current-title").textContent,
      currentTitleAttr: $("current-title").title,
      currentDescription: $("current-description").textContent,
      currentDescriptionHidden: $("current-description").hidden,
      quickVolumeLabel: $("quick-volume-label").textContent,
      vocalLabel: $("vocal")?.querySelector(".control-label")?.textContent || "",
    };
  }

  function start({ force = false } = {}) {
    if (active || !window.karahimeWalkthroughHost?.isReady()) return false;
    if (!force && document.querySelector("dialog[open]")) return false;
    const settingsDialog = $("settings");
    if (force && settingsDialog?.open) settingsDialog.close();
    if (document.querySelector("dialog[open]")) return false;
    const join = $("join");
    if (join?.open) join.open = false;

    activeSteps = buildSteps();
    if (!activeSteps.length) return false;

    previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    snapshot = captureSnapshot();
    for (const panel of document.querySelectorAll(".room, .playback-bar")) panel.inert = true;
    active = true;
    stepIndex = 0;

    blockerEl = el("div", "walkthrough-blocker");
    spotlightEl = el("div", "walkthrough-spotlight");
    cardEl = el("section", "walkthrough-card");
    cardEl.id = "walkthrough-card";
    cardEl.setAttribute("role", "dialog");
    cardEl.setAttribute("aria-modal", "true");
    cardEl.setAttribute("aria-labelledby", "walkthrough-title");
    cardEl.setAttribute("aria-describedby", "walkthrough-body");

    document.body.append(blockerEl, spotlightEl, cardEl);
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("resize", onViewportChange);
    window.addEventListener("scroll", onViewportChange, { passive: true });
    renderStep(true);
    return true;
  }

  function finish(persist) {
    if (!active) return;
    if (rafId !== null) { cancelAnimationFrame(rafId); rafId = null; }
    window.removeEventListener("keydown", onKeyDown, true);
    window.removeEventListener("resize", onViewportChange);
    window.removeEventListener("scroll", onViewportChange);

    const saved = snapshot;
    clearStepMocks();
    blockerEl?.remove();
    spotlightEl?.remove();
    cardEl?.remove();
    blockerEl = spotlightEl = cardEl = null;
    snapshot = null;
    for (const panel of document.querySelectorAll(".room, .playback-bar")) panel.inert = false;
    active = false;

    window.karahimeWalkthroughHost?.restore(saved);
    if (persist) window.karahimePreferences?.completeWalkthrough?.();

    if (previousFocus && document.contains(previousFocus) && !previousFocus.closest("dialog:not([open])")) {
      previousFocus.focus({ preventScroll: true });
    }
    previousFocus = null;
  }

  function maybeAutoStart() {
    if (autoStarted) return;
    if (!window.karahimePreferences?.shouldShowWalkthrough?.()) return;
    autoStarted = true;
    // Let initial layout settle before measuring spotlight coordinates.
    requestAnimationFrame(() => start({ force: false }));
  }

  window.karahimeWalkthrough = {
    start,
    close: () => finish(true),
    isActive: () => active,
  };

  $("walkthrough-replay")?.addEventListener("click", () => start({ force: true }));
  window.addEventListener("karahime:app-ready", maybeAutoStart);
  window.addEventListener("karahime:languagechange", () => {
    if (active) renderStep(false);
  });
  if (window.karahimeWalkthroughHost?.isReady()) maybeAutoStart();
})();
