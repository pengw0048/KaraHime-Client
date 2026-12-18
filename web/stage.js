// Stage layer over the player video: the karaoke scoring lane, drawn on the controller's playback clock.
const canvas = document.getElementById("stage"), g = canvas.getContext("2d");
const PAST = 1.2, FUTURE = 4.8, FRAME = 0.016, POPUP_MS = 1800;
const MAX_PAGE_SECONDS = 12;
const TAIL_HOLD = 2.7, TRAIL_S = MAX_PAGE_SECONDS + TAIL_HOLD + 1;
const INTERLUDE = 3.2, LEAD_IN = 0.8;
const STREAK_S = 0.18, SPARK_S = 0.36, SPARK_INTERVAL_S = 1, FRAME_GAP = 0.05;
const HIT = { 1: "#ffd34d", 2: "#7fe7ff" }, VOICE = { 1: "#b8f6df80", 2: "#e6d6ff80" };
const TEXT = {
  zh: { preparing: "正在准备评分…", no_microphone: "启用麦克风后开始评分", unavailable: "这首歌暂时无法评分",
        retrying: "评分暂时无法准备，稍后自动重试",
        lines: "逐句得分", line: n => `第 ${n} 句`, metrics: ["音准", "旋律覆盖", "长音完成"] },
  en: { preparing: "Preparing scoring…", no_microphone: "Turn on a microphone to start scoring", unavailable: "This song can't be scored",
        retrying: "Scoring couldn't be prepared; retrying shortly",
        lines: "Score by line", line: n => `Line ${n}`, metrics: ["Pitch", "Coverage", "Long notes"] },
};
const clock = { t: null, at: 0, playing: false };
const state = { scoring: { status: "off" }, itemId: null, pageSeconds: null, notes: null, notesId: null, pages: [], trail: [], popup: null,
  streaks: new Map(), sparks: new Map(), language: "zh", summary: null, takes: 0 };
// Learn mode (learn.js) reads the clock and state, reacts to frames, and sets the box the lane is drawn in.
window.Stage = { state, clock, now, onFrame: [], laneBox: null, inset: 0,
  // The player window's title bar covers this many pixels at the top.
  setInset(pixels) { this.inset = pixels; document.documentElement.style.setProperty("--inset-top", `${pixels}px`); } };

function now() {
  if (clock.t === null) return null;
  return clock.playing ? clock.t + (performance.now() - clock.at) / 1000 : clock.t;
}

function pageDuration() {
  const { left, right } = laneBox(false);
  // A 1100 CSS-pixel lane uses 10 seconds. Step by one second per 250 CSS pixels.
  return Math.max(8, Math.min(MAX_PAGE_SECONDS, Math.round(10 + (right - left - 1100) / 250)));
}

function makePages(notes, lines, seconds) {
  if (!notes.length) return [];
  const context = seconds / 6;
  const pages = [];
  let start = Math.max(0, notes[0].t0 - LEAD_IN), groupStart = start, noteEnd = notes[0].t1;
  function pack(nextStart = null) {
    const end = noteEnd;
    for (;;) {
      const history = Math.max(groupStart, start - context);
      const windowEnd = history + seconds;
      if (end <= windowEnd) {
        // Keep the window open whenever it can already show the next entrance.
        if (nextStart !== null && nextStart < windowEnd) return;
        pages.push({ start, end, history, preview: end, visibleEnd: nextStart === null ? end : windowEnd,
                     holdUntil: noteEnd + TAIL_HOLD });
        if (nextStart !== null) start = groupStart = nextStart - LEAD_IN;
        return;
      }
      // Keep one sixth of the window for the melody after the next page break.
      const boundary = windowEnd - context;
      pages.push({ start, end: boundary, history, preview: windowEnd, visibleEnd: windowEnd });
      start = boundary;
    }
  }
  // Ignore lyric line breaks. Use gaps in the melody to find where the lane can go away.
  for (const note of notes.slice(1)) {
    if (note.t0 - noteEnd >= INTERLUDE) pack(note.t0);
    noteEnd = Math.max(noteEnd, note.t1);
  }
  pack();

  // Precompute each window, including the melody immediately before and after the page.
  const lineStarts = lines.slice(1).map(line => line.start).sort((a, b) => a - b);
  let nextNote = 0, nextLine = 0, visible = [];
  for (const page of pages) {
    visible = visible.filter(note => note.t1 > page.history);
    while (nextNote < notes.length && notes[nextNote].t0 < page.preview) {
      const note = notes[nextNote++];
      if (note.t1 > page.history) visible.push(note);
    }
    page.notes = visible;
    page.range = visible.reduce(([lo, hi], note) => [Math.min(lo, note.semi), Math.max(hi, note.semi)], [Infinity, -Infinity]);
    // Mark lyric changes independently of the melody's page boundaries.
    while (nextLine < lineStarts.length && lineStarts[nextLine] <= page.start) nextLine++;
    const firstLine = nextLine;
    while (nextLine < lineStarts.length && lineStarts[nextLine] < page.end) nextLine++;
    page.lineStarts = lineStarts.slice(firstLine, nextLine);
  }
  return pages;
}

