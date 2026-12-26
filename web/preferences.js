"use strict";

(() => {
  const node = id => document.getElementById(id);
  const t = (...args) => window.karahimeI18n.t(...args);
  const dialog = node("onboarding-dialog");
  const setting = node("interface-language");
  const mirror = node("china-mirror");
  const button = node("onboarding-continue");
  const sources = [...document.querySelectorAll('[name="onboarding-provider"]')];
  let preferences = null;
  let ready = false;
  let busy = false;
  let host = false;
  let resolveReady;
  // A phone follows the Mac's language until it picks its own, which stays in this browser.
  const deviceKey = "karahime.device-language";
  function deviceLanguage() {
    try { const value = localStorage.getItem(deviceKey); return ["zh", "en"].includes(value) ? value : null; }
    catch { return null; }
  }
  const shown = serverLanguage => (!host && deviceLanguage()) || serverLanguage;
  window.karahimePreferences = {
    ready: new Promise(resolve => { resolveReady = resolve; }),
    isReady: () => ready,
    isHost: () => host,
    shouldShowWalkthrough: () => host && preferences?.walkthrough_complete === false,
    async completeWalkthrough() {
      if (!host || !preferences || preferences.walkthrough_complete) return;
      preferences = { ...preferences, walkthrough_complete: true };
      try {
        preferences = await request({ complete_walkthrough: true });
      } catch {
        // Keep the in-memory dismissal so closing the tour never fails or reopens this session.
      }
    },
  };

  async function hostDevice() {
    // Unknown is a failed load, so the Mac never saves its language only in this page.
    const response = await fetch("/api/client", {cache: "no-store"});
    if (!response.ok) throw new Error("Client request failed");
    return (await response.json())?.host === true;
  }

  async function request(body) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch("/api/app-preferences", {
        method: body ? "POST" : "GET", cache: "no-store", signal: controller.signal,
        ...(body ? {headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : {}),
      });
      if (!response.ok) throw new Error("Preferences request failed");
      const value = await response.json();
      if (!["zh", "en"].includes(value?.language) || typeof value.onboarding_complete !== "boolean"
          || (value.walkthrough_complete !== undefined && typeof value.walkthrough_complete !== "boolean")
          || !Array.isArray(value.providers) || !value.providers.length) throw new Error("Invalid preferences response");
      return { ...value, walkthrough_complete: value.walkthrough_complete ?? value.onboarding_complete };
    } finally {
      clearTimeout(timeout);
    }
  }

  function setSources(providers) {
    for (const source of sources) source.checked = providers.includes(source.value);
  }

  function finish() {
    ready = true;
    if (dialog.open) dialog.close();
    setting.disabled = false;
    resolveReady();
  }

  async function load() {
    if (busy) return;
    busy = true;
    button.disabled = true;
    node("onboarding-status").textContent = t("正在读取设置…");
    try {
      [preferences, host] = await Promise.all([request(), hostDevice()]);
      window.karahimeI18n.setLanguage(shown(preferences.language));
      setting.value = shown(preferences.language);
      setting.disabled = false;
      mirror.checked = preferences.use_china_mirror === true;
      mirror.disabled = false;
      node("china-mirror-setting").hidden = !host;
      if (preferences.onboarding_complete) {
        finish();
        return;
      }
      const defaultSources = preferences.use_china_mirror ? ["bilibili"]
        : preferences.language === "en" ? ["youtube", "youtube_music"] : ["youtube", "youtube_music", "bilibili"];
      setSources(preferences.sources_configured ? preferences.providers : defaultSources);
      for (const source of sources) source.disabled = false;
      node("onboarding-status").textContent = "";
      button.textContent = t("开始使用");
      button.dataset.i18n = "开始使用";
      button.disabled = false;
      if (!dialog.open) dialog.showModal();
    } catch {
      preferences = null;
      node("onboarding-status").textContent = t("无法读取设置，请重试。");
      button.textContent = t("重新读取");
      button.dataset.i18n = "重新读取";
      button.disabled = false;
      if (!dialog.open) dialog.showModal();
    } finally {
      busy = false;
    }
  }

  dialog.addEventListener("cancel", event => event.preventDefault());
  dialog.addEventListener("close", () => { if (!ready) dialog.showModal(); });
  node("onboarding-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (busy) return;
    if (!preferences) { await load(); return; }
    const providers = sources.filter(source => source.checked).map(source => source.value);
    if (!providers.length) {
      node("onboarding-status").textContent = t("请至少选择一个视频来源。");
      return;
    }
    busy = true;
    button.disabled = true;
    for (const source of sources) source.disabled = true;
    node("onboarding-status").textContent = t("正在保存…");
    try {
      const saved = await request({language: preferences.language, providers, complete_onboarding: true});
      if (!saved.onboarding_complete) throw new Error("Setup was not saved");
      preferences = saved;
      window.karahimeI18n.setLanguage(shown(saved.language));
      setting.value = shown(saved.language);
      finish();
    } catch {
      node("onboarding-status").textContent = t("无法保存设置，请重试。");
    } finally {
      busy = false;
      button.disabled = false;
      for (const source of sources) source.disabled = false;
    }
  });

  setting.addEventListener("change", async () => {
    const selected = setting.value;
    if (!host) {
      try { localStorage.setItem(deviceKey, selected); } catch { /* This page still shows the choice. */ }
      window.karahimeI18n.setLanguage(selected);
      node("interface-language-status").textContent = t("设置已保存。");
      return;
    }
    setting.disabled = true;
    node("interface-language-status").textContent = t("正在保存…");
    try {
      preferences = await request({language: selected});
      window.karahimeI18n.setLanguage(preferences.language);
      node("interface-language-status").textContent = t("设置已保存。");
    } catch {
      setting.value = window.karahimeI18n.language();
      node("interface-language-status").textContent = t("无法保存设置，请重试。");
    } finally {
      setting.disabled = false;
    }
  });
  mirror.addEventListener("change", async () => {
    if (!preferences) return;
    const status = node("china-mirror-status");
    mirror.disabled = true;
    status.textContent = t("正在保存…");
    try {
      preferences = await request({use_china_mirror: mirror.checked});
      status.textContent = t("设置已保存。");
    } catch {
      status.textContent = t("无法保存设置，请重试。");
    } finally {
      mirror.checked = preferences.use_china_mirror === true;
      mirror.disabled = false;
    }
  });
  window.addEventListener("karahime:languagechange", () => { setting.value = window.karahimeI18n.language(); });
  load();
})();
