"use strict";

(() => {
  const key = "karahime.theme";
  const defaults = { hue: 290, mode: "night", backgroundImage: true };
  const root = document.documentElement;
  const controls = document.querySelector(".theme-controls");
  const classic = controls.querySelector('[name="theme-hue"][value="classic"]');
  const hues = [...controls.querySelectorAll('[name="theme-hue"]')].map(input => Number(input.value)).filter(Number.isFinite);
  // Map the old continuous hue to the closest swatch, including across 0 degrees.
  function nearestHue(value) {
    if (!Number.isFinite(value)) return defaults.hue;
    const angle = Math.min(360, Math.max(0, value));
    const distance = hue => Math.abs(((hue - angle + 540) % 360) - 180);
    return hues.reduce((best, hue) => distance(hue) < distance(best) ? hue : best);
  }
  const validate = (value) => ({
    hue: nearestHue(value?.hue),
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
  function readPalette() {
    return [...getComputedStyle(root)].filter((name) => name.startsWith("--theme-c-"))
      .map((name) => ({ name, ...paletteColor(name.slice("--theme-c-".length)) }));
  }
  let palette = readPalette();
  const inkRoles = {
    brand: { background: "7957ff" },
    primary: { background: "7651fa" },
    navigation: { background: "6545d6" },
    song: { background: "6748d8" },
    skip: { background: "7551db" },
    pressed: { background: "6445ba", foreground: "d6e3ff" },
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

  function themeColor({ lightness, chroma, hue, alpha }) {
    const tinted = hue >= 240 && hue <= 335;
    if (tinted) hue = theme.hue;
    if (theme.mode === "night" && tinted && lightness < .45) {
      // Keep large dark surfaces subdued while retaining saturated accents.
      chroma = Math.min(chroma, .035);
    }
    if (theme.mode === "day") {
      // Use neutral paper, controls and ink. Reserve color for accents and status.
      if (lightness < .29 && alpha === 1) return "#fff";
      if (lightness < .45) {
        lightness = Math.min(.97, 1.16 - .65 * lightness);
        hue = 260;
        chroma = .005;
      } else if (tinted && chroma >= .14 && lightness < .72) {
        lightness = .49;
      } else {
        lightness = Math.max(.22, 1.24 - 1.06 * lightness);
        if (tinted) { hue = 260; chroma = .012; }
      }
    }
    return `oklch(${lightness} ${Math.min(chroma, .17)} ${hue} / ${alpha})`;
  }

  function apply(persist) {
    root.dataset.uiMode = theme.mode;
    const day = theme.mode === "day";
    const original = !day && theme.hue === defaults.hue;
    const illustrated = original && theme.backgroundImage;
    root.dataset.backgroundImage = String(illustrated);
    classic.disabled = day;
    classic.closest("label").hidden = day;
    for (const color of palette) {
      if (original) { root.style.removeProperty(color.name); continue; }
      root.style.setProperty(color.name, themeColor(color));
    }
    applyInk();
    const background = getComputedStyle(root).getPropertyValue("--theme-c-171331").trim();
    if (background) document.querySelector('meta[name="theme-color"]').content = background;
    controls.querySelector(`[name="theme-mode"][value="${theme.mode}"]`).checked = true;
    controls.querySelector(`[name="theme-hue"][value="${illustrated ? "classic" : theme.hue}"]`).checked = true;
    if (persist) {
      try { localStorage.setItem(key, JSON.stringify(theme)); } catch { /* The active theme still works. */ }
    }
  }
  controls.addEventListener("change", ({ target }) => {
    if (target.name === "theme-mode") theme.mode = target.value;
    else if (target.name === "theme-hue") {
      theme.backgroundImage = target === classic;
      theme.hue = theme.backgroundImage ? defaults.hue : Number(target.value);
    } else return;
    apply(true);
  });
  document.getElementById("theme-reset").addEventListener("click", () => { theme = { ...defaults }; apply(true); });
  window.addEventListener("storage", (event) => {
    if (event.key !== key) return;
    try { theme = validate(JSON.parse(event.newValue)); apply(false); } catch { /* Ignore malformed external preferences. */ }
  });
  // WKWebView can run deferred scripts before either linked stylesheet is ready.
  // Reapply the current selection as soon as the palette becomes available.
  if (!palette.length) {
    const retry = () => {
      if (palette.length) return;
      palette = readPalette();
      if (palette.length) apply(false);
    };
    for (const link of document.querySelectorAll('link[rel="stylesheet"]')) {
      link.addEventListener("load", retry, { once: true });
    }
    window.addEventListener("load", retry, { once: true });
  }
  apply(false);
})();