function staticPageAt(t) {
  let low = 0, high = state.pages.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    if (state.pages[middle].end <= t) low = middle + 1;
    else high = middle;
  }
  const page = state.pages[low];
  if (page && page.start <= t) return page;
  // Keep the completed section and its judgments visible during the brief pause before the next lead-in.
  const previous = state.pages[low - 1];
  return previous && t < previous.holdUntil ? previous : null;
}

function clearTrail() {
  state.trail = [];
  state.streaks.clear();
  state.sparks.clear();
}

function addTrail([channel, t, midi, hit, note]) {
  state.trail.push({ channel, t, midi, hit, note });
  if (!hit || note == null) {
    state.streaks.delete(channel);
    return;
  }
  const streak = state.streaks.get(channel);
  if (!streak || streak.note !== note || t - streak.last > FRAME_GAP) {
    state.streaks.set(channel, { note, nextSpark: t + STREAK_S, last: t });
    return;
  }
  if (t >= streak.nextSpark) {
    state.sparks.set(channel, { t, note });
    streak.nextSpark += SPARK_INTERVAL_S;
  }
  streak.last = t;
}

function receive(frame) {
  const sampled = frame.t === null ? null : frame.t + (frame.playing ? frame.age || 0 : 0);
  const estimate = now();
  const pausing = clock.playing && !frame.playing;
  // Small differences come from message timing; jumps (seeks, pauses) reset the local clock.
  if (sampled === null || estimate === null || !frame.playing || !clock.playing || Math.abs(sampled - estimate) > 0.15) {
    Object.assign(clock, { t: sampled, at: performance.now(), playing: frame.playing });
  }
  const scoring = frame.scoring || { status: "off" };
  state.scoring = scoring;
  state.summary = frame.summary ? { ...frame.summary, at: performance.now() } : null;
  const changedItem = frame.item_id !== undefined && frame.item_id !== state.itemId;
  if (changedItem) {
    state.itemId = frame.item_id;
    // Notes can be reissued when scoring is toggled or the lyric source changes.
    state.pageSeconds = state.itemId === null ? null : pageDuration();
  }
  if (!pausing && sampled !== null && estimate !== null && sampled < estimate - 0.15) {
    // A clock step back drops only frames after it; a real seek back clears the lane with a new take.
    state.trail = state.trail.filter(f => f.t < sampled);
    state.streaks.clear();
    for (const [channel, spark] of state.sparks) if (spark.t >= sampled) state.sparks.delete(channel);
  }
  // Consecutive queue items can share the same notes payload.
  const notes = scoring.notes || (changedItem && scoring.notes_id === state.notesId && state.notes);
  if (notes) {
    state.notes = notes;
    state.notesId = scoring.notes_id;
    state.pageSeconds ??= pageDuration();
    state.pages = makePages(notes.notes, notes.lines || [], state.pageSeconds);
    state.popup = null;
    clearTrail();
  }
  if (!scoring.notes_id && state.notes) {
    state.notes = null;
    state.notesId = null;
    state.pages = [];
    state.popup = null;
    clearTrail();
  }
  if ((scoring.takes || 0) !== state.takes) {
    state.takes = scoring.takes || 0;
    state.popup = null;
    clearTrail();
  }
  for (const row of scoring.trail || []) addTrail(row);
  const latest = scoring.results?.at(-1);
  if (latest) state.popup = { ...latest, at: performance.now() };
  const t = now();
  if (t !== null) state.trail = state.trail.filter(f => f.t > t - TRAIL_S && f.t < t + 1);
  for (const hook of window.Stage.onFrame) hook(frame);
  // A hidden WebView can suspend animation frames until the native overlay has bounds.
  if (window.Stage.reportBounds && (document.hidden || !drawn)) paintStage();
}

