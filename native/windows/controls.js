// Reuse the controller's icons, labels, disabled states, request IDs and click handlers.
addEventListener("DOMContentLoaded", () => {
  const bridge = window.chrome.webview;
  const channel = new BroadcastChannel("karahime-player");
  const ids = ["pause", "vocal", "lyrics-toggle", "scoring-toggle", "skip", "next-lyric"];
  if (location.pathname === "/") {
    const controls = ids.map(id => document.getElementById(id));
    if (controls.some(control => !control)) return;
    let previous = "";
    function publish(force) {
      const buttons = controls.map(control => ({
        label: control.getAttribute("aria-label") || control.textContent.trim(),
        icon: control.querySelector("svg")?.dataset.icon,
        enabled: !control.disabled && !control.hidden,
        pressed: control.getAttribute("aria-pressed") === "true",
      }));
      const signature = JSON.stringify(buttons);
      if (force || previous !== signature) channel.postMessage({buttons});
      previous = signature;
    }
    // The detached controller stops polling while minimized. Refresh on demand
    // before dispatching a command, so it cannot target the previous song.
    let pending = false;
    async function invoke(id, expectedIcon) {
      const button = controls[ids.indexOf(id)];
      if (!button || pending) return;
      pending = true;
      try {
        if (!await refreshState(true)) return;
        if (expectedIcon && expectedIcon !== button.querySelector("svg")?.dataset.icon) return;
        if (!button.disabled && !button.hidden) button.click();
      } finally { pending = false; }
    }
    bridge.addEventListener("message", ({data}) => {
      if (data === "skip") invoke("skip");
      else if (data === "toggle") invoke("pause");
      else if (data === "play" || data === "pause") invoke("pause", data);
    });
    channel.onmessage = async ({data}) => {
      if (data === "ready") {
        if (document.hidden) await refreshState(true);
        publish(true);
      } else invoke(data);
    };
    const observer = new MutationObserver(() => publish(false));
    for (const control of controls)
      observer.observe(control, {attributes: true, childList: true, subtree: true, characterData: true});
    publish(true);
    return;
  }

  if (location.pathname !== "/stage.html") return;
  // Native window composition can ignore the color key. Only expose painted areas.
  let lastBounds = "";
  window.Stage.reportBounds = boxes => {
    const score = boxes.flat().map(value => Math.round(value * devicePixelRatio));
    const signature = score.join(",");
    if (signature !== lastBounds) bridge.postMessage({score});
    lastBounds = signature;
  };
  const bar = document.createElement("div");
  bar.id = "player-toolbar";
  bar.setAttribute("role", "toolbar");
  bar.hidden = true;
  document.body.append(bar);
  const style = document.createElement("style");
  style.textContent = '#player-toolbar:not([hidden]) {position:fixed;z-index:8;bottom:52px;left:50%;transform:translateX(-50%);display:flex;max-width:96vw;background:#201836;border:1px solid #51426e;border-radius:14px;padding:6px;box-sizing:border-box} #player-toolbar button {display:grid;place-items:center;width:min(12vw,46px);height:44px;border:0;border-radius:8px;background:none;color:white;cursor:pointer;padding:0} #player-toolbar button:disabled {color:#8a819d;cursor:default} #player-toolbar button[aria-pressed=true] {color:#ccacff} #player-toolbar button:enabled:hover {background:#594285} #player-toolbar svg {width:22px;height:22px;stroke:currentColor;stroke-width:2;fill:none;stroke-linecap:round;stroke-linejoin:round}';
  document.head.append(style);
  function makeButton(action) {
    const button = document.createElement("button");
    button.type = "button";
    button.addEventListener("click", action);
    bar.append(button);
    return button;
  }
  const buttons = ids.map(id => makeButton(() => channel.postMessage(id)));
  const expand = makeButton(() => bridge.postMessage("fullscreen"));
  function updateFullscreen(active) {
    const zh = window.Stage?.state.language === "zh";
    expand.title = active ? (zh ? "退出全屏" : "Exit fullscreen") : (zh ? "全屏" : "Fullscreen");
    expand.setAttribute("aria-label", expand.title);
    expand.innerHTML = active
      ? '<svg viewBox="0 0 24 24"><path d="M9 3v6H3m12-6v6h6M9 21v-6H3m12 6v-6h6"/></svg>'
      : '<svg viewBox="0 0 24 24"><path d="M3 9V3h6m6 0h6v6M3 15v6h6m6 0h6v-6"/></svg>';
  }
  channel.onmessage = ({data}) => {
    if (!Array.isArray(data?.buttons)) return;
    data.buttons.forEach(({label, icon, enabled, pressed}, index) => {
      const button = buttons[index];
      if (!button || !/^[a-z0-9-]+$/.test(icon)) return;
      button.title = label;
      button.disabled = !enabled;
      button.setAttribute("aria-label", label);
      button.setAttribute("aria-pressed", String(pressed));
      if (button.dataset.icon === icon) return;
      button.dataset.icon = icon;
      button.innerHTML = '<svg viewBox="0 0 24 24"><use href="/assets/lucide-sprite.svg#' + icon + '"/></svg>';
    });
  };
  channel.postMessage("ready");
  let timer;
  function hide() {
    if (bar.matches(":hover")) timer = setTimeout(hide, 250);
    else {
      bar.hidden = true;
      bridge.postMessage("toolbar-off");
    }
  }
  // Clip the native overlay to the actual toolbar, including at non-default DPI.
  function reportBounds() {
    if (bar.hidden) return;
    const {x, y, width, height} = bar.getBoundingClientRect();
    bridge.postMessage([x, y, width, height].map(value => Math.round(value * devicePixelRatio)));
  }
  addEventListener("resize", reportBounds);
  bridge.addEventListener("message", ({data}) => {
    clearTimeout(timer);
    if (data === "hide") {
      bar.hidden = true;
      return;
    }
    if (bar.hidden) {
      channel.postMessage("ready");
      bar.hidden = false;
      reportBounds();
    }
    updateFullscreen(data === "full");
    timer = setTimeout(hide, 2500);
  });
});
