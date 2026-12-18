"use strict";

(() => {
  const key = "karahime.theme";
  const defaults = { hue: 290, brightness: 1, mode: "night", backgroundImage: true };
  const root = document.documentElement;
  const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
  const validate = (value) => ({
    hue: Number.isFinite(value?.hue) ? clamp(value.hue, 0, 360) : defaults.hue,
    brightness: Number.isFinite(value?.brightness) ? clamp(value.brightness, .75, 1.25) : defaults.brightness,
    mode: value?.mode === "day" ? "day" : "night",
    backgroundImage: typeof value?.backgroundImage === "boolean" ? value.backgroundImage : defaults.backgroundImage,
  });
  let saved;
  try { saved = JSON.parse(localStorage.getItem(key) || "null"); } catch { /* Storage is optional. */ }
  let theme = validate(saved);

  function paletteColor(hex) {
    const full = hex.length === 3 ? [...hex].map((digit) => digit + digit).join("") : hex;
    const rgb = [0, 2, 4].map((offset) => parseInt(full.slice(offset, offset + 2), 16) / 255)
      .map((value) => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
    const [r, g, b] = rgb;
    const l = Math.cbrt(.4122214708 * r + .5363325363 * g + .0514459929 * b);
    const m = Math.cbrt(.2119034982 * r + .6806995451 * g + .1073969566 * b);
    const s = Math.cbrt(.0883024619 * r + .2817188376 * g + .6299787005 * b);
    const lightness = .2104542553 * l + .7936177850 * m - .0040720468 * s;
    const a = 1.9779984951 * l - 2.4285922050 * m + .4505937099 * s;
    const axisB = .0259040371 * l + .7827717662 * m - .8086757660 * s;
    return { hex, lightness, chroma: Math.hypot(a, axisB), hue: (Math.atan2(axisB, a) * 180 / Math.PI + 360) % 360,
      alpha: full.length === 8 ? parseInt(full.slice(6, 8), 16) / 255 : 1 };
  }
  const palette = [...getComputedStyle(root)].filter((name) => name.startsWith("--theme-c-"))
    .map((name) => ({ name, ...paletteColor(name.slice("--theme-c-".length)) }));
  const inkRoles = {
    brand: { background: "7957ff" },
    primary: { background: "7651fa" },
    navigation: { background: "6545d6" },
    song: { background: "6748d8" },
    lyric: { background: "6246a5" },
    source: { background: "513b96" },
    settings: { background: "413064", foreground: "d8c9f4" },
    close: { background: "493365", foreground: "ddcef4" },
    secondary: { background: "493563", foreground: "d8c7ed" },
  };
  // Convert CSS colors through the browser, including its OKLCH gamut mapping.
  const probe = document.createElement("canvas");
  probe.width = probe.height = 1;
  const colorProbe = probe.getContext("2d", { willReadFrequently: true });
  function luminance(color) {
    colorProbe.fillStyle = color;
    colorProbe.fillRect(0, 0, 1, 1);
    const rgb = [...colorProbe.getImageData(0, 0, 1, 1).data].slice(0, 3).map((value) => value / 255)
      .map((value) => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
    return rgb[0] * .2126 + rgb[1] * .7152 + rgb[2] * .0722;
  }
  const contrast = (first, second) => (Math.max(first, second) + .05) / (Math.min(first, second) + .05);
  function applyInk() {
    const colors = getComputedStyle(root);
    for (const [role, values] of Object.entries(inkRoles)) {
      const background = luminance(colors.getPropertyValue(`--theme-c-${values.background}`));
      let ink = contrast(background, 0) > contrast(background, 1) ? "#000" : "#fff";
      // Retain the existing tinted secondary text whenever it remains readable.
      if (values.foreground && contrast(background, luminance(colors.getPropertyValue(`--theme-c-${values.foreground}`))) >= 4.5) {
        ink = `var(--theme-c-${values.foreground})`;
      }
      root.style.setProperty(`--theme-ink-${role}`, ink);
    }
  }

  function apply(persist) {
    root.dataset.uiMode = theme.mode;
    root.dataset.backgroundImage = String(theme.backgroundImage);
    const original = theme.mode === "night" && theme.hue === defaults.hue && theme.brightness === 1;
    for (const color of palette) {
      if (original) { root.style.removeProperty(color.name); continue; }
      const lightness = clamp((theme.mode === "day" ? .98 - color.lightness * .82 : color.lightness) * theme.brightness, .10, .98);
      const hue = color.hue >= 240 && color.hue <= 335 ? (color.hue + theme.hue - defaults.hue + 360) % 360 : color.hue;
      const chroma = Math.min(color.chroma, .20, lightness > .85 ? .08 : .20);
      root.style.setProperty(color.name, `oklch(${lightness} ${chroma} ${hue} / ${color.alpha})`);
    }
    applyInk();
    document.getElementById("theme-mode").value = theme.mode;
    document.getElementById("theme-hue").value = theme.hue;
    document.getElementById("theme-brightness").value = theme.brightness;
    document.getElementById("theme-background").checked = theme.backgroundImage;
    document.getElementById("theme-hue-label").textContent = `${Math.round(theme.hue)}°`;
    document.getElementById("theme-brightness-label").textContent = `${theme.brightness.toFixed(2)}×`;
    if (persist) {
      try { localStorage.setItem(key, JSON.stringify(theme)); } catch { /* The active theme still works. */ }
    }
  }
  document.getElementById("theme-mode").addEventListener("change", (event) => { theme.mode = event.target.value; apply(true); });
  document.getElementById("theme-hue").addEventListener("input", (event) => { theme.hue = Number(event.target.value); apply(true); });
  document.getElementById("theme-brightness").addEventListener("input", (event) => { theme.brightness = Number(event.target.value); apply(true); });
  document.getElementById("theme-background").addEventListener("change", (event) => { theme.backgroundImage = event.target.checked; apply(true); });
  document.getElementById("theme-reset").addEventListener("click", () => { theme = { ...defaults }; apply(true); });
  window.addEventListener("storage", (event) => {
    if (event.key !== key) return;
    try { theme = validate(JSON.parse(event.newValue)); apply(false); } catch { /* Ignore malformed external preferences. */ }
  });
  apply(false);
})();
