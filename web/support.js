"use strict";

(() => {
  const t = (source, values) => window.karahimeI18n.t(source, values);
  const email = "support@karahime.space";
  if (window.karahimeWindows) {
    const button = document.getElementById("support-update");
    const reset = document.getElementById("local-reset-start");
    for (const action of [button, reset]) action.addEventListener("click", event => {
      event.preventDefault();
      if (!event.isTrusted || action.getAttribute("aria-busy") === "true") return;
      window.chrome.webview.postMessage(action === button ? "check-for-updates"
        : "reset-" + document.getElementById("local-reset-level").value);
    });
    let available = false;
    window.chrome.webview.addEventListener("message", ({data}) => {
      if (!["checking", "available", "downloading", "idle"].includes(data)) return;
      if (data === "available") {
        available = true;
        document.getElementById("settings-open").classList.add("update-ready");
        document.getElementById("tab-settings-about").classList.add("update-ready");
      }
      button.dataset.i18n = data === "checking" ? "正在检查更新…" : data === "downloading" ? "下载中…"
        : available ? "下载更新" : "检查更新";
      button.setAttribute("aria-busy", String(data !== "idle"));
      window.karahimeI18n.apply(button);
    });
  }
  const version = document.getElementById("app-version").textContent;
  const report = document.getElementById("support-report");
  const updateReport = () => {
    const subject = t("KaraHime {0} 问题反馈", [version]);
    const body = t("KaraHime 版本：{0}\n\n遇到的问题：\n\n复现步骤：\n1. \n\n预期结果：\n\n实际结果：\n", [version]);
    report.href = `mailto:${email}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
  };
  updateReport();
  window.addEventListener("karahime:languagechange", updateReport);
  document.getElementById("support-update").hidden = (document.body.dataset.updates !== "true" && !window.karahimeWindows)
    || !(document.body.dataset.native === "true" || window.karahimeNativeWindow === true);

  const copyText = async (text, button) => {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const input = document.createElement("textarea");
    input.value = text;
    input.setAttribute("readonly", "");
    input.style.position = "fixed";
    input.style.opacity = "0";
    document.getElementById("settings-about").append(input);
    try {
      input.select();
      if (!document.execCommand("copy")) throw new Error("Clipboard unavailable");
    } finally {
      input.remove();
      button.focus();
    }
  };

  const supportCopy = document.getElementById("support-copy");
  supportCopy.addEventListener("click", async () => {
    const status = document.getElementById("support-status");
    try {
      await copyText(email, supportCopy);
      status.textContent = t("邮箱已复制");
    } catch {
      status.textContent = t("请长按或选中上方邮箱复制");
    }
  });

  const qqGroup = "732075008";
  const qqCopy = document.getElementById("community-qq-copy");
  qqCopy.addEventListener("click", async () => {
    const status = document.getElementById("community-status");
    try {
      await copyText(qqGroup, qqCopy);
      status.textContent = t("QQ 群号已复制");
    } catch {
      status.textContent = t("无法复制，QQ 群号：{0}", [qqGroup]);
    }
  });
})();