function connect() {
  try { window.webkit.messageHandlers.stage.postMessage({ ready: true }); } catch (e) {}
  const socket = new WebSocket(`ws://${location.host}/api/stage/ws`);
  socket.onmessage = event => receive(JSON.parse(event.data));
  socket.onclose = () => {
    state.popup = null;
    receive({ t: null, playing: false });
    setTimeout(connect, 1000);
  };
}

async function loadLanguage() {
  try { state.language = (await (await fetch("/api/app-preferences")).json()).language === "en" ? "en" : "zh"; } catch (e) {}
}

function resize() {
  const ratio = devicePixelRatio || 1;
  canvas.width = innerWidth * ratio; canvas.height = innerHeight * ratio;
  g.setTransform(ratio, 0, 0, ratio, 0, 0);
}

function rounded(x, y, w, h, r) {
  r = Math.min(r, w / 2, h / 2);
  g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r);
  g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath();
}

function line(x0, y0, x1, y1) {
  g.beginPath();
  g.moveTo(x0, y0);
  g.lineTo(x1, y1);
  g.stroke();
}

function sparkle(x, y, size) {
  g.beginPath();
  g.moveTo(x, y - size);
  g.quadraticCurveTo(x + size * 0.12, y - size * 0.12, x + size, y);
  g.quadraticCurveTo(x + size * 0.12, y + size * 0.12, x, y + size);
  g.quadraticCurveTo(x - size * 0.12, y + size * 0.12, x - size, y);
  g.quadraticCurveTo(x - size * 0.12, y - size * 0.12, x, y - size);
  g.fill();
}

function drawLaneTrail(channel, t, page, history, x, y, offset, noteH) {
  const notes = state.notes.notes;
  const frames = state.trail.filter(f => f.channel === channel && f.midi !== null
    && f.t >= history - FRAME / 2 && f.t <= t + FRAME / 2);
  const color = HIT[channel] || HIT[1];

  g.lineCap = "butt";
  g.lineWidth = noteH * 0.63;
  g.strokeStyle = color;
  g.shadowColor = color;
  g.shadowBlur = 8;
  g.beginPath();
  for (const f of frames) {
    if (!f.hit || f.note == null) continue;
    const note = notes[f.note], center = y(note.semi + offset);
    const from = Math.max(history, note.t0, f.t - FRAME / 2);
    const to = Math.min(page.end, note.t1, f.t + FRAME / 2);
    if (to <= from) continue;
    g.moveTo(x(from), center);
    g.lineTo(x(to), center);
  }
  g.stroke();

  g.shadowBlur = 0;
  g.strokeStyle = VOICE[channel] || VOICE[1];
  g.lineWidth = 1.4;
  g.beginPath();
  let previous = null;
  for (const f of frames) {
    const fx = x(f.t), fy = y(f.midi);
    if (!previous || f.t - previous.t > FRAME_GAP) {
      g.moveTo(fx - 0.5, fy);
    }
    g.lineTo(fx, fy);
    previous = f;
  }
  g.stroke();

  const spark = state.sparks.get(channel), age = spark ? t - spark.t : -1;
  if (age >= 0 && age < SPARK_S && spark.t >= page.start && spark.t < page.end) {
    const at = x(spark.t);
    const pitchY = y(notes[spark.note].semi + offset);
    g.globalAlpha = 1 - age / SPARK_S;
    g.fillStyle = color;
    g.shadowColor = color;
    g.shadowBlur = 13;
    sparkle(at, pitchY - noteH, 9);
    g.shadowBlur = 0;
    g.globalAlpha = 1;
  }
}

