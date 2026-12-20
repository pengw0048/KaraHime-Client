"use strict";

(() => {
  const t = (source, values) => window.karahimeI18n?.t(source, values) ?? String(source).replace(/\{(\w+)\}/g,
    (match, name) => values && Object.hasOwn(values, name) ? String(values[name]) : match);
  const node = (id) => document.getElementById(id);
  const panel = node("settings-subscription");
  if (!panel) return;
  const completion = node("subscription-complete");
  let state = null;
  let busy = false;
  let activeRefresh = null;
  const transientErrors = new Set(["cloud_unavailable", "cloud_timeout", "cloud_server_error",
    "cloud_rate_limited", "cloud_response_invalid", "local_unavailable"]);
  let localOnly = false;
  let statusError = null;
  let challenge = null;
  let resendAt = 0;
  let resendTimer = null;
  let pendingSong = null;
  let publicAccess = null;
  let billingTimer = null;
  let billingWatchUntil = 0;
  let checkoutAccountId = null;
  let checkoutPreviousEnd = 0;
  let checkoutCode = null;
  let selectedPlan = "monthly";
  let offer = null;

  function priceLabel(cents) {
    return "$" + (cents % 100 ? (cents / 100).toFixed(2) : cents / 100);
  }

  let trialTimer = null;
  let turnstileScript = null;
  let humanWidget = null;
  let humanKey = null;
  let humanToken = "";
  let humanLoading = false;
  let humanError = null;
  let humanGeneration = 0;
  let sendingCode = false;

  function showWallet() {
    return window.karahimeI18n?.language() === "zh" &&
      (state?.subscription?.wechat_available === true || state?.subscription?.alipay_available === true);
  }

  const errors = new Proxy({
    subscription_local_only: "请在 Mac 上的歌罗姬中管理订阅。",
    cloud_unconfigured: "尚未配置订阅服务。",
    cloud_url_invalid: "订阅服务地址配置无效。",
    cloud_timeout: "连接订阅服务超时，请重试。",
    cloud_server_error: "订阅服务器出错，请稍后重试。",
    local_unavailable: "无法连接本机程序，请重新打开程序后重试。",
    cloud_unavailable: "暂时无法连接订阅服务，请稍后重试。",
    cloud_response_invalid: "订阅服务返回了无效结果，请稍后重试。",
    cloud_rate_limited: "请求过于频繁，请稍后重试。",
    checkout_completed: "上一笔付款已确认，请刷新订阅状态。",
    checkout_expired: "购买页面已过期，请再次点击购买。",
    already_subscribed: "此账号已有订阅，请稍后重试。",
    trial_already_used: "此邮箱已使用过 24 小时体验，可开通订阅。",
    invalid_promotion_code: "此码不可用。请检查拼写；推荐码仅限首次订阅或首购，且不能使用自己的推荐码。",
    invalid_billing_plan: "请选择有效的订阅方案。",
    yearly_plan_unavailable: "年付订阅暂时不可用，请稍后重试或选择月付。",
    invalid_yearly_price: "年付订阅暂时不可用，请稍后重试或选择月付。",
    billing_unconfigured: "暂未开通订阅购买。",
    invalid_credential: "这台 Mac 的登录已失效，请用邮箱重新登录。",
    account_required: "请先用邮箱登录。",
    email_login_required: "请用邮箱验证码登录。",
    email_login_unavailable: "邮箱登录暂时不可用，请稍后重试。",
    email_auth_unavailable: "邮箱登录暂时不可用，请稍后重试。",
    email_delivery_failed: "验证码暂时发送失败，请稍后重试。",
    turnstile_required: "请先完成安全验证。",
    turnstile_failed: "安全验证已失效，请重新验证。",
    turnstile_unavailable: "安全验证暂时不可用，请稍后重试。",
    invalid_email: "请输入有效的邮箱地址。",
    invalid_email_code: "请输入 6 位数字验证码。",
    invalid_code: "验证码不正确，请检查邮件后重试。",
    challenge_expired: "验证码已过期，请重新获取。",
    challenge_used: "请重新获取验证码后登录。",
    too_many_attempts: "验证码尝试次数过多，请重新获取。",
    resend_too_soon: "验证码已发送，请稍等一分钟再重新获取。",
    email_rate_limited: "验证码发送过于频繁，请稍后重试。",
    credential_store_unavailable: "无法读取或保存本机登录信息，请检查 Mac 钥匙串权限。",
    credential_store_permissions: "本机登录信息的文件权限不安全。",
    browser_unavailable: "无法打开系统浏览器，请重试。",
    billing_url_invalid: "订阅服务返回的付款地址未通过验证。",
  }, { get: (messages, key) => messages[key] === undefined ? undefined : t(messages[key]) });

  async function request(path, body) {
    let response;
    try {
      response = await fetch(`/api/subscription${path}`, {
        method: body === undefined ? "GET" : "POST",
        headers: body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: "no-store",
      });
    } catch {
      throw Object.assign(new Error(errors.local_unavailable), { code: "local_unavailable" });
    }
    let result;
    try { result = await response.json(); }
    catch { throw Object.assign(new Error(errors.cloud_response_invalid), { code: "cloud_response_invalid" }); }
    if (!response.ok) {
      const error = new Error(errors[result.error] || t("订阅操作未完成，请稍后重试。"));
      error.code = result.error;
      throw error;
    }
    return result;
  }

  function resetChallenge() {
    challenge = null;
    resendAt = 0;
    node("subscription-code").value = "";
    if (resendTimer !== null) clearTimeout(resendTimer);
    resendTimer = null;
  }

  function clearHumanVerification() {
    humanGeneration += 1;
    humanToken = "";
    if (humanWidget !== null) window.turnstile?.remove(humanWidget);
    humanWidget = null;
    humanKey = null;
    humanLoading = false;
    humanError = null;
  }

  function loadTurnstile() {
    if (window.turnstile) return Promise.resolve(window.turnstile);
    if (turnstileScript) return turnstileScript;
    turnstileScript = new Promise((resolve, reject) => {
      let settled = false;
      const script = document.createElement("script");
      script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      script.async = true;
      const fail = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timeout);
        script.remove();
        turnstileScript = null;
        reject(new Error(errors.turnstile_unavailable));
      };
      const timeout = setTimeout(fail, 15000);
      script.onerror = fail;
      script.onload = () => {
        if (settled) return;
        clearTimeout(timeout);
        if (window.turnstile) { settled = true; resolve(window.turnstile); }
        else fail();
      };
      document.head.appendChild(script);
    });
    return turnstileScript;
  }

  function renderHumanVerification(enabled) {
    const container = node("subscription-human-check");
    container.hidden = !enabled;
    if (!enabled) {
      if (humanKey !== null) clearHumanVerification();
      return;
    }
    if (humanKey !== state.turnstile_site_key) {
      clearHumanVerification();
      humanKey = state.turnstile_site_key;
    }
    const status = node("subscription-human-status");
    status.textContent = humanError || (humanToken ? "" : t("正在进行安全验证…"));
    status.hidden = !status.textContent;
    node("subscription-human-retry").hidden = !humanError;
    if (humanWidget !== null || humanLoading || humanError) return;
    humanLoading = true;
    const generation = humanGeneration;
    const fail = (message) => {
      if (generation !== humanGeneration) return;
      humanToken = "";
      humanLoading = false;
      humanError = message;
      render();
    };
    loadTurnstile().then((turnstile) => {
      if (generation !== humanGeneration) return;
      humanWidget = turnstile.render(node("subscription-turnstile"), {
        sitekey: humanKey, action: "email_login", size: "flexible", theme: "auto", language: window.karahimeI18n?.language() === "en" ? "en" : "zh-cn",
        retry: "never", "refresh-expired": "manual", "refresh-timeout": "manual",
        callback: (token) => {
          if (generation !== humanGeneration) return;
          humanToken = typeof token === "string" ? token : "";
          humanLoading = false;
          humanError = humanToken ? null : errors.turnstile_failed;
          render();
        },
        "expired-callback": () => fail(errors.turnstile_failed),
        "timeout-callback": () => fail(errors.turnstile_failed),
        "error-callback": () => { fail(errors.turnstile_unavailable); return true; },
      });
    }).catch(() => fail(errors.turnstile_unavailable));
  }

  function emailAccount() {
    return !localOnly && state?.edition === "commercial" && !state.error
      && state.account_ready && !!state.account?.email;
  }

  function entitled() {
    if (localOnly) return publicAccess?.entitled === true;
    const subscription = state?.subscription;
    return emailAccount() && subscription?.entitled === true
      && (subscription.status !== "cardless_trial" || subscription.cardless_trial?.expires_at * 1000 > Date.now());
  }

  function subscriptionSettingsOpen() {
    return node("settings").open && !panel.hidden;
  }

  function checkoutConfirmed() {
    return !!checkoutAccountId && emailAccount() && state.account.id === checkoutAccountId
      && state.subscription?.entitled === true
      && (["active", "trialing"].includes(state.subscription.status)
          || (state.subscription.status === "prepaid" && state.subscription.current_period_end > checkoutPreviousEnd));
  }

  function showCheckoutCompletion() {
    if (!checkoutConfirmed() || !subscriptionSettingsOpen() || document.visibilityState === "hidden") return;
    checkoutAccountId = null;
    stopBillingWatch();
    // The prepaid summary already displays the new expiry.
    if (state.subscription.status === "prepaid") return;
    const referral = state.subscription.referral;
    if (!referral?.code) return;
    const limitReached = referral.rewarded >= referral.limit;
    node("subscription-complete-credit").hidden = limitReached;
    node("subscription-complete-credit-limit").hidden = !limitReached;
    node("subscription-complete-code").textContent = referral.code;
    node("subscription-complete-message").textContent = "";
    completion.showModal();
  }

  function stopBillingWatch() {
    if (billingTimer !== null) clearTimeout(billingTimer);
    billingTimer = null;
    billingWatchUntil = 0;
  }

  function renderGuide(account) {
    const guide = !!pendingSong;
    const ready = guide && entitled();
    node("subscription-guide").hidden = !guide;
    node("subscription-guide-footer").hidden = !guide;
    const completeButton = node("subscription-complete-continue");
    completeButton.textContent = t(guide ? "继续点歌" : "完成");
    completeButton.disabled = guide && (busy || !ready);
    if (!guide) return;
    const step = ready ? 2 : account ? 1 : 0;
    node("subscription-guide-steps").hidden = localOnly;
    ["login", "billing", "ready"].forEach((name, index) => {
      const item = node(`subscription-guide-${name}`);
      if (index === step) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
      item.dataset.complete = String(index < step);
    });
    node("subscription-guide-instruction").hidden = !localOnly || ready;
    node("subscription-guide-instruction").textContent = localOnly && !ready
      ? t(publicAccess?.reason === "signed_out" ? "请在 Mac 上用邮箱登录，然后点击“检查订阅”。"
        : "在 Mac 上开始体验或订阅后，点击“检查订阅”。") : "";
    node("subscription-guide-check").hidden = !localOnly || ready;
    node("subscription-guide-check").disabled = busy || !!activeRefresh;
    node("subscription-guide-check").textContent = activeRefresh ? t("正在检查…") : t("检查订阅");
    node("subscription-guide-continue").hidden = !ready;
    node("subscription-guide-continue").disabled = busy;
  }

  function render() {
    node("settings-close").disabled = !!pendingSong?.running;
    const commercial = state?.edition === "commercial";
    const account = emailAccount();
    const subscription = account ? state.subscription || {} : {};
    const showLogin = commercial && !account && !localOnly;
    const canLogin = !!state?.cloud_configured && !!state?.email_login_configured;
    const error = statusError || state?.error;
    const trial = subscription.cardless_trial || {};
    const cardless = subscription.status === "cardless_trial";
    const billingStatus = subscription.billing_status || subscription.status || "none";
    const trialExpired = !entitled() && Number.isFinite(trial.expires_at) && trial.expires_at * 1000 <= Date.now();
    const canCheckout = account && (!subscription.entitled || cardless)
      && ["none", "canceled", "incomplete_expired", "cardless_trial"].includes(billingStatus);
    const prepaid = subscription.status === "prepaid";
    const wallet = showWallet() && (canCheckout || (prepaid && !pendingSong));
    const canStartTrial = account && !subscription.entitled && trial.eligible === true;
    const showTrial = account && (canStartTrial || trial.eligible === false);
    const yearlyAvailable = Array.isArray(state?.plans) && state.plans.some((plan) => plan?.id === "yearly");
    if (!yearlyAvailable) selectedPlan = "monthly";
    const input = node("subscription-promotion-code");
    const canUseCode = canCheckout || wallet;
    if (!canUseCode || offer?.account !== state?.account?.id || offer?.code !== input.value.trim()) offer = null;
    if (!canUseCode) {
      node("subscription-promotion").open = false;
      input.value = "";
    }
    node("subscription-promotion").hidden = !canUseCode;
    input.disabled = !state?.billing_configured;
    node("subscription-offer").hidden = !offer;
    node("subscription-redeem").textContent = offer ? t("移除") : t("使用");
    node("subscription-redeem").disabled = busy || !state?.billing_configured;
    const checkoutTrial = offer?.kind === "discount" && Number.isInteger(offer.trial_days)
      ? offer.trial_days > 0 : subscription.checkout_trial_eligible === true;
    const free = offer?.kind === "free";
    const referralOffer = offer?.kind === "referral";
    const prices = offer?.prices;
    if (prices && (prices[selectedPlan] == null || (prepaid && prices[selectedPlan] === 0))) {
      selectedPlan = prices.monthly > 0 || (!prepaid && prices.monthly === 0) ? "monthly" : "yearly";
    }
    node("subscription-year-saving").hidden = !!prices;
    const cardOnly = free || prices?.[selectedPlan] === 0;
    node("subscription-billing-options").hidden = !canCheckout && !wallet;
    node("subscription-billing-heading").hidden = wallet || !(checkoutTrial || free || referralOffer);
    node("subscription-billing-heading").textContent = free ? t("永久免费，无需绑卡。")
      : referralOffer ? t("30 天免费体验，然后：") : checkoutTrial ? t("7 天免费体验，然后：") : "";
    const terms = node("subscription-terms");
    terms.textContent = !prepaid && offer?.duration === "once" ? t("订阅仅首期优惠，之后按原价续费。")
      : !prepaid && offer?.duration === "repeating" ? t("订阅前 {0} 个月享优惠，之后按原价续费。", [offer.months]) : "";
    terms.hidden = !terms.textContent;
    node("subscription-plan-step").hidden = !wallet;
    node("subscription-billing-options").classList.toggle("has-wallet", wallet);
    node("subscription-payments").hidden = !wallet;
    for (const method of ["wechat", "alipay"]) {
      const button = node(`subscription-${method}`);
      button.hidden = !wallet || subscription[`${method}_available`] !== true;
      button.disabled = button.hidden || busy || cardOnly || !state?.billing_configured;
    }
    node("subscription-card").hidden = node("subscription-card-row").hidden = !canCheckout;
    node("subscription-card").disabled = !wallet || !canCheckout || busy || !state?.billing_configured;
    if (wallet) {
      const days = selectedPlan === "yearly" ? 365 : 30;
      node("subscription-duration").textContent = prepaid ? `从到期日顺延 ${days} 天` : `购买 ${days} 天`;
      node("subscription-bonus").hidden = !checkoutTrial || cardOnly;
      node("subscription-bonus-days").textContent = referralOffer ? "首购赠 30 天" : "首购赠 7 天";
      node("subscription-no-renewal").hidden = cardOnly;
      if (cardOnly) node("subscription-duration").textContent = free ? "无需付款，请在下方确认开通" : "此优惠仅适用于银行卡订阅";
      node("subscription-card").textContent = free ? "确认开通" : "银行卡";
      const renewal = selectedPlan === "yearly" ? "按年自动续费" : "按月自动续费";
      node("subscription-card-note").textContent = free ? t("永久免费，无需绑卡。")
        : referralOffer ? `免费试用 30 天，之后${renewal}` : checkoutTrial
        ? `免费试用 7 天，之后${renewal}` : `${renewal}，可随时取消`;
    }
    ["monthly", "yearly"].forEach((plan) => {
      const button = node(`subscription-checkout-${plan}`);
      const available = plan === "monthly" || yearlyAvailable;
      button.hidden = (!canCheckout && !wallet) || !available;
      const amount = prices?.[plan];
      node(`subscription-old-${plan}`).hidden = amount == null;
      node(`subscription-price-${plan}`).textContent = priceLabel(amount ?? (plan === "monthly" ? 990 : 9900));
      button.disabled = busy || button.hidden || !state?.billing_configured || (!!prices && amount == null)
        || (prepaid && amount === 0);
      if (wallet) button.setAttribute("aria-pressed", String(selectedPlan === plan));
      else button.removeAttribute("aria-pressed");
    });
    node("subscription-heading").textContent = showLogin ? t("登录") : t("账号与订阅");
    node("subscription-login-form").hidden = !showLogin;
    node("subscription-email").disabled = busy || (!canLogin && !transientErrors.has(error));
    renderHumanVerification(showLogin && canLogin && !!state.turnstile_site_key && !sendingCode
      && node("settings").open && !panel.hidden && document.visibilityState !== "hidden" && Date.now() >= resendAt);
    node("subscription-send-code").disabled = busy || !canLogin || !humanToken || Date.now() < resendAt;
    const seconds = Math.max(0, Math.ceil((resendAt - Date.now()) / 1000));
    node("subscription-send-code").textContent = seconds ? t("{0} 秒后重新获取", [seconds]) : challenge ? t("重新获取验证码") : t("获取验证码");
    node("subscription-code-step").hidden = !showLogin || !challenge;
    node("subscription-code").disabled = busy || !challenge;
    node("subscription-code").required = !!challenge;
    node("subscription-code-note").textContent = challenge ? t("验证码已发送至 {0}，10 分钟内有效。", [challenge.email]) : "";
    node("subscription-login").disabled = busy || !challenge;
    node("subscription-actions").hidden = localOnly || (!account && !error);
    node("subscription-trial").hidden = !showTrial || prepaid;
    node("subscription-trial-start").hidden = !showTrial || prepaid;
    node("subscription-trial-start").disabled = busy || !state?.billing_configured || !canStartTrial;
    const compactTrial = canStartTrial && wallet;
    node("subscription-trial-heading").hidden = compactTrial;
    node("subscription-trial-start").textContent = compactTrial ? "试用 24 小时"
      : canStartTrial ? t("开始试用") : cardless && entitled() ? t("试用中") : t("已试用");
    node("subscription-portal").hidden = !account || canCheckout || prepaid;
    node("subscription-portal").disabled = busy || !state?.billing_configured;
    // A rejected or malformed saved login can still be forgotten on this Mac.
    node("subscription-logout").hidden = !account
      && !(commercial && !localOnly && state.credential_present && state.error === "invalid_credential");
    node("subscription-logout").disabled = busy;
    node("subscription-refresh").hidden = localOnly || (!account && !error);
    node("subscription-refresh").disabled = busy || !!activeRefresh;
    node("subscription-refresh").textContent = activeRefresh ? t("正在检查…") : account && !error ? t("检查订阅") : t("重试");
    node("subscription-account-email").hidden = !account;
    node("subscription-account-email").textContent = account ? state.account.email : "";
    const referral = subscription.referral;
    node("subscription-referral").hidden = !referral?.code || canCheckout;
    node("subscription-referral-code").textContent = referral?.code || "";
    node("subscription-referral-progress").textContent = !referral?.code ? ""
      : referral.rewarded >= referral.limit ? t("近 12 个月已获得 {0} 次奖励，达到上限。朋友仍可免费 30 天。", [referral.limit])
      : t("近 12 个月已获得 {0}/{1} 次奖励。", [referral.rewarded, referral.limit]);
    node("subscription-message").hidden = !node("subscription-message").textContent;
    node("subscription-summary").hidden = !error && (canCheckout && !cardless && !trialExpired
      || commercial && !account && !!state.cloud_configured);
    node("subscription-details").textContent = "";
    node("subscription-details").hidden = true;
    renderGuide(account);
    if (trialTimer !== null) clearTimeout(trialTimer);
    trialTimer = account && cardless && entitled() ? setTimeout(() => {
      trialTimer = null;
      render();
      refresh();
    }, Math.max(1, trial.expires_at * 1000 - Date.now())) : null;
    if (resendTimer !== null) clearTimeout(resendTimer);
    resendTimer = seconds ? setTimeout(() => { resendTimer = null; render(); }, 1000) : null;
    if (localOnly) {
      node("subscription-summary").textContent = errors.subscription_local_only;
      node("subscription-details").textContent = "";
      return;
    }
    if (!state) {
      node("subscription-summary").textContent = error ? (errors[error] || t("订阅服务暂时不可用。")) : t("正在读取订阅状态。");
      return;
    }
    const extended = subscription.status === "trialing" && subscription.reward_extended === true;
    const labels = { prepaid: t("会员已生效，到期不自动续费"), active: t("订阅已生效"), trialing: extended ? t("订阅已生效") : t("免费试用中"), cardless_trial: t("24 小时体验中"), past_due: t("付款未完成，请更新付款方式"), canceled: t("订阅已结束"), unpaid: t("付款未完成"), incomplete: t("订阅付款尚未完成"), incomplete_expired: t("订阅付款已过期"), paused: t("订阅已暂停"), none: t("尚未订阅") };
    node("subscription-summary").textContent = error ? (errors[error] || t("订阅服务暂时不可用。"))
      : !state.cloud_configured ? errors.cloud_unconfigured
      : !account ? t("尚未登录") : trialExpired ? t("24 小时体验已结束，可开通订阅") : labels[subscription.status] || t("正在确认订阅");
    const details = [];
    if (!account && !canLogin && !error && state.cloud_configured) details.push(errors.email_login_unavailable);
    if (account && state.billing_configured === false && !error) details.push(errors.billing_unconfigured);
    const periodEnd = subscription.status === "trialing" ? subscription.trial_end || subscription.current_period_end : subscription.current_period_end;
    if (periodEnd) {
      const date = new Date(typeof periodEnd === "number" ? periodEnd * 1000 : periodEnd);
      const label = cardless ? t("体验至") : (prepaid || subscription.cancel_at_period_end) ? t("可使用至")
        : extended ? t("下次续费日期") : subscription.status === "trialing" ? t("免费试用至") : t("本期订阅至");
      const locale = window.karahimeI18n?.language() === "en" ? "en-US" : "zh-CN";
      if (!Number.isNaN(date.getTime())) details.push(`${label} ${(cardless || prepaid) ? date.toLocaleString(locale, { hour12: false }) : date.toLocaleDateString(locale)}`);
    }
    if (extended) details.push(t("已包含好友推荐奖励。"));
    if (subscription.cancel_at_period_end) details.push(t("自动续费已取消。"));
    node("subscription-details").textContent = details.join(" ");
    node("subscription-details").hidden = details.length === 0;
  }

  function applyStatus(result) {
    statusError = result.error || null;
    // Keep editable data across temporary failures, never across sign-out.
    if (transientErrors.has(statusError) && state && !state.error
        && result.credential_present === state.credential_present) return;
    if (state?.account?.id !== result.account?.id) node("subscription-promotion-code").value = "";
    state = result;
    if (checkoutCode && checkoutConfirmed()) {
      const input = node("subscription-promotion-code");
      if (input.value.trim() === checkoutCode) {
        input.value = "";
        offer = null;
        node("subscription-promotion").open = false;
      }
      checkoutCode = null;
    }
  }

  function handleSessionError(code) {
    if (code === "subscription_local_only") {
      localOnly = true;
      state = null;
    } else if (state && (code === "invalid_credential" || code === "account_required")) {
      state = { ...state, account_ready: false, account: null, subscription: null, error: code };
      statusError = code;
    }
  }

  async function perform(operation, message = "") {
    if (busy) return;
    activeRefresh = null;
    busy = true;
    node("subscription-message").textContent = t("正在处理…");
    render();
    try {
      const result = await operation();
      if (result?.edition) applyStatus(result);
      node("subscription-message").textContent = result?.error ? "" : message;
    } catch (error) {
      if (error.code === "invalid_promotion_code") offer = null;
      if (error.code === "trial_already_used" && state?.subscription?.cardless_trial) {
        state.subscription.cardless_trial.eligible = false;
      }
      handleSessionError(error.code);
      node("subscription-message").textContent = statusError === error.code ? "" : error.message;
    } finally {
      busy = false;
      render();
      showCheckoutCompletion();
    }
  }

  // A foreground action supersedes an outstanding read, even if the read finishes last.
  async function refresh() {
    if (busy || activeRefresh) return;
    const read = {};
    activeRefresh = read;
    render();
    try {
      if (!localOnly) {
        try {
          const result = await request("");
          if (activeRefresh !== read) return;
          applyStatus(result);
          if (!result.error && !challenge) node("subscription-message").textContent = "";
          return;
        } catch (error) {
          if (activeRefresh !== read) return;
          if (error.code !== "subscription_local_only") throw error;
          handleSessionError(error.code);
        }
      }
      if (pendingSong) {
        const result = await request("/access");
        if (activeRefresh === read) {
          publicAccess = result;
          node("subscription-message").textContent = "";
        }
      }
    } catch (error) {
      if (activeRefresh !== read) return;
      statusError = error.code || "cloud_unavailable";
      handleSessionError(statusError);
      if (!transientErrors.has(statusError) && state?.error !== statusError) state = null;
      if (localOnly) node("subscription-message").textContent = error.message;
    } finally {
      if (activeRefresh === read) {
        activeRefresh = null;
        render();
        showCheckoutCompletion();
      }
    }
  }

  function scheduleBillingCheck() {
    const waitingForAccess = pendingSong && !entitled();
    const waitingForCheckout = checkoutAccountId && !checkoutConfirmed()
      && (pendingSong || subscriptionSettingsOpen());
    if ((!waitingForAccess && !waitingForCheckout) || Date.now() >= billingWatchUntil) {
      stopBillingWatch();
      return;
    }
    const timer = setTimeout(async () => {
      await refresh();
      // A second checkout may have replaced this watch while the read was pending.
      if (billingTimer === timer) scheduleBillingCheck();
    }, 5000);
    billingTimer = timer;
  }

  const openBilling = (path, message, body = {}) => perform(async () => {
    const result = await request(path, body);
    const checkoutOpened = path === "/checkout" && result.opened === true;
    if (checkoutOpened) {
      checkoutAccountId = state.account.id;
      checkoutCode = body.promotion_code || null;
      checkoutPreviousEnd = state.subscription?.status === "prepaid" ? state.subscription.current_period_end : 0;
    }
    if (pendingSong || checkoutOpened) {
      stopBillingWatch();
      billingWatchUntil = Date.now() + 5 * 60 * 1000;
      scheduleBillingCheck();
    }
    return result;
  }, message);

  function dismissGuide() {
    stopBillingWatch();
    if (!pendingSong || pendingSong.running) return;
    const song = pendingSong;
    pendingSong = null;
    render();
    song.reject(new Error(t("已取消点歌。")));
  }

  window.karahimeSubscription = {
    requireForSong(operation) {
      if (pendingSong) return Promise.reject(new Error(t("请先完成当前的订阅引导。")));
      return new Promise((resolve, reject) => {
        publicAccess = null;
        pendingSong = { operation, resolve, reject, running: false };
        render();
        window.dispatchEvent(new CustomEvent("karahime:subscription-guide-open"));
        refresh();
      });
    },
  };
  window.addEventListener("karahime:subscription-guide-close", dismissGuide);
  node("settings").addEventListener("cancel", (event) => {
    if (pendingSong?.running) event.preventDefault();
  });
  node("subscription-guide-check").addEventListener("click", refresh);
  async function continuePendingSong() {
    if (!pendingSong || busy || !entitled()) return;
    const song = pendingSong;
    song.running = true;
    activeRefresh = null;
    busy = true;
    render();
    try {
      const result = await song.operation();
      pendingSong = null;
      stopBillingWatch();
      window.dispatchEvent(new CustomEvent("karahime:subscription-guide-finish"));
      song.resolve(result);
    } catch (error) {
      song.running = false;
      if (error.status === 402) {
        publicAccess = null;
        if (state?.subscription) state = { ...state, subscription: { ...state.subscription, entitled: false } };
        node("subscription-message").textContent = t("订阅状态已变化，请检查后再继续点歌。");
        window.dispatchEvent(new CustomEvent("karahime:subscription-guide-open"));
      } else {
        pendingSong = null;
        stopBillingWatch();
        window.dispatchEvent(new CustomEvent("karahime:subscription-guide-finish"));
        song.reject(error);
      }
    } finally {
      busy = false;
      render();
    }
  }
  node("subscription-guide-continue").addEventListener("click", continuePendingSong);
  node("subscription-complete-close").addEventListener("click", () => completion.close());
  node("subscription-complete-continue").addEventListener("click", () => {
    completion.close();
    return continuePendingSong();
  });
  const checkAfterReturn = () => {
    render();
    if (!challenge && document.visibilityState !== "hidden"
        && (subscriptionSettingsOpen() || pendingSong && billingWatchUntil > Date.now())) refresh();
  };
  window.addEventListener("focus", checkAfterReturn);
  document.addEventListener("visibilitychange", checkAfterReturn);
  const sendCode = () => {
    if (busy || !humanToken || !node("subscription-email").reportValidity() || Date.now() < resendAt) return;
    const email = node("subscription-email").value.trim();
    const turnstileToken = humanToken;
    clearHumanVerification();
    sendingCode = true;
    return perform(async () => {
      try {
        const result = await request("/email/start", { email, turnstile_token: turnstileToken,
          language: window.karahimeI18n?.language() === "en" ? "en" : "zh" });
        challenge = { id: result.challenge_id, email };
        node("subscription-code").value = "";
        resendAt = Date.now() + result.resend_after * 1000;
        return result;
      } finally { sendingCode = false; }
    }, t("请查收验证码；未收到时请检查垃圾邮件。"));
  };
  node("subscription-refresh").addEventListener("click", refresh);
  node("subscription-send-code").addEventListener("click", sendCode);
  node("subscription-email").addEventListener("input", () => {
    if (challenge && node("subscription-email").value.trim() !== challenge.email) resetChallenge();
    render();
  });
  node("subscription-human-retry").addEventListener("click", () => {
    clearHumanVerification();
    render();
  });
  node("subscription-login-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!challenge) return sendCode();
    if (!node("subscription-code").reportValidity()) return;
    const code = node("subscription-code").value.trim();
    return perform(async () => {
      const result = await request("/email/verify", { challenge_id: challenge.id, code });
      node("subscription-code").value = "";
      resetChallenge();
      return result;
    }, t("登录成功。"));
  });
  node("subscription-trial-start").addEventListener("click", () => {
    if (!emailAccount() || !state.billing_configured || state.subscription?.cardless_trial?.eligible !== true) return;
    return perform(() => request("/trial/start", {}), t("24 小时试用已开始。"));
  });
  ["monthly", "yearly"].forEach((plan) => {
    const button = node(`subscription-checkout-${plan}`);
    button.addEventListener("click", () => {
      if (!emailAccount() || button.hidden || button.disabled) return;
      if (showWallet()) {
        selectedPlan = plan;
        render();
        return;
      }
      return checkout(plan);
    });
  });
  for (const method of ["wechat", "alipay", "card"]) {
    const button = node(`subscription-${method}`);
    button.addEventListener("click", () => {
      if (!emailAccount() || !showWallet() || button.hidden || button.disabled) return;
      return checkout(selectedPlan, method === "wechat" ? "wechat_pay" : method);
    });
  }
  function previewCode(plan) {
    const code = node("subscription-promotion-code").value.trim();
    const account = state.account.id;
    selectedPlan = plan;
    return perform(async () => {
      const result = await request("/promotion", { promotion_code: code, plan });
      if (state.subscription.status === "prepaid" && result.kind !== "referral"
          && !Object.values(result.prices || {}).some(amount => amount > 0)) {
        throw new Error(t("此码不适用于续购月卡或年卡。"));
      }
      offer = { ...result, account, code };
      node("subscription-promotion").open = true;
    });
  }

  function checkout(plan, method = "card") {
    const code = node("subscription-promotion-code").value.trim();
    if (code && offer?.code !== code) return previewCode(plan);
    const body = { plan };
    if (code) body.promotion_code = code;
    if (method !== "card") body.method = method;
    return openBilling("/checkout", method === "card" ? t("已打开订阅页面，完成后回到这里即可。")
      : "已打开付款页面，完成后回到这里即可。", body);
  }

  node("subscription-promotion-code").addEventListener("input", () => {
    if (offer) render();
  });
  node("subscription-promotion-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = node("subscription-promotion-code");
    if (node("subscription-promotion").hidden || !emailAccount() || !input.reportValidity() || !input.value.trim()) return;
    if (offer) {
      input.value = "";
      render();
      return;
    }
    return previewCode(selectedPlan);
  });
  async function copyReferral(code, message) {
    if (!code) return;
    try {
      await navigator.clipboard.writeText(t("我在用 KaraHime 在家唱 K。下载：https://karahime.space/ 。登录后在“设置 → 订阅 → 有优惠码或推荐码？”输入 {0}，首次绑卡订阅可试用 30 天，首购月卡或年卡可多用 30 天。", [code]));
      message.textContent = t("邀请已复制，发给朋友即可。");
    } catch {
      message.textContent = t("无法复制，请选中上方推荐码手动复制。");
    }
  }
  node("subscription-referral-copy").addEventListener("click", async () => {
    await copyReferral(state?.subscription?.referral?.code, node("subscription-message"));
    render();
  });
  node("subscription-complete-copy").addEventListener("click", () =>
    copyReferral(node("subscription-complete-code").textContent, node("subscription-complete-message")));
  node("subscription-portal").addEventListener("click", () => openBilling("/portal", t("已打开 Stripe 订阅管理。")));
  node("subscription-logout").addEventListener("click", () => perform(async () => {
    stopBillingWatch();
    const result = await request("/logout", {});
    checkoutAccountId = null;
    checkoutCode = null;
    state = { ...state, account_ready: false, credential_present: false, account: null, subscription: null, error: null };
    statusError = null;
    resetChallenge();
    node("subscription-email").value = "";
    return result;
  }, t("已退出登录。")));
  const observer = new MutationObserver(() => {
    render();
    if (node("settings").open && !panel.hidden && !busy) refresh();
  });
  observer.observe(panel, { attributes: true, attributeFilter: ["hidden"] });
  observer.observe(node("settings"), { attributes: true, attributeFilter: ["open"] });
  window.addEventListener("karahime:languagechange", () => {
    clearHumanVerification();
    node("subscription-message").textContent = "";
    node("subscription-complete-message").textContent = "";
    render();
  });
  render();
})();
