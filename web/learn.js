// Learn-to-sing mode in the player area: controls, step list, lines, and the sheet of the current line.
"use strict";
(() => {
  const S = window.Stage;
  const WORDS = {
    zh: { line: "第 {0}/{1} 句", preparing: "正在准备学唱…", downloading: "正在下载人声…",
          rebuilding: "正在重新准备这首歌，人声分离可能需要更长时间…",
          vocals_unavailable: "这首歌的人声文件已不可用，暂时无法学唱。",
          download_failed: "人声下载失败，请检查网络和登录状态。", retryDownload: "重新下载", unavailable: "这首歌暂时无法学唱，需要分离出的人声和逐字时间的歌词，且歌曲不超过 10 分钟。",
          failed: "学唱准备失败，请退出后重试。", cloud: "学唱需要歌罗姬云服务：请检查登录、订阅和网络，然后退出重试。", start: "开始", stop: "暂停", prev: "上一句", next: "下一句", exit: "退出学唱",
          jianpu: "简谱", staff: "五线谱", metronome: "节拍器", lights: "节拍灯",
          countIn: "预备拍", settings: "练习设置", grouping: "练习分段", length: "每段长度", unit: "小节", unitOne: "小节", sectionOne: "每段 1 小节", section: "每段 {0} 小节",
          display: "谱面与节拍", notation: "谱面", smart: "智能", full: "完整一小节", off: "关闭", one: "1 拍", beats: "{0} 拍",
          summary: "{0}预备拍", noCount: "无预备拍", level: "音量", guideLabel: "原唱",
          auto: "自动进入下一句", steps: "每句练习流程", lines: "歌词", reset: "恢复默认流程",
          flowHint: "每句按顺序执行，可拖动调整。", addStep: "＋ 添加步骤", stepsFull: "最多 {0} 个步骤",
          autoHint: "一句完成后自动进入下一句",
          ready: "选择一句后点击开始", micMissing: "启用麦克风后才能评分和回放", retry: "第 {0} 次演唱",
          runFailed: "这次学唱中断了，请点击开始重试。", operationFailed: "学唱操作失败，请重试。",
          listen: "聆听原唱", vocals: "聆听人声", vocalVolume: "人声音量", guide: "混入原唱的比例", melody: "播放旋律", volume: "钢琴音量", wait: "等待", sing: "跟伴奏演唱", replay: "回放我的演唱", score: "查看评分", retryStep: "未达标时重唱",
          seconds: "秒", points: "分", key: "1={0}", measure: "第 {0} 小节", less: "减少", more: "增加", remove: "删除步骤",
          low: "{0} 个音偏低（音符上有 ↑），可以再唱高一点", high: "{0} 个音偏高（音符上有 ↓），可以再唱低一点",
          silent: "{0} 个音几乎没唱出来，注意跟上节奏", good: "音准很好！", notYet: "还没有唱这一句", pts: "{0} 分" },
    en: { line: "Line {0}/{1}", preparing: "Preparing practice…", downloading: "Downloading vocals…",
          rebuilding: "Preparing this song again. Separating vocals may take a little longer…",
          vocals_unavailable: "The vocal track for this song is no longer available for practice.",
          download_failed: "Could not download vocals. Check your connection and sign-in.", retryDownload: "Retry download",
          unavailable: "This song can't be learned yet. It needs a separated vocal, word-timed lyrics, and at most 10 minutes of music.",
          failed: "Learn mode could not be prepared. Exit and try again.",
          cloud: "Learn mode needs the KaraHime cloud service. Check sign-in, subscription and network, then exit and try again.", start: "Start", stop: "Pause", prev: "Previous", next: "Next",
          exit: "Exit", jianpu: "Numbers", staff: "Staff", metronome: "Metronome", lights: "Beat lights",
          countIn: "Count-in", settings: "Settings", grouping: "Practice by", length: "Section length", unit: "bars", unitOne: "bar", sectionOne: "1 bar", section: "{0} bars",
          display: "Score and beat", notation: "Score", smart: "Smart", full: "Full bar", off: "Off", one: "1 beat", beats: "{0} beats",
          summary: "{0} count-in", noCount: "No count-in", level: "Volume", guideLabel: "Vocals",
          auto: "Advance automatically", steps: "Practice flow per line", lines: "Lyrics",
          flowHint: "Runs in order for each line. Drag to reorder.", addStep: "＋ Add a step", stepsFull: "At most {0} steps",
          autoHint: "Move on to the next line when one is done",
          reset: "Restore the default flow", ready: "Choose a line, then press Start", micMissing: "Turn on a microphone to score and replay your singing",
          retry: "Attempt {0}", listen: "Listen", vocals: "Vocals only", vocalVolume: "Vocal volume", guide: "Original vocal mixed in", melody: "Melody", volume: "Piano volume", wait: "Wait", sing: "Sing", replay: "Play back", score: "Score",
          retryStep: "Retry if below", seconds: "s", points: "pts", less: "Less", more: "More", remove: "Remove step",
          key: "1={0}", measure: "Measure {0}",
          low: "{0} notes were flat (↑ above them): sing a little higher", high: "{0} notes were sharp (↓ above them): sing a little lower",
          silent: "{0} notes were barely sung: keep up with the rhythm", good: "Great pitch!", notYet: "Not sung yet", pts: "{0} pts",
          runFailed: "Practice stopped. Press Start to try again.", operationFailed: "The learn action failed. Try again.",
          low1: "1 note was flat (↑ above it): sing a little higher", high1: "1 note was sharp (↓ above it): sing a little lower",
          silent1: "1 note was barely sung: keep up with the rhythm" },
  };
  const BAR_WORDS = {
    zh: { byLine: "按歌词行", byBar: "按小节", count: "每段小节数", missing: "这首歌缺少小节信息",
          line: "第 {0}/{1} 段", range: "第 {0}–{1} 小节", pickup: "弱起", prev: "上一段", next: "下一段",
          auto: "自动进入下一段", steps: "每段练习流程", lines: "练习段落", flowHint: "每段按顺序执行，可拖动调整。",
          autoHint: "一段完成后自动进入下一段",
          ready: "选择一段后点击开始" },
    en: { byLine: "Lyrics", byBar: "Bars", count: "Bars per section", missing: "No bar timing for this song",
          line: "Section {0}/{1}", range: "Bars {0}–{1}", pickup: "Pickup", steps: "Practice flow per section", lines: "Sections",
          flowHint: "Runs in order for each section. Drag to reorder.", autoHint: "Advance to the next section when done",
          ready: "Choose a section, then press Start" },
  };
  const STEP_WORD = { listen: "listen", vocals: "vocals", melody: "melody", wait: "wait", sing: "sing", replay: "replay", score: "score", retry: "retryStep" };
  const LIMITS = { wait: [0, 10, 0.5, "seconds"], score: [0, 10, 0.5, "seconds"], retry: [0, 100, 5, "points"] };
  const SLIDERS = { melody: [200, 100, "volume", "level"], vocals: [200, 100, "vocalVolume", "level"], sing: [100, 0, "guide", "guideLabel"] };  // max, default, accessible name, short label
  const MAX_STEPS = 20;  // the controller refuses a longer flow
  const view = { learn: null, sheet: null, line: -1, signature: "", interactive: false, staffNotes: [], notation: load("notation", "jianpu"),
                 beat: load("beat", "lights") === "off" ? "off" : "lights", metronome: load("metronome", "") === "1", verdictKey: "", sheetKey: "",
                 audio: null, lastTick: -1 };
  const w = (key, ...args) => {
    const labels = BAR_WORDS[S.state.language] || BAR_WORDS.zh;
    const words = WORDS[S.state.language] || WORDS.zh;
    const label = view.learn?.bars ? (labels[key] ?? words[key]) : (words[key] ?? labels[key]);
    return label.replace(/\{(\d)\}/g, (_, i) => args[i]);
  };
  function load(name, fallback) { try { return localStorage.getItem("karahime-learn-" + name) || fallback; } catch (e) { return fallback; } }
  function save(name, value) { try { localStorage.setItem("karahime-learn-" + name, value); } catch (e) {} }
  function el(tag, className, text) { const node = document.createElement(tag); if (className) node.className = className; if (text !== undefined) node.textContent = text; return node; }
  let operationRevision = 0, operationError = false;
  async function post(body) {
    const revision = ++operationRevision;
    operationError = false;
    renderStatus();
    try {
      const response = await fetch("/api/learn", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!response.ok) throw new Error("Learn action failed");
    } catch {
      if (revision !== operationRevision || !view.learn) return;
      operationError = true;
      renderStatus();
    }
  }

  const root = el("div"); root.id = "learn"; root.hidden = true;
  root.innerHTML = `<header><div class="title"><b class="line"></b><span class="status" role="status"></span></div>
    <div class="group"><button class="prev"></button><button class="run primary"></button><button class="next"></button></div>
    <button class="exit"></button></header>
    <main><div class="lane-space"></div><canvas class="beat"></canvas><div class="verdict-box"></div><div id="learn-sheet"></div></main>
    <aside><div class="panel-top">
    <details class="settings">
      <summary><b data-word="settings"></b><span class="brief"></span></summary>
      <h2 data-word="grouping"></h2>
      <div class="group grouping"><button class="by-line"></button><button class="by-bar"></button></div>
      <div class="length"><span data-word="length"></span><div class="stepper">
        <button class="minus">−</button><input class="bars" type="number" min="1" step="1" required>
        <span class="unit"></span><button class="plus">+</button></div></div>
      <h2 data-word="display"></h2>
      <label><span data-word="notation"></span><select class="notation">
        <option value="jianpu" data-word="jianpu"></option><option value="staff" data-word="staff"></option></select></label>
      <label><span data-word="lights"></span><input type="checkbox" class="beat-mode"></label>
      <label><span data-word="metronome"></span><input type="checkbox" class="metronome"></label>
      <label><span data-word="countIn"></span><select class="count-in">
        <option value="smart" data-word="smart"></option><option value="full" data-word="full"></option>
        <option value="1" data-word="one"></option><option value="2"></option><option value="3"></option><option value="4"></option>
        <option value="" data-word="off"></option></select></label>
      <hr>
      <label><span data-word="auto"></span><input type="checkbox" class="auto"></label>
    </details>
    <h2 class="steps-title"></h2><p class="flow-hint"></p><ol class="steps"></ol><button class="reset"></button></div>
    <h2 class="lines-title"></h2><ul class="lines"></ul></aside>`;
  document.body.prepend(root);
  const q = selector => root.querySelector(selector), sheetBox = q("#learn-sheet");
  q(".prev").onclick = () => post({ action: "previous" });
  q(".next").onclick = () => post({ action: "next" });
  q(".run").onclick = () => post({ action: view.learn?.running ? "stop" : "start" });
  q(".exit").onclick = () => post({ action: "exit" });
  q(".reset").onclick = () => setSteps([{ type: "listen" }, { type: "sing" }, { type: "replay" }, { type: "score", value: 2 }]);
  // The add-step menu closes when the user clicks anywhere else.
  document.addEventListener("click", event => {
    if (!event.target.closest?.("#learn .add-row")) { view.addOpen = false; q(".add-menu")?.setAttribute("hidden", ""); }
  });
  const settings = q(".settings");
  settings.ontoggle = () => {
    if (!settings.open) q(".lines .sel")?.scrollIntoView({ block: "nearest" });
  };
  const bars = q(".bars");
  q(".by-line").onclick = () => post({ action: "settings", bars: 0 });
  q(".by-bar").onclick = () => post({ action: "settings", bars: Number(bars.value) });
  bars.onkeydown = e => { if (e.key === "Enter") bars.blur(); };
  bars.onchange = () => {
    if (!bars.validity.valid) { bars.value = view.learn.bars; return; }
    post({ action: "settings", bars: bars.valueAsNumber });
  };
  q(".minus").onclick = () => { bars.stepDown(); bars.onchange(); };
  q(".plus").onclick = () => { bars.stepUp(); bars.onchange(); };
  const count = q(".count-in");
  count.onchange = () => {
    if (count.value && !window.webkit?.messageHandlers?.stage) audio();
    post({ action: "settings", count_in: count.value || false });
  };
  q(".auto").onclick = () => post({ action: "settings", auto_next: !view.learn?.auto_next });
  q(".notation").onchange = () => { view.notation = q(".notation").value; save("notation", view.notation); renderControls(); renderSheet(); };
  q(".metronome").onclick = () => {
    view.metronome = !view.metronome; save("metronome", view.metronome ? "1" : "");
    if (view.metronome && !window.webkit?.messageHandlers?.stage) audio();
    renderControls();
  };
  q(".beat-mode").onclick = () => { view.beat = view.beat === "off" ? "lights" : "off"; save("beat", view.beat); renderControls(); };

  function setInteractive(on) {
    if (view.interactive === on) return;
    view.interactive = on;
    window.chrome?.webview?.postMessage(on);
    try { window.webkit.messageHandlers.stage.postMessage({ interactive: on }); } catch (e) {}
  }

  function setSteps(steps) { post({ action: "steps", steps }); }

  function renderStatus() {
    const learn = view.learn, step = learn?.steps?.find(s => s.id === learn.step);
    const status = operationError ? w("operationFailed") : learn?.error === "run_failed" ? w("runFailed")
      : learn?.status !== "ready" ? "" : learn.running && step
        ? w(STEP_WORD[step.type]) + (learn.note?.startsWith("retry:") ? " · " + w("retry", learn.note.slice(6)) : "")
        : learn.microphones ? w("ready") : w("micMissing");
    const label = q(".status");
    label.classList.toggle("error", operationError || learn?.error === "run_failed");
    if (label.textContent !== status) label.textContent = status;
  }

  function renderControls() {
    const learn = view.learn, ready = learn.status === "ready";
    root.classList.toggle("pending", !ready);
    q(".line").textContent = ready ? w("line", learn.line + 1, learn.lines) : "";
    renderStatus();
    for (const [selector, word] of [[".prev", "prev"], [".next", "next"], [".exit", "exit"], [".reset", "reset"]]) q(selector).textContent = w(word);
    q(".run").textContent = learn.running ? "❚❚ " + w("stop") : "▶ " + w("start");
    for (const selector of [".prev", ".next", ".run"]) q(selector).disabled = !ready;
    for (const node of root.querySelectorAll("[data-word]")) node.textContent = w(node.dataset.word);
    q(".notation").value = view.notation;
    q(".beat-mode").checked = view.beat !== "off";
    q(".metronome").checked = view.metronome;
    for (const [selector, key, active] of [[".by-line", "byLine", !learn.bars], [".by-bar", "byBar", !!learn.bars]]) {
      const button = q(selector);
      button.textContent = w(key);
      button.classList.toggle("on", active);
      button.setAttribute("aria-pressed", String(active));
    }
    q(".by-bar").disabled = !learn.max_bars;
    q(".by-bar").title = learn.max_bars ? "" : w("missing");
    q(".length").hidden = !learn.bars;
    bars.max = learn.max_bars || 1;
    bars.title = w("count");
    bars.setAttribute("aria-label", bars.title);
    if (document.activeElement !== bars) bars.value = learn.bars || Math.min(learn.preferred_bars ?? 4, bars.max);
    const single = learn.bars === 1;
    q(".unit").textContent = w(single ? "unitOne" : "unit");
    q(".minus").disabled = learn.bars <= 1;
    q(".plus").disabled = learn.bars >= learn.max_bars;
    q(".minus").setAttribute("aria-label", w("less"));
    q(".plus").setAttribute("aria-label", w("more"));
    for (const option of count.options) if (!option.dataset.word) option.textContent = w("beats", option.value);
    count.value = learn.count_in === true ? "3" : learn.count_in || "";
    const grouping = !learn.bars ? w("byLine") : w(single ? "sectionOne" : "section", learn.bars);
    const cue = count.value ? w("summary", count.selectedOptions[0].text) : w("noCount");
    q(".brief").textContent = grouping + " · " + cue;
    q(".auto").checked = !!learn.auto_next; q(".auto").parentElement.title = w("autoHint");
    q(".steps-title").textContent = w("steps"); q(".flow-hint").textContent = w("flowHint");
    q(".lines-title").textContent = w("lines");
    renderSteps(); renderLines();
    if (!ready) {
      const message = el("div", "message", w(learn.status));
      message.setAttribute("role", "status");
      if (learn.status === "downloading") {
        const bar = el("progress");
        bar.max = 100;
        bar.setAttribute("aria-label", w("downloading"));
        message.append(el("span", "percent"), bar);
      } else if (learn.status === "download_failed") {
        const retry = el("button", "primary", w("retryDownload"));
        retry.onclick = () => post({ action: "retry" });
        message.append(retry);
      }
      sheetBox.replaceChildren(message);
    }
  }

  function renderSteps() {
    if (view.holding) return;  // rebuilding mid-drag would drop the slider or row being dragged
    const steps = view.learn.steps || [];
    let dragged = -1;
    q(".steps").replaceChildren(...steps.map((step, k) => {
      const li = el("li", (step.on ? "" : "off") + (step.id === view.learn.step ? " now" : ""));
      li.draggable = true;
      const toggle = el("button", "", step.on ? "✓" : " ");
      toggle.setAttribute("aria-pressed", String(step.on)); toggle.setAttribute("aria-label", w(STEP_WORD[step.type]));
      toggle.onclick = () => setSteps(steps.map(s => s === step ? { ...s, on: !s.on } : s));
      const running = step.id === view.learn.step;
      li.append(el("span", "grip", "⠿"), el("span", "order", running ? "▶" : `${k + 1}`), toggle, el("span", "name", w(STEP_WORD[step.type])));
      const limits = LIMITS[step.type], tools = el("span", "tools");
      if (SLIDERS[step.type]) {
        const [max, fallback, label, shortLabel] = SLIDERS[step.type], slider = el("input", "volume");
        Object.assign(slider, { type: "range", min: 0, max, step: 10, value: step.value ?? fallback, title: w(label) });
        slider.onpointerdown = () => { li.draggable = false; view.holding = true; };  // dragging the thumb must not move the row
        slider.onchange = () => setSteps(steps.map(s => s === step ? { ...s, value: Number(slider.value) } : s));
        slider.setAttribute("aria-label", w(label));
        tools.append(el("small", "slider-label", w(shortLabel)), slider, el("span", "value", `${step.value ?? fallback}%`));
      } else if (limits) {
        const [min, max, delta, unit] = limits;
        const change = sign => setSteps(steps.map(s => s === step ? { ...s, value: Math.min(max, Math.max(min, s.value + sign * delta)) } : s));
        const minus = el("button", "", "−"), plus = el("button", "", "+");
        minus.setAttribute("aria-label", w("less")); plus.setAttribute("aria-label", w("more"));
        minus.onclick = () => change(-1); plus.onclick = () => change(1);
        tools.append(minus, el("span", "value", `${step.value}${w(unit)}`), plus);
      }
      const remove = el("button", "x", "✕");
      remove.setAttribute("aria-label", w("remove"));
      remove.onclick = () => setSteps(steps.filter(s => s !== step));
      tools.append(remove);
      li.append(tools);
      li.ondragstart = event => { dragged = k; view.holding = true; li.classList.add("drag"); event.dataTransfer.effectAllowed = "move"; };
      li.ondragend = () => { li.classList.remove("drag"); release(); };
      li.ondragover = event => event.preventDefault();
      li.ondrop = event => {
        event.preventDefault();
        if (dragged < 0 || dragged === k) return;
        const next = steps.slice(); const [moved] = next.splice(dragged, 1); next.splice(k, 0, moved); setSteps(next);
      };
      return li;
    }));
    // A dashed last row opens a menu of step types to append; a full flow takes no more.
    const full = steps.length >= MAX_STEPS;
    const add = el("li", "add-row"), open = el("button", "add-open", full ? w("stepsFull", MAX_STEPS) : w("addStep")), menu = el("div", "add-menu");
    if (full) { view.addOpen = false; open.disabled = true; }
    menu.hidden = !view.addOpen;  // stays open while the steps re-render as the run moves on
    menu.append(...Object.keys(STEP_WORD).map(type => {
      const item = el("button", "", w(STEP_WORD[type]));
      item.onclick = () => { view.addOpen = false; menu.hidden = true; setSteps([...steps, { type, on: true, ...(LIMITS[type] ? { value: { wait: 1, score: 2, retry: 60 }[type] } : SLIDERS[type] ? { value: SLIDERS[type][1] } : {}) }]); };
      return item;
    }));
    open.onclick = () => { view.addOpen = !view.addOpen; menu.hidden = !view.addOpen; };
    add.append(open, menu);
    q(".steps").append(add);
  }

  function renderLines() {
    const lines = S.state.notes?.lines || [];
    q(".lines").replaceChildren(...lines.map((line, i) => {
      const li = el("li", i === view.learn.line ? "sel" : "");
      const score = view.learn.scores?.[i];
      const label = el("span", "", line.text);
      if (view.learn.bars) {
        const first = line.measure || 1;
        const range = first < line.last_measure ? w("range", first, line.last_measure) : w("measure", first);
        label.prepend(el("small", "", line.measure ? range : w("pickup") + " · " + range));
      }
      li.append(label, el("span", "s", score === undefined ? "" : String(score)));
      if (score !== undefined) li.lastChild.style.color = score >= 80 ? "var(--good)" : score >= 50 ? "var(--warn)" : "var(--bad)";
      li.onclick = () => post({ action: "select", line: i });
      li.tabIndex = 0; li.setAttribute("role", "button");
      li.onkeydown = event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); li.onclick(); } };
      return li;
    }));
    if (!settings.open && view.scrolledLine !== view.learn.line) { view.scrolledLine = view.learn.line; q(".lines .sel")?.scrollIntoView({ block: "nearest" }); }
  }

  // A tied piece or dash lights at its sheet time, never before its note is sung.
  const pieceAt = (t, index) => Math.max(t, S.state.notes?.notes[index]?.t0 ?? t);

  // Numbered notation of one sheet line; each note keeps its note index for lighting and results.
  function staffNode(entry) {
    const staff = el("div", "staff");
    let group = null;
    for (const item of entry.items) {
      if (item.type === "bar") { staff.append(el("div", "bl")); group = null; continue; }
      if (!staff.childElementCount && entry.measure) staff.append(el("span", "mno", String(entry.measure)));
      const beat = Math.floor(item.on + 1e-6), beamed = (item.ul || 0) > 0;
      const cells = [item, ...Array.from({ length: item.dash || 0 }, () => ({ type: "dash" }))];
      cells.forEach((cell, k) => {
        const node = el("div", "it" + (cell.type === "rest" ? " rest" : "") + ((k === 0 && beamed && group === beat) ? "" : " g"));
        node.innerHTML = `<span class="o up"></span><span class="num"></span><span class="ul"></span><span class="o dn"></span><span class="ly"></span><span class="wd"></span>`;
        const num = cell.type === "dash" ? "–" : cell.type === "rest" ? "0" : cell.num;
        const n = node.querySelector(".num");
        if (cell.acc) n.append(el("small", "", cell.acc));
        n.append(num);
        if (k === 0 && cell.dot) n.append(el("b", "", "·"));
        if (cell.oct > 0) node.querySelector(".up").textContent = "•".repeat(Math.min(2, cell.oct));
        if (cell.oct < 0) node.querySelector(".dn").textContent = "•".repeat(Math.min(2, -cell.oct));
        for (let u = 0; u < (k === 0 ? cell.ul || 0 : 0); u++) node.querySelector(".ul").append(el("i"));
        if (cell.type === "rest") node.dataset.t = cell.t;
        if (k > 0 && item.dash_t) { node.dataset.t = pieceAt(item.dash_t[k - 1], item.note); node.dataset.of = item.note ?? ""; }
        if (k === 0 && cell.type === "note") {
          node.dataset.note = cell.note;
          if (cell.slur) node.dataset.slur = cell.lyric ? "start" : "cont";
          if (cell.tie || cell.note === null) node.dataset.t = pieceAt(cell.t, cell.note);
          const lyric = node.querySelector(".ly");
          lyric.textContent = (cell.lyric || "") + (cell.hyphen ? "-" : "");
          const note = S.state.notes?.notes[cell.note];
          lyric.dataset.t = note?.t0 ?? cell.t;
          if (cell.word) node.querySelector(".wd").textContent = cell.word;
        }
        staff.append(node);
      });
      group = beamed ? beat : null;
    }
    return staff;
  }

  // A compound line (6/8, 12/8) counts dotted-quarter beats of three eighths.
  const meterOf = entry => entry.compound ? `${entry.meter * 3}/8` : `${entry.meter}/4`;
  function sheetHead(entry) {
    const head = el("div", "sheet-head");
    // The staff shows key and meter in its signatures; numbered notation writes them out. A change is highlighted.
    if (view.notation !== "staff") {
      head.append(el("span", entry.key_change ? "changed" : "", w("key", entry.key)),
                  el("span", entry.meter_change ? "changed" : "", meterOf(entry)));
    }
    head.append(el("span", "", `${entry.compound ? "♩." : "♩"} = ${Math.round(view.sheet.tempo)}`));
    if (view.notation === "staff" && entry.measure) head.append(el("span", "", w("measure", entry.measure)));
    return head;
  }

  // Preserve a written pickup rest or complete the fractional beat before an offbeat note.
  function withCountIn(entry, beats, downs) {
    const first = entry?.items.find(it => it.type !== "bar");
    if (!first || !beats?.length) return entry;
    const pickup = first.type === "rest";
    const prefix = pickup ? beats.slice(0, -1) : beats;
    const start = pickup ? beats.at(-1) : first.t;
    const fraction = pickup ? 0 : first.on - Math.floor(first.on);
    const items = [];
    let measure = entry.measure;
    prefix.forEach((t, k) => {
      const end = prefix[k + 1] ?? start;
      const dur = k === prefix.length - 1 && fraction ? fraction : 1;
      const quarters = dur * (entry.compound ? 1.5 : 1);
      const ul = quarters < 0.375 ? 2 : quarters < 0.875 ? 1 : 0;
      const dot = quarters >= 1.25 || (quarters >= 0.625 && quarters < 0.875);
      const on = first.on - (prefix.length - 1 - k) - (fraction || 1);
      items.push({ type: "rest", on, dur, ul, dot, t, t_end: end });
      if (downs.includes(end)) {
        items.push({ type: "bar" });
        if (measure) measure--;
      }
    });
    const original = pickup ? entry.items.map(it => it === first ? { ...it, t: start } : it) : entry.items;
    return { ...entry, measure, items: items.concat(original) };
  }

  function renderSheet() {
    const learn = view.learn;
    if (!learn || learn.status !== "ready" || !view.sheet) return;
    view.line = learn.line; view.transpose = S.state.scoring?.transpose || 0; view.staffNotes = []; view.staffExtras = [];
    const line = view.sheet.lines[learn.line];
    const parts = line?.parts || (line ? [line] : []);
    const nodes = [], staves = [];
    view.rows = [];
    view.entrance = parts[0]?.items.find(it => it.type === "note")?.t ?? S.state.notes?.lines?.[learn.line]?.start;
    for (const [index, part] of parts.entries()) {
      const keyed = inKey(part, view.transpose);
      const entry = index === 0 ? withCountIn(keyed, learn.count_beats, view.sheet.downbeats || []) : keyed;
      const staff = view.notation === "staff" && window.ABCJS;
      const node = staff ? el("div", "abc") : staffNode(entry);
      if (staff) staves.push([node, entry]);
      if (!nodes.length || entry.key_change || entry.meter_change) nodes.push(sheetHead(entry));
      nodes.push(node);
      view.rows.push({ node, t: entry.items[0]?.t });
    }
    sheetBox.replaceChildren(...nodes);
    sheetBox.scrollTop = 0;
    view.activeRow = null;
    for (const [node, entry] of staves) view.staffNotes.push(...renderStaff(node, entry, 1.5));
    if (!staves.length) requestAnimationFrame(drawSlurs);
  }

  // A sheet line in the player's key, as the melody step plays it: the key and the staff pitches move with the
  // transposition; the numbers are degrees of the key and stay.
  function inKey(entry, transpose) {
    const tonic = entry ? NAMES.indexOf(entry.key) : -1;
    if (!transpose || tonic < 0) return entry;
    return { ...entry, key: NAMES[mod12(tonic + transpose)],
             items: entry.items.map(item => item.type === "note" ? { ...item, semi: item.semi + transpose } : item) };
  }

  // A slur spans every note sung on one syllable; ties use the same arc.
  function drawSlurs() {
    for (const staff of sheetBox.querySelectorAll(".staff")) {
      staff.querySelector(".slurs")?.remove();
      const box = staff.getBoundingClientRect();
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"); svg.classList.add("slurs");
      const notes = [...staff.querySelectorAll(".it[data-note]")];
      for (let k = 0; k < notes.length; k++) {
        if (notes[k].dataset.slur !== "start") continue;
        let end = k; while (notes[end + 1]?.dataset.slur === "cont") end++;
        if (end === k) continue;
        const group = notes.slice(k, end + 1);
        const nums = group.map(n => n.querySelector(".num").getBoundingClientRect());
        // Leave the arc open at each line break, even when only one note wraps.
        for (let first = 0, last; first < group.length; first = last + 1) {
          last = first;
          while (last + 1 < group.length && Math.abs(nums[last + 1].top - nums[first].top) <= 4) last++;
          const row = group.slice(first, last + 1);
          let top = nums[first].top;
          for (const n of row) { const up = n.querySelector(".up"); if (up.textContent) top = Math.min(top, up.getBoundingClientRect().top); }
          const left = first > 0, right = last < group.length - 1;
          const x0 = nums[first].left - box.left + (left ? -10 : 2);
          const x1 = nums[last].right - box.left + (right ? 10 : -2);
          const y = top - box.top - 4, lift = Math.min(14, 6 + (x1 - x0) / 12);
          const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
          const control = y - lift * (left !== right ? 1 : 2);
          path.setAttribute("d", `M ${x0} ${left ? y - lift : y} Q ${(x0 + x1) / 2} ${control} ${x1} ${right ? y - lift : y}`);
          path.dataset.notes = row.map(n => n.dataset.note).join(",");
          svg.append(path);
        }
        k = end;
      }
      staff.append(svg);
    }
  }
  let resizing = 0;
  addEventListener("resize", () => { clearTimeout(resizing); resizing = setTimeout(() => { if (!root.hidden) renderSheet(); }, 150); });
  // A slider or row drag ends after its own change or drop handler has run; then the step list may be rebuilt.
  function release() { setTimeout(() => { if (view.holding) { view.holding = false; if (view.learn) renderSteps(); } }); }
  addEventListener("pointerup", release);

  // Staff notation: the sheet line as ABC (sixteenth unit), laid out by abcjs.
  const NAMES = ["C", "D♭", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"], LETTERS = "CDEFGAB", NATURAL = [0, 2, 4, 5, 7, 9, 11];
  const ABC_KEYS = { "D♭": "Db", "E♭": "Eb", "F♯": "F#", "A♭": "Ab", "B♭": "Bb" }, LENGTHS = [1, 2, 3, 4, 6, 8, 12, 16];
  const mod12 = n => ((n % 12) + 12) % 12;
  function keySignature(name) {
    const tonicPc = NAMES.indexOf(name), tonicLetter = LETTERS.indexOf(name[0]), alter = {};
    for (let d = 0; d < 7; d++) {
      const letter = LETTERS[(tonicLetter + d) % 7];
      alter[letter] = mod12(tonicPc + NATURAL[d] - NATURAL[LETTERS.indexOf(letter)] + 6) - 6;
    }
    return { tonicLetter, alter };
  }
  function abcLength(beats) {
    const n = Math.max(1, Math.round(beats * 4));
    const best = LENGTHS.reduce((a, b) => Math.abs(b - n) < Math.abs(a - n) ? b : a);
    return best === 1 ? "" : String(best);
  }
  // A note is at most a whole (four beats): a longer piece is written as whole parts and the rest, tied for a note.
  function abcLengths(beats) {
    const parts = [];
    for (let n = Math.max(1, Math.round(beats * 4)); n > 0; n -= 16) parts.push(abcLength(Math.min(16, n) / 4));
    return parts;
  }
  // When the k-th part of a piece starts.
  const partAt = (item, k) => k && item.t_end !== undefined ? item.t + (item.t_end - item.t) * 4 * k / item.dur : item.t;
  // A low (male) melody is written an octave up under a treble-8 clef, as vocal scores do. The staff draws the
  // pitches in the player's key, so the choice follows the transposition.
  function staffShift() {
    if (view.sheet.staffMedian === undefined) {
      const semis = view.sheet.lines.flatMap(e => e.parts || [e]).flatMap(e => e.items.filter(it => it.type === "note").map(it => it.semi)).sort((a, b) => a - b);
      view.sheet.staffMedian = semis.length ? semis[semis.length >> 1] : null;
    }
    return view.sheet.staffMedian !== null && view.sheet.staffMedian + (view.transpose || 0) < 62 ? 12 : 0;
  }
  // The line's measures as ABC pieces (notes, lyrics, written words), so they can be laid out over several rows.
  function abcLine(entry) {
    const sig = keySignature(entry.key), order = [], shift = staffShift(), measures = [];
    let body = "", words = [], written = [], held = {}, beat = null;
    const gap = item => { const b = Math.floor(item.on + 1e-6), joined = beat === b && item.dur < 1; beat = item.dur < 1 ? b : null; return joined ? "" : " "; };
    // A compound beat is a dotted quarter: durations are written in quarters, the beats abcLength counts.
    const items = entry.compound ? entry.items.map(it => ({ ...it, dur: it.dur * 1.5 })) : entry.items;
    const notes = items.filter(it => it.type === "note");
    for (const item of items) {
      if (item.type === "bar") {
        body += " | "; held = {}; beat = null;
        if (words.length) { measures.push({ body, words, written }); body = ""; words = []; written = []; }
        continue;
      }
      if (item.type === "rest") {
        const parts = abcLengths(item.dur);
        body += gap(item) + parts.map(length => "z" + length).join(" ");
        parts.forEach((_, k) => order.push({ rest: partAt(item, k) }));
        continue;
      }
      const midi = item.semi + shift;
      const letter = LETTERS[(sig.tonicLetter + Number(item.num) - 1) % 7], nat = NATURAL[LETTERS.indexOf(letter)];
      const total = mod12(midi - nat + 6) - 6, octave = Math.floor((midi - total) / 12) - 1, slot = letter + octave;
      const current = slot in held ? held[slot] : sig.alter[letter];
      const acc = total === current ? "" : total === 0 ? "=" : total > 0 ? "^".repeat(total) : "_".repeat(-total);
      held[slot] = total;  // an accidental lasts to the end of the measure
      let pitch = octave >= 5 ? letter.toLowerCase() : letter;
      if (octave > 5) pitch += "'".repeat(octave - 5);
      if (octave < 4) pitch += ",".repeat(4 - octave);
      const k = notes.indexOf(item), nextNote = notes[k + 1];
      const open = item.slur && item.lyric ? "(" : "", close = item.slur && !(nextNote && nextNote.slur && !nextNote.lyric) ? ")" : "";
      const parts = abcLengths(item.dur);
      body += gap(item) + open + acc + parts.map(length => pitch + length).join("-") + close;
      const clean = text => text.replace(/[-_*~|\\]/g, "").replace(/\s+/g, "~");
      words.push(item.lyric ? clean(item.lyric) + (item.hyphen ? "-" : " ") : "_ ");
      written.push(item.word ? clean(item.word) + " " : "* ");
      order.push({ note: item.note, ...(item.tie || item.note === null ? { t: pieceAt(item.t, item.note) } : {}) });
      for (let k = 1; k < parts.length; k++) {  // a tied part holds the syllable and lights when playback reaches it
        words.push("_ "); written.push("* ");
        order.push({ note: item.note, t: pieceAt(partAt(item, k), item.note) });
      }
    }
    if (words.length || body.trim()) measures.push({ body, words, written });
    const head = `X:1\nM:${meterOf(entry)}\nL:1/16\nK:${ABC_KEYS[entry.key] || entry.key}${shift ? " clef=treble-8" : ""}\n`;
    const hasWords = measures.some(m => m.written.some(x => x !== "* "));
    // Rows of whole measures with about the same number of notes each.
    const abc = rows => {
      const total = measures.reduce((n, m) => n + m.words.length, 0);
      let text = head, row = { body: "", words: [], written: [] }, count = 0, cut = 1;
      measures.forEach((m, k) => {
        row.body += m.body; row.words.push(...m.words); row.written.push(...m.written); count += m.words.length;
        // A row ends at its share of the notes, or when the measures left are only enough for the rows left.
        if (k === measures.length - 1 || (cut < rows && (count >= total * cut / rows || measures.length - 1 - k <= rows - cut))) {
          text += `${row.body}\nw: ${row.words.join("")}\n` + (hasWords ? `w: ${row.written.join("")}\n` : "");
          row = { body: "", words: [], written: [] }; cut++;
        }
      });
      return text;
    };
    return { abc, order, measures: measures.length };
  }
  function renderStaff(target, entry, scale) {
    const { abc, order, measures } = abcLine(entry);
    // staffwidth is in screen pixels; minPadding keeps neighbouring lyrics apart, so a crowded row grows past it.
    const width = Math.max(200, target.clientWidth - 4);
    let tune, drawn = Infinity;
    const draw = (rows, size) => {
      [tune] = window.ABCJS.renderAbc(target, abc(rows), { scale: size, staffwidth: width, minPadding: 10, foregroundColor: "#e6e0ff",
                                                           paddingleft: 0, paddingright: 0, add_classes: true });
      const left = target.getBoundingClientRect().left;  // the drawn staff lines, not the svg's own box
      drawn = Math.max(0, ...[...target.querySelectorAll(".abcjs-staff")].map(n => n.getBoundingClientRect().right - left));
    };
    for (let rows = 1; rows <= Math.max(1, measures) && drawn > width + 1; rows++) draw(rows, scale);
    // One measure a row is still too wide: draw smaller (abcjs clips what still overflows).
    for (let size = scale, tries = 0; drawn > width + 1 && tries < 3 && size > 0.6; tries++) {
      size = Math.max(0.6, 0.98 * size * width / drawn);
      draw(Math.max(1, measures), size);
    }
    const elements = [];
    for (const line of tune.lines) for (const staff of line.staff || []) for (const voice of staff.voices) for (const item of voice) if (item.el_type === "note") elements.push(item);
    // abcjs keeps notes and rests in written order, so they pair with the sheet items one by one.
    const paired = elements.map((item, k) => ({ ...(order[k] || {}), nodes: item.abselem ? item.abselem.elemset : [] }));
    // Beams, slurs and ties are drawn apart from their notes; pair each with the noteheads under it in its row.
    const row = node => node?.getAttribute?.("class")?.match(/abcjs-l(\d+)/)?.[1];
    const heads = paired.filter(x => x.note !== undefined).map(x => {
      const head = x.nodes[0]?.querySelector?.(".abcjs-notehead") || x.nodes[0];
      const box = head ? head.getBoundingClientRect() : { left: 0, right: 0 };
      return { note: x.note, t: x.t, x: (box.left + box.right) / 2, row: row(x.nodes[0]) };
    });
    const extras = [...target.querySelectorAll(".abcjs-beam-elem, [class*='abcjs-slur'], [class*='abcjs-tie']")].map(node => {
      const box = node.getBoundingClientRect();
      return { node, heads: heads.filter(h => h.row === row(node) && h.x >= box.left - 4 && h.x <= box.right + 4) };
    }).filter(x => x.heads.length);
    view.staffExtras.push(...extras);
    return paired;
  }

  // Lighting: notes as playback reaches them; after singing, the line's notes take their result colours.
  function results() {
    return (view.learn?.phase ? null : view.learn?.line_notes) || {};
  }
  const tone = r => r >= 0.7 ? "good" : r >= 0.4 ? "warn" : "bad";
  const colour = { on: "#ffd34d", good: "#5fe0a0", warn: "#ffb648", bad: "#ff6b7f", off: "#e6e0ff" };

  function light(t, playing) {
    const notes = S.state.notes?.notes || [], done = results(), review = !playing && Object.keys(done).length > 0;
    const state = index => review && done[index] ? tone(done[index].hit) : playing && notes[index] && t >= notes[index].t0 ? "on" : "";
    for (const node of sheetBox.querySelectorAll(".staff .it")) {
      let mark = "";
      if (node.dataset.note !== undefined) {
        mark = node.dataset.t !== undefined && !review ? (playing && t >= Number(node.dataset.t) ? "on" : "") : state(node.dataset.note);
        const result = done[node.dataset.note];
        let arrow = node.querySelector(".arrow");
        const hint = review && result && result.dev !== null && result.hit < 0.5 && Math.abs(result.dev) > 0.5 ? (result.dev < 0 ? "↑" : "↓") : "";
        if (hint && !arrow) { arrow = el("span", "arrow"); node.querySelector(".num").append(arrow); }
        if (arrow) arrow.textContent = hint;
      } else if (node.dataset.t !== undefined) {
        mark = review && node.dataset.of ? state(node.dataset.of) : playing && t >= Number(node.dataset.t) ? "on" : "";
      }
      node.classList.remove("on", "good", "warn", "bad");
      if (mark) node.classList.add(mark);
    }
    for (const lyric of sheetBox.querySelectorAll(".staff .ly[data-t]")) lyric.classList.toggle("on", playing && t >= Number(lyric.dataset.t));
    for (const path of sheetBox.querySelectorAll(".staff .slurs path")) {
      const marks = path.dataset.notes.split(",").map(state).filter(Boolean);
      path.style.stroke = colour[marks[0] || "off"];
    }
    for (const item of view.staffNotes) {
      if (item.note === undefined && item.rest === undefined) continue;
      const mark = item.note !== undefined ? (item.t !== undefined && !review ? (playing && t >= item.t ? "on" : "") : state(item.note))
        : playing && t >= item.rest ? "on" : "";
      for (const node of item.nodes) node.style.fill = colour[mark || "off"];
    }
    // A beam, slur or tie lights with its first note; after singing it takes its first judged note's result.
    for (const extra of view.staffExtras || []) {
      const marks = extra.heads.map(h => h.t !== undefined && !review ? (playing && t >= h.t ? "on" : "") : state(h.note)).filter(Boolean);
      const fill = colour[marks[0] || "off"];
      extra.node.style.fill = fill;
      if (extra.node.getAttribute("stroke") && extra.node.getAttribute("stroke") !== "none") extra.node.style.stroke = fill;
    }
  }

  function renderVerdict() {
    const learn = view.learn, box = q(".verdict-box");
    const key = JSON.stringify([learn?.line, learn?.scores?.[learn?.line], learn?.phase, learn?.line_notes]);
    if (key === view.verdictKey) return;
    view.verdictKey = key;
    const score = learn?.scores?.[learn.line];
    if (!learn || learn.status !== "ready" || score === undefined || learn.phase) { box.replaceChildren(); return; }
    const notes = Object.values(learn.line_notes || {});
    const low = notes.filter(p => p.dev !== null && p.hit < 0.5 && p.dev < -0.5).length;
    const high = notes.filter(p => p.dev !== null && p.hit < 0.5 && p.dev > 0.5).length;
    const silent = notes.filter(p => p.voiced < 0.5).length;
    const count = (key, n) => n === 1 && S.state.language === "en" ? w(key + "1") : w(key, n);
    const tips = [low && count("low", low), high && count("high", high), silent && count("silent", silent)].filter(Boolean);
    if (!tips.length && notes.length) tips.push(w("good"));  // praise needs per-note results
    const verdict = el("div", "verdict"), list = el("ul");
    verdict.append(el("b", "", w("pts", score)));
    for (const tip of tips) list.append(el("li", "", tip));
    if (tips.length) verdict.append(list);
    box.replaceChildren(verdict);
  }

  // Beat lights from the tracked beats: the beat number and one light per beat, the downbeat in gold.
  function beatState(t) {
    const beats = view.sheet?.beats, downs = view.sheet?.downbeats || [];
    if (!beats || beats.length < 2 || t < beats[0] || t > beats.at(-1)) return null;
    let lo = 0, hi = beats.length - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (beats[mid] <= t) lo = mid; else hi = mid; }
    const phase = (t - beats[lo]) / (beats[lo + 1] - beats[lo]);
    let d = -1; for (let k = 0; k < downs.length; k++) { if (downs[k] <= beats[lo] + 0.05) d = k; else break; }
    if (d < 0) return { index: lo, beat: 0, count: 4, phase };
    const first = beats.findIndex(x => Math.abs(x - downs[d]) < 0.05), next = d + 1 < downs.length ? beats.findIndex(x => Math.abs(x - downs[d + 1]) < 0.05) : -1;
    const count = next > first ? Math.min(7, next - first) : 4;
    return { index: lo, beat: Math.max(0, lo - first) % count, count, phase };
  }
  function countdown(t) {
    const beats = view.learn.count_beats;
    if (!beats?.length || t < beats[0] || t >= view.entrance) return null;
    const beat = beats.findLastIndex(x => x <= t);
    const end = beats[beat + 1] ?? view.entrance;
    return { beat, count: beats.length, phase: (t - beats[beat]) / (end - beats[beat]) };
  }
  function drawBeat(t, playing) {
    const canvas = q(".beat"), ratio = devicePixelRatio || 1, size = canvas.offsetWidth || 120;
    if (canvas.width !== size * ratio || canvas.height !== size * ratio) { canvas.width = size * ratio; canvas.height = size * ratio; }
    const g = canvas.getContext("2d"); g.setTransform(ratio * size / 120, 0, 0, ratio * size / 120, 0, 0); g.clearRect(0, 0, 120, 120);
    if (!playing || t === null || t < view.learn.count_beats?.[0]) return;
    const cue = countdown(t);
    const st = cue || (view.beat !== "off" && beatState(t));
    if (!st) return;
    g.fillStyle = "rgba(24,19,41,.88)"; g.beginPath(); g.roundRect(0, 0, 120, 120, 12); g.fill();
    const colour = st.beat === 0 ? "#ffd34d" : "#7fe7ff", pulse = 1 - st.phase;
    g.fillStyle = colour; g.globalAlpha = 0.55 + 0.45 * pulse; g.font = "bold 46px -apple-system, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
    g.fillText(String(cue ? st.count - st.beat : st.beat + 1), 60, 50); g.globalAlpha = 1; g.textBaseline = "alphabetic";
    const n = st.count, gap = Math.min(24, 104 / n), x0 = 60 - gap * (n - 1) / 2;
    for (let k = 0; k < n; k++) {
      g.fillStyle = k === st.beat ? colour : k === 0 ? "#5a4a2a" : "#3a3160";
      g.beginPath(); g.arc(x0 + gap * k, 98, k === st.beat ? 7 + 3 * pulse : 6, 0, 7); g.fill();
    }
  }

  // Metronome: a short tick on each tracked beat, higher on downbeats, routed to the system output.
  function audio() {
    if (!view.audio) { try { view.audio = new AudioContext(); } catch (e) { return null; } }
    if (view.audio.state === "suspended") view.audio.resume().catch(() => {});
    return view.audio;
  }
  const LOOKAHEAD = 0.25;
  function tickMetronome(t, playing) {
    if (!view.metronome || !playing || t === null || !view.sheet) { view.lastTick = -1; return; }
    // Consecutive steps can seek back to the same single click between two playing frames.
    if (t < view.tickTime - 0.3) view.lastTick = -1;
    view.tickTime = t;
    const cues = view.learn.count_beats || [];
    let next = cues.find(x => x >= t);
    // At the start of a song the first playing frame can arrive just after the first click.
    if (view.lastTick < cues[0] && t > cues[0] && t - cues[0] < 0.12) next = cues[0];
    if (next === undefined || t < cues[0]) {
      const beats = view.sheet.beats || [];
      let lo = 0, hi = beats.length;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (beats[mid] < t) lo = mid + 1; else hi = mid; }
      if (next === undefined || beats[lo] < next) next = beats[lo];
    }
    if (next === undefined || next - t > LOOKAHEAD || next === view.lastTick) return;
    view.lastTick = next;
    const delay = Math.max(0, next - t);
    if (!view.downs) view.downs = new Set((view.sheet.downbeats || []).map(x => x.toFixed(2)));
    const accent = view.downs.has(next.toFixed(2));
    const bridge = window.webkit?.messageHandlers?.stage;
    if (bridge) { bridge.postMessage({ tick: { delay, accent } }); return; }
    const context = audio();
    if (!context) return;
    const oscillator = context.createOscillator(), gain = context.createGain(), at = context.currentTime + delay;
    oscillator.frequency.value = accent ? 1600 : 1100;
    gain.gain.setValueAtTime(0.3, at); gain.gain.exponentialRampToValueAtTime(0.001, at + 0.05);
    oscillator.connect(gain); gain.connect(context.destination); oscillator.start(at); oscillator.stop(at + 0.06);
  }

  // Melody step: the line's notes as written on the sheet (beats, ties joined) on a piano, in the player's key,
  // scheduled like the metronome.
  function sheetNotes(line) {
    const out = [];
    let held = false;  // the last note runs on into this item
    const entry = view.sheet?.lines?.[line];
    const items = entry?.parts ? entry.parts.flatMap(part => part.items) : entry?.items || [];
    for (const it of items) {
      if (it.type === "bar") continue;
      const last = out[out.length - 1];
      // A tie, or a slurred note on the same syllable at the same pitch, holds the note on.
      if (it.type === "note" && it.t_end !== undefined && held && (it.tie || (it.slur && !it.lyric && it.semi === last.semi))) last.t1 = it.t_end;
      else if (it.type === "note" && it.t_end !== undefined) out.push({ t0: it.t, t1: it.t_end, semi: it.semi });
      held = it.type === "note" && it.t_end !== undefined;
    }
    return out;
  }
  function tickMelody(t, playing) {
    const learn = view.learn, bridge = window.webkit?.messageHandlers?.stage;
    if (learn?.phase !== "melody" || !playing || t === null || !view.sheet) {
      if (view.melody) {
        view.melody = null;
        if (bridge) bridge.postMessage({ silence: true });
        else for (const node of view.voices || []) try { node.stop(); } catch (e) {}
        view.voices = [];
      }
      return;
    }
    // Notes already sent are remembered per line and run; a new line or a jump back (the line again) starts afresh.
    if (!view.melody || view.melodyLine !== learn.line || t < view.melodyT - 0.3) view.melody = new Set();
    view.melodyLine = learn.line; view.melodyT = t;
    const shift = (S.state.notes?.tuning || 0) + (S.state.scoring?.transpose || 0);
    const volume = (learn.steps?.find(s => s.id === learn.step)?.value ?? 100) / 100;
    sheetNotes(learn.line).forEach((n, k) => {
      if (view.melody.has(k) || n.t0 - t > LOOKAHEAD || n.t1 - t < 0.05) return;
      view.melody.add(k);
      const delay = Math.max(0, n.t0 - t), duration = Math.min(8, n.t1 - Math.max(n.t0, t));
      const midi = n.semi + shift, hz = 440 * 2 ** ((midi - 69) / 12);
      if (duration < 0.02 || volume <= 0) return;
      if (bridge) { bridge.postMessage({ note: { delay, duration, midi, volume } }); return; }
      const context = audio();
      if (!context) return;
      const oscillator = context.createOscillator(), gain = context.createGain(), at = context.currentTime + delay;
      oscillator.type = "triangle"; oscillator.frequency.value = hz;
      gain.gain.setValueAtTime(0, at); gain.gain.linearRampToValueAtTime(0.18 * volume, at + 0.015);
      gain.gain.setValueAtTime(0.18 * volume, at + Math.max(0.015, duration - 0.06)); gain.gain.linearRampToValueAtTime(0, at + duration);
      oscillator.connect(gain); gain.connect(context.destination); oscillator.start(at); oscillator.stop(at + duration);
      (view.voices = view.voices || []).push(oscillator);
    });
  }

  S.onFrame.push(frame => {
    const learn = frame.learn;
    if (!learn) {
      if (view.learn) { ++operationRevision; operationError = false; }
      if (!root.hidden) { root.hidden = true; S.laneBox = null; view.learn = null; view.line = -1; view.signature = ""; }
      setInteractive(false);
      return;
    }
    root.hidden = false; setInteractive(true);
    if (view.learn && view.learn.item_id !== learn.item_id) { ++operationRevision; operationError = false; }
    if (learn.sheet) {
      view.sheet = learn.sheet; view.line = -1; view.scrolledLine = null; view.downs = null;
      view.melodyLine = -1;
    }
    if (view.learn?.count_beats?.length !== learn.count_beats?.length) view.line = -1;
    view.learn = learn;
    const signature = JSON.stringify([learn.status, learn.error, learn.sheet_id, learn.bars, learn.line, learn.running, learn.steps, learn.step, learn.note, learn.scores,
                                      learn.count_in, learn.preferred_bars, learn.auto_next, learn.microphones, S.state.language, !!S.state.notes]);
    if (signature !== view.signature) { view.signature = signature; renderControls(); }
    if (learn.status === "downloading" && learn.download_percent > 0) {
      const bar = sheetBox.querySelector("progress");
      if (bar.value !== learn.download_percent) {
        bar.value = learn.download_percent;
        sheetBox.querySelector(".percent").textContent = " " + learn.download_percent + "%";
      }
    }
    const moved = (S.state.scoring?.transpose || 0) !== view.transpose;  // the player's key changed
    if (learn.status === "ready" && (learn.line !== view.line || moved || !sheetBox.childElementCount)) renderSheet();
    renderVerdict();
  });

  function tick() {
    if (!root.hidden) {
      const lane = q(".lane-space").getBoundingClientRect();
      const cue = view.beat === "off" && !view.learn.count_beats?.length ? 0 : q(".beat").offsetWidth + 12;
      S.laneBox = { top: lane.top + 4, height: lane.height - 8, left: lane.left + 8, right: lane.right - 8 - cue };
      const t = S.now(), playing = S.clock.playing;
      if (playing && view.learn.bars && view.rows?.length) {
        const row = view.rows.findLast(r => r.t <= t) || view.rows[0];
        if (row !== view.activeRow) {
          view.activeRow = row;
          row.node.scrollIntoView({ block: "nearest" });
        }
      }
      light(t, playing); drawBeat(t, playing); tickMetronome(t, playing); tickMelody(t, playing);
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})();