function drawLane(t, page, scrolling) {
  const notes = state.notes, scoring = state.scoring, offset = (notes.tuning || 0) + (scoring.transpose || 0);
  const visible = scrolling ? notes.notes.filter(n => n.t1 > page.start && n.t0 < page.preview) : page.notes;
  if (!visible.length) return false;
  const { top, height, left, right } = laneBox(), span = right - left, pad = 10;
  // A hidden or reparented player can briefly have no usable canvas.
  const edge = scrolling ? 0 : 11;
  if (span <= 2 * edge || height <= 2 * pad) return false;
  if (!notes.range) {
    const targets = notes.notes.map(n => n.semi).sort((a, b) => a - b);
    notes.range = [targets[Math.floor(targets.length * 0.02)], targets[Math.ceil(targets.length * 0.98) - 1]];
  }
  // Include every drawable target even when it falls outside the song's
  // central pitch range. Keep the scale fixed for all frames of a static page.
  const [pageLo, pageHi] = page.range || notes.range;
  const lo = Math.min(pageLo, notes.range[0]) + offset - 3;
  const hi = Math.max(pageHi, notes.range[1]) + offset + 3;
  const rowH = (height - 2 * pad) / Math.max(1, hi - lo);
  const history = page.history ?? page.start;
  const seconds = scrolling ? PAST + FUTURE : state.pageSeconds;
  const x = s => left + edge + (s - history) * (span - edge * 2) / seconds;
  const y = n => top + pad + (hi - n) * rowH;
  g.fillStyle = "rgba(19, 12, 35, 0.76)";
  const width = scrolling ? span : x(page.visibleEnd) + edge - left;
  rounded(left, top, width, height, 10);
  g.fill();
  g.save();
  g.clip();

  if (!scrolling) {
    g.lineWidth = 1;
    g.strokeStyle = "#eaddff27";
    const step = Math.ceil((hi - lo) / 6);
    for (let pitch = lo; pitch <= hi; pitch += step) {
      line(x(history), y(pitch), x(page.visibleEnd), y(pitch));
    }
    if (page.lineStarts.length) {
      g.strokeStyle = "#dbc6fb66";
      g.setLineDash([2, 5]);
      g.beginPath();
      for (const start of page.lineStarts) {
        g.moveTo(x(start), top + 7);
        g.lineTo(x(start), top + height - 7);
      }
      g.stroke();
      g.setLineDash([]);
    }
    g.fillStyle = "#c3a7e91d";
    g.strokeStyle = "#f0dcff5c";
    for (const [start, end, seam] of [[history, page.start, page.start], [page.end, page.preview, page.end]]) {
      if (end <= start) continue;
      g.fillRect(x(start), top, x(end) - x(start), height);
      line(x(seam), top, x(seam), top + height);
    }
  }

  const noteH = Math.max(6, Math.min(12, rowH * 0.75));
  for (const note of visible) {
    const pitchY = y(note.semi + offset) - noteH / 2;
    const paintNote = (start, end, color) => {
      if (end <= start) return;
      g.fillStyle = color;
      rounded(x(start), pitchY, Math.max(2, x(end) - x(start)), noteH, noteH / 2);
      g.fill();
    };
    paintNote(Math.max(history, note.t0), Math.min(page.start, note.t1), "#baa3dd80");
    paintNote(Math.max(page.start, note.t0), Math.min(page.end, note.t1), "#9884bf");
    paintNote(Math.max(page.end, note.t0), Math.min(page.preview, note.t1), "#baa3dd80");
  }

  for (const channel of scoring.channels || []) drawLaneTrail(channel, t, page, history, x, y, offset, noteH);
  if (!scrolling) {
    g.fillStyle = "#eedcfa";
    g.font = "13px -apple-system, sans-serif";
    for (const note of visible) {
      const pitchY = y(note.semi + offset) + noteH + 9;
      if (note.t0 < page.start && note.t1 > page.start) {
        g.textAlign = "left";
        g.fillText("›", x(page.start), pitchY);
      }
      if (note.t0 < page.end && note.t1 > page.end) {
        g.textAlign = "right";
        g.fillText("›", x(page.end) - 3, pitchY);
      }
    }
  }
  g.lineCap = "butt";
  g.strokeStyle = "#f6edffe0";
  g.lineWidth = 1.4;
  g.shadowColor = "#dac2ff";
  g.shadowBlur = 6;
  line(x(t), top + 3, x(t), top + height - 3);
  g.restore();
  return [left, top, width, height];
}

function laneBox(scrolling = state.scoring.status === "learning") {
  // Below the player's scrolling now-playing title (karahime_hud.lua draws it in the top 62/720 of the video).
  const top = window.Stage.inset + innerHeight * 0.1;
  return (scrolling && window.Stage.laneBox)
    || { top, height: Math.max(90, innerHeight * 0.2), left: 8, right: innerWidth - 8 };
}

function drawPopup(top) {
  const p = state.popup;
  const fade = 1 - (performance.now() - p.at) / POPUP_MS;
  if (fade <= 0) {
    state.popup = null;
    return;
  }
  g.globalAlpha = Math.min(1, fade * 2);
  g.font = "bold 30px -apple-system, sans-serif"; g.textAlign = "center";
  g.lineWidth = 4; g.strokeStyle = "rgba(8, 6, 20, 0.8)";
  const text = `${p.score}  ${p.grade}`;
  const px = innerWidth / 2, py = top - (1 - fade) * 24;
  g.strokeText(text, px, py); g.fillStyle = HIT[1]; g.fillText(text, px, py);
  g.globalAlpha = 1;
  const width = g.measureText(text).width + 12;
  return [px - width / 2, top - 56, width, 68];
}

function drawHint(text, top) {
  g.font = "15px -apple-system, sans-serif"; g.textAlign = "left";
  const width = g.measureText(text).width + 24;
  g.fillStyle = "rgba(8, 6, 20, 0.6)"; rounded(16, top, width, 30, 8); g.fill();
  g.fillStyle = "#e6e0ff"; g.fillText(text, 28, top + 20);
  return [16, top, width, 30];
}

function drawScore(result, center, y, width, size) {
  const color = "#ffda97";
  const score = result.score.toFixed(1), ratingSize = Math.round(size * 0.37);
  const font = n => "bold " + n + "px -apple-system, sans-serif";
  g.font = font(size);
  const scoreW = g.measureText(score).width;
  g.font = font(ratingSize);
  const ratingW = g.measureText(result.grade).width;
  const fit = Math.min(1, width / (scoreW + ratingW + 9));
  const left = center - (scoreW + ratingW + 9) * fit / 2;

  g.textAlign = "left";
  g.fillStyle = color;
  g.shadowColor = color;
  g.shadowBlur = 15;
  g.font = font(Math.round(size * fit));
  g.fillText(score, left, y);
  g.shadowBlur = 0;
  g.font = font(Math.round(ratingSize * fit));
  g.fillText(result.grade, left + (scoreW + 9) * fit, y - size * fit * 0.2);
  sparkle(center, y + 18, 5);
  sparkle(center - 16, y + 18, 3);
  sparkle(center + 16, y + 18, 3);
}

function drawMetrics(metrics, labels, color, left, top, width) {
  const values = [metrics?.pitch, metrics?.coverage, metrics?.long_notes];
  const compact = width < 230;
  values.forEach((value, i) => {
    const y = top + i * 29;
    g.textAlign = "left";
    g.fillStyle = "#e3d6f0";
    g.font = "14px -apple-system, sans-serif";
    g.fillText(labels[i], left, y);
    g.textAlign = "right";
    g.font = "bold 16px -apple-system, sans-serif";
    g.fillStyle = "#faf0ff";
    g.fillText(value == null ? "—" : value + "%", left + width, y);
    const x = compact ? left : left + 84, barWidth = compact ? width : width - 133;
    const barTop = compact ? y + 4 : y - 9;
    const barH = compact ? 5 : 8;
    g.fillStyle = "#ffffff28";
    rounded(x, barTop, barWidth, barH, barH / 2);
    g.fill();
    if (value > 0) {
      g.fillStyle = color;
      rounded(x, barTop, barWidth * value / 100, barH, barH / 2);
      g.fill();
    }
  });
}

function drawScoreHistory(scores, words, width, top, bottom) {
  const left = 45, right = width - 27;
  const floor = Math.min(60, Math.floor(Math.min(...scores.filter(value => value !== null), 100) / 20) * 20);
  const y = score => bottom - (bottom - top) * (score - floor) / (100 - floor);
  g.strokeStyle = "#eddcff2d";
  g.lineWidth = 1;
  line(24, top - 42, width - 24, top - 42);
  g.textAlign = "left";
  g.fillStyle = "#e3d6f0";
  g.font = "14px -apple-system, sans-serif";
  g.fillText(words.lines, left, top - 19);
  g.textAlign = "right";
  g.font = "12px -apple-system, sans-serif";
  for (let score = floor; score <= 100; score += 20) {
    line(left, y(score), right, y(score));
    g.fillText(String(score), left - 8, y(score) + 4);
  }

  const count = scores.length;
  const x = i => left + (right - left) * (count > 1 ? i / (count - 1) : 0.5);
  if (count) {
    g.textAlign = count > 1 ? "left" : "center";
    g.fillText(words.line(1), x(0), bottom + 18);
    if (count > 1) {
      g.textAlign = "right";
      g.fillText(words.line(count), right, bottom + 18);
    }
  }
  g.strokeStyle = g.fillStyle = "#ffda97";
  g.lineWidth = 2.3;
  g.lineJoin = "round";
  g.beginPath();
  let open = false;
  scores.forEach((value, i) => {
    if (value === null) { open = false; return; }
    if (open) g.lineTo(x(i), y(value));
    else g.moveTo(x(i), y(value));
    open = true;
  });
  g.stroke();
  scores.forEach((value, i) => {
    if (value === null) return;
    g.beginPath();
    g.arc(x(i), y(value), 2.7, 0, 2 * Math.PI);
    g.fill();
  });
}

function drawSummary(summary) {
  const W = innerWidth, H = innerHeight, words = TEXT[state.language];
  const width = Math.min(W - 32, 810), stacked = width < 530;
  const designHeight = stacked ? 464 : 416;
  const height = Math.min(H - 32, designHeight);
  g.fillStyle = "#10081bd1";
  g.fillRect(0, 0, W, H);
  g.save();
  g.translate((W - width) / 2, (H - height) / 2);
  g.scale(1, height / designHeight);
  const backdrop = g.createLinearGradient(0, 0, width, designHeight);
  backdrop.addColorStop(0, "#3b254d");
  backdrop.addColorStop(0.48, "#261931");
  backdrop.addColorStop(1, "#171021");
  g.fillStyle = backdrop;
  rounded(0, 0, width, designHeight, 19);
  g.fill();
  g.clip();
  const halo = g.createRadialGradient(width * 0.24, 92, 5, width * 0.24, 92, width * 0.43);
  halo.addColorStop(0, "#9866de34");
  halo.addColorStop(1, "#9866de00");
  g.fillStyle = halo;
  g.fillRect(0, 0, width, designHeight);

  const titleX = !stacked ? width * 0.25 : width / 2;
  g.textAlign = "center";
  g.fillStyle = "#e3d6f0";
  g.font = "15px -apple-system, sans-serif";
  g.fillText(summary.title, titleX, 34, !stacked ? width * 0.44 : width - 42);
  drawScore(summary, titleX, stacked ? 109 : 134, stacked ? width - 44 : width * 0.45, stacked ? 70 : 83);
  const left = stacked ? 24 : width * 0.51;
  drawMetrics(summary.metrics, words.metrics, "#caa2f4", left, stacked ? 163 : 85, width - left - 25);
  drawScoreHistory(summary.lines, words, width, stacked ? 303 : 221, designHeight - 53);
  const remaining = Math.max(0, summary.remaining - (performance.now() - summary.at) / 1000);
  g.fillStyle = "#e6d5ee58";
  g.fillRect(24, designHeight - 15, (width - 48) * remaining / summary.seconds, 2);
  g.restore();
}

let drawn = false;
function paintStage() {
  // The summary needs its outer margins and two metric insets even during resize.
  if (innerWidth <= 32 + 24 + 25 || innerHeight <= 32) return;
  if (state.summary && performance.now() - state.summary.at >= state.summary.remaining * 1000) state.summary = null;
  if (state.summary) {
    g.clearRect(0, 0, innerWidth, innerHeight);
    drawSummary(state.summary); drawn = true;
    window.Stage.reportBounds?.([[0, 0, innerWidth, innerHeight]]);
    return;
  }
  const t = now(), hint = TEXT[state.language][state.scoring.status], box = laneBox(), below = box.top + box.height;
  // Learn mode keeps its short look-ahead tied to the playback clock.
  const scrolling = state.scoring.status === "learning";
  const page = t === null || !state.notes ? null
    : scrolling ? { start: t - PAST, end: t + FUTURE, preview: t + FUTURE } : staticPageAt(t);
  const busy = hint || page || state.popup;
  if (busy || drawn) g.clearRect(0, 0, innerWidth, innerHeight);
  const lane = page && drawLane(t, page, scrolling);
  const popup = state.popup && drawPopup(below + 40);
  const label = hint && drawHint(hint, lane ? below + 8 : box.top);
  window.Stage.reportBounds?.([lane, popup, label].filter(Boolean));
  drawn = Boolean(busy);
}

function draw() {
  paintStage();
  requestAnimationFrame(draw);
}

addEventListener("resize", resize);
resize(); loadLanguage(); connect(); requestAnimationFrame(draw);
