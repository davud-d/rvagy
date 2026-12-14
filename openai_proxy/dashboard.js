"use strict";
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };

  const I18N = {
    en: {
      dashboard: "dashboard",
      stat_tokens: "tokens today",
      stat_cache: "cache reuse",
      stat_requests: "requests today",
      stat_journal: "journal",
      sub_prompt: "prompt",
      sub_completion: "completion",
      sub_reused: "reused",
      sub_ok: "ok",
      sub_errors: "failed",
      cache_reported_note: "reported by the backend",
      cache_estimated_note: "estimated from the previous request",
      last_request: "last request",
      never: "no requests yet",
      now: "just now",
      stat_tokens_tip: "prompt + completion for the current local day",
      stat_cache_tip: "cache reads reported by the backend, otherwise the prefix shared with the previous request",
      daily: "tokens per day",
      last_days: "last 14 days",
      legend_reused: "reused",
      legend_new: "new",
      legend_completion: "completion",
      tokens_label: "tokens",
      requests_word_one: "request",
      requests_word_many: "requests",
      quota: "quota",
      quota_note: "from agy usage",
      quota_unavailable: "quota is not available",
      quota_mock_hint: "mock mode: restart the server without --mock to read account limits",
      quota_error: "could not read the quota",
      weekly: "weekly",
      five_hours: "5 h",
      resets_in: "resets in {when}",
      resets_soon: "resets soon",
      no_reset: "no reset time",
      remaining_tip: "remaining",
      used_label: "used",
      unit_d: " d",
      unit_h: " h",
      unit_min: " min",
      unit_s: " s",
      unit_ms: " ms",
      requests: "requests",
      newest_first: "newest first",
      search: "search prompts and models",
      all_models: "all models",
      filter_all: "all",
      filter_errors: "failed",
      shown: "{shown} of {total}",
      empty_title: "no requests yet",
      empty_hint: "send a chat completion and it will show up here",
      empty_proxy_hint: "the journal is off in upstream proxy mode",
      empty_curl: "or try it with curl",
      nothing_title: "nothing matches",
      nothing_hint: "try another search or clear the filters",
      clear_filters: "clear filters",
      col_time: "time",
      col_model: "model",
      col_tokens: "tokens",
      col_latency: "latency",
      col_status: "status",
      copy: "copy",
      copied: "copied",
      close: "close",
      request: "request",
      usage: "usage",
      detail_system: "system prompt",
      detail_user: "user prompt",
      detail_response: "response",
      detail_reasoning: "reasoning",
      detail_tools: "tool calls",
      detail_full_prompt: "full prompt",
      detail_error: "error",
      not_set: "not set",
      not_reported: "not reported",
      reported: "reported",
      estimated: "estimated",
      estimated_note: "approximate: shared prefix with the previous request, about 4 characters per token",
      cached_note: "the backend did not report a cache hit for this request",
      error_code: "code",
      usage_prompt: "prompt",
      usage_cached: "cache read",
      usage_matched: "matched previous",
      usage_new: "new",
      usage_completion: "completion",
      usage_reasoning: "reasoning",
      usage_total: "total",
      usage_latency: "latency",
      status_ok: "ok",
      status_error: "error",
      status_aborted: "aborted",
      streamed: "streamed",
      live_pause: "pause live updates",
      live_resume: "resume live updates",
      refresh: "refresh",
      load_error: "could not load the dashboard",
      loading: "loading…",
      auth_title: "api key required",
      auth_hint: "this server runs with --api-key; enter it once, it stays in this tab",
      auth_placeholder: "api key",
      auth_submit: "unlock",
      auth_error: "that key was rejected",
      mode_antigravity: "live bridge",
      mode_mock: "mock",
      mode_proxy: "proxy",
      journal: "journal",
      memory_only: "in memory only",
      version: "version",
      models: "models",
      models_hint: "click a line to copy",
      models_search: "filter models",
      models_empty: "no models to show",
      models_unavailable: "could not load the model list",
      base_url: "base url",
    },
    ru: {
      dashboard: "дашборд",
      stat_tokens: "токены сегодня",
      stat_cache: "попадания в кэш",
      stat_requests: "запросы сегодня",
      stat_journal: "журнал",
      sub_prompt: "запрос",
      sub_completion: "ответ",
      sub_reused: "повтор",
      sub_ok: "успешно",
      sub_errors: "с ошибкой",
      cache_reported_note: "по данным бэкенда",
      cache_estimated_note: "оценка по предыдущему запросу",
      last_request: "последний запрос",
      never: "запросов пока нет",
      now: "только что",
      stat_tokens_tip: "prompt + completion за текущие местные сутки",
      stat_cache_tip: "попадания, о которых сообщил бэкенд, иначе — общий префикс с предыдущим запросом",
      daily: "токены по дням",
      last_days: "последние 14 дней",
      legend_reused: "повтор",
      legend_new: "новые",
      legend_completion: "ответ",
      tokens_label: "токенов",
      requests_word_one: "запрос",
      requests_word_few: "запроса",
      requests_word_many: "запросов",
      quota: "квоты",
      quota_note: "из agy usage",
      quota_unavailable: "квоты недоступны",
      quota_mock_hint: "мок-режим: запусти сервер без --mock, чтобы читать лимиты аккаунта",
      quota_error: "не удалось прочитать квоты",
      weekly: "неделя",
      five_hours: "5 ч",
      resets_in: "сброс через {when}",
      resets_soon: "сброс скоро",
      no_reset: "время сброса неизвестно",
      remaining_tip: "осталось",
      used_label: "использовано",
      unit_d: " д",
      unit_h: " ч",
      unit_min: " мин",
      unit_s: " с",
      unit_ms: " мс",
      requests: "запросы",
      newest_first: "сначала новые",
      search: "поиск по промптам и моделям",
      all_models: "все модели",
      filter_all: "все",
      filter_errors: "с ошибкой",
      shown: "{shown} из {total}",
      empty_title: "запросов пока нет",
      empty_hint: "отправь chat completion — он появится здесь",
      empty_proxy_hint: "в режиме прокси журнал не пишется",
      empty_curl: "или попробуй curl",
      nothing_title: "ничего не найдено",
      nothing_hint: "измени поиск или сбрось фильтры",
      clear_filters: "сбросить фильтры",
      col_time: "время",
      col_model: "модель",
      col_tokens: "токены",
      col_latency: "задержка",
      col_status: "статус",
      copy: "копировать",
      copied: "скопировано",
      close: "закрыть",
      request: "запрос",
      usage: "расход",
      detail_system: "системный промпт",
      detail_user: "промпт пользователя",
      detail_response: "ответ модели",
      detail_reasoning: "рассуждение",
      detail_tools: "вызовы инструментов",
      detail_full_prompt: "весь промпт",
      detail_error: "ошибка",
      not_set: "не задан",
      not_reported: "не сообщено",
      reported: "сообщено",
      estimated: "оценка",
      estimated_note: "приблизительно: общий префикс с предыдущим запросом, около 4 символов на токен",
      cached_note: "бэкенд не сообщил попадание в кэш для этого запроса",
      error_code: "код",
      usage_prompt: "prompt",
      usage_cached: "из кэша",
      usage_matched: "совпало с прошлым",
      usage_new: "новые",
      usage_completion: "ответ",
      usage_reasoning: "рассуждение",
      usage_total: "всего",
      usage_latency: "задержка",
      status_ok: "ок",
      status_error: "ошибка",
      status_aborted: "прервано",
      streamed: "стрим",
      live_pause: "остановить обновление",
      live_resume: "возобновить обновление",
      refresh: "обновить",
      load_error: "не удалось загрузить дашборд",
      loading: "загружаю…",
      auth_title: "нужен api-ключ",
      auth_hint: "сервер запущен с --api-key; введи ключ один раз, он останется во вкладке",
      auth_placeholder: "api-ключ",
      auth_submit: "открыть",
      auth_error: "ключ не подошёл",
      mode_antigravity: "живой мост",
      mode_mock: "mock",
      mode_proxy: "прокси",
      journal: "журнал",
      memory_only: "только в памяти",
      version: "версия",
      models: "модели",
      models_hint: "клик по строке копирует",
      models_search: "фильтр по моделям",
      models_empty: "моделей нет",
      models_unavailable: "не удалось загрузить список моделей",
      base_url: "base url",
    },
  };

  const ICONS = {
    pause: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M9 5v14M15 5v14"/></svg>',
    play: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5l11 7-11 7z"/></svg>',
  };

  const GEMINI_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2l2.4 7.6L22 12l-7.6 2.4L12 22l-2.4-7.6L2 12l7.6-2.4z" fill="currentColor"/></svg>';
  const CLAUDE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><g stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6L5.6 18.4"/></g></svg>';
  const GENERIC_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8" fill="none" stroke="currentColor" stroke-width="2"/></svg>';
  const EMPTY_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M4 19V9M10 19V5M16 19v-7M22 19H2"/></svg>';

  function initialLang() {
    const saved = localStorage.getItem("rvagy.lang");
    if (saved === "ru" || saved === "en") return saved;
    return (navigator.language || "en").toLowerCase().startsWith("ru") ? "ru" : "en";
  }

  const state = {
    lang: initialLang(),
    live: true,
    data: null,
    limits: null,
    filters: { q: "", model: "", status: "" },
    apiKey: sessionStorage.getItem("rvagy.key") || "",
    drawerOpen: false,
    currentId: null,
    modelIds: null,
    lastFocus: null,
  };

  let locale = "en-GB";
  let numFmt, pctFmt, clockFmt, dayFmt, absFmt, relFmt, secFmt;
  function rebuildFormatters() {
    locale = state.lang === "ru" ? "ru-RU" : "en-GB";
    numFmt = new Intl.NumberFormat(locale);
    pctFmt = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
    secFmt = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
    clockFmt = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    dayFmt = new Intl.DateTimeFormat(locale, { day: "numeric", month: "short" });
    absFmt = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "medium" });
    relFmt = new Intl.RelativeTimeFormat(locale, { numeric: "auto", style: "short" });
  }

  function t(key, vars) {
    const dict = I18N[state.lang] || I18N.en;
    let text = dict[key] !== undefined ? dict[key] : (I18N.en[key] !== undefined ? I18N.en[key] : key);
    if (vars) {
      for (const [name, value] of Object.entries(vars)) text = text.split("{" + name + "}").join(String(value));
    }
    return text;
  }

  function num(value) { return numFmt.format(Number(value) || 0); }

  function countLabel(count, base) {
    const n = Number(count) || 0;
    if (state.lang === "ru") {
      const mod10 = n % 10;
      const mod100 = n % 100;
      let form = "many";
      if (mod10 === 1 && mod100 !== 11) form = "one";
      else if (mod10 >= 2 && mod10 <= 4 && !(mod100 >= 12 && mod100 <= 14)) form = "few";
      const word = t(base + "_" + form);
      return word ? num(n) + " " + word : "";
    }
    return num(n) + " " + t(base + (n === 1 ? "_one" : "_many"));
  }

  function formatPercent(value) {
    const rounded = Math.round((Number(value) || 0) * 10) / 10;
    return pctFmt.format(rounded) + "%";
  }

  function rel(seconds) {
    const ts = Number(seconds);
    if (!Number.isFinite(ts)) return "";
    const diff = ts * 1000 - Date.now();
    const abs = Math.abs(diff);
    if (abs < 45_000) return t("now") || "now";
    const units = [["day", 86_400_000], ["hour", 3_600_000], ["minute", 60_000]];
    for (const [unit, ms] of units) {
      if (abs >= ms) return relFmt.format(Math.round(diff / ms), unit);
    }
    return relFmt.format(Math.round(diff / 1000), "second");
  }

  function absTime(seconds) {
    const ts = Number(seconds);
    if (!Number.isFinite(ts)) return "";
    return absFmt.format(new Date(ts * 1000));
  }

  function timeOfDay(seconds) {
    return clockFmt.format(new Date((Number(seconds) || 0) * 1000));
  }

  function dayLabel(dateStr) {
    const [year, month, day] = String(dateStr).split("-").map(Number);
    if (!year || !month || !day) return String(dateStr);
    return dayFmt.format(new Date(year, month - 1, day));
  }

  function duration(ms) {
    const value = Number(ms) || 0;
    if (value < 1000) return Math.round(value) + t("unit_ms");
    const seconds = value / 1000;
    if (seconds < 10) return secFmt.format(seconds) + t("unit_s");
    if (seconds < 60) return Math.round(seconds) + t("unit_s");
    return Math.round(seconds / 60) + t("unit_min");
  }

  function until(iso) {
    const ts = Date.parse(iso || "");
    if (!Number.isFinite(ts)) return null;
    const seconds = (ts - Date.now()) / 1000;
    if (seconds <= 60) return t("resets_soon");
    const days = Math.floor(seconds / 86_400);
    const hours = Math.floor((seconds % 86_400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    if (days > 0) return num(days) + t("unit_d") + " " + num(hours) + t("unit_h");
    if (hours > 0) return num(hours) + t("unit_h") + " " + num(minutes) + t("unit_min");
    return num(minutes) + t("unit_min");
  }

  async function api(path) {
    const headers = {};
    if (state.apiKey) headers["Authorization"] = "Bearer " + state.apiKey;
    const response = await fetch(path, { headers, cache: "no-store" });
    if (response.status === 401) {
      const error = new Error("unauthorized");
      error.auth = true;
      throw error;
    }
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
  }

  function showToast(message) {
    const toast = $("#toast");
    toast.textContent = message;
    toast.classList.add("show");
    clearTimeout(showToast.timer);
    showToast.timer = setTimeout(() => toast.classList.remove("show"), 4000);
  }

  // --- chrome ---------------------------------------------------------------

  function renderChrome() {
    document.documentElement.lang = state.lang;
    document.querySelectorAll("[data-i18n]").forEach(node => { node.textContent = t(node.dataset.i18n); });
    document.querySelectorAll("[data-i18n-placeholder]").forEach(node => { node.placeholder = t(node.dataset.i18nPlaceholder); node.setAttribute("aria-label", node.placeholder); });
    document.querySelectorAll("[data-i18n-title]").forEach(node => {
      const text = t(node.dataset.i18nTitle);
      node.title = text;
      node.setAttribute("aria-label", text);
    });
    document.querySelectorAll("[data-lang]").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.lang === state.lang)));

    const liveBtn = $("#liveBtn");
    liveBtn.innerHTML = state.live ? ICONS.pause : ICONS.play;
    liveBtn.title = state.live ? t("live_pause") : t("live_resume");
    liveBtn.setAttribute("aria-label", liveBtn.title);
    liveBtn.classList.toggle("off", !state.live);

    renderStatusFilter();
    renderBaseUrl();
    renderModelList();
    $("#rowHead").replaceChildren(
      el("span", null, t("col_time")),
      el("span", null, t("col_model")),
      el("span", null, t("col_tokens")),
      el("span", null, t("col_latency")),
      el("span", null, t("col_status")),
    );
  }

  function renderStatusFilter() {
    const box = $("#statusFilter");
    box.replaceChildren();
    [["", "filter_all"], ["error", "filter_errors"]].forEach(([value, key]) => {
      const button = el("button", null, t(key));
      button.type = "button";
      button.dataset.status = value;
      button.setAttribute("aria-pressed", String(state.filters.status === value));
      button.addEventListener("click", () => {
        state.filters.status = value;
        box.querySelectorAll("button").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.status === value)));
        refresh();
      });
      box.append(button);
    });
  }

  function renderMode(data) {
    const chip = $("#mode");
    const mode = data.mode || "mock";
    chip.className = "mode " + mode;
    chip.replaceChildren(el("i"), el("span", null, t("mode_" + mode) + " · " + (data.version || "")));
    chip.title = t("mode_" + mode) + " " + (data.version || "");
  }

  // --- stats ----------------------------------------------------------------

  function statSub(label, value, extraClass) {
    const node = el("span", extraClass || null);
    node.append(el("span", "k", label + " "), el("b", null, value));
    return node;
  }

  function renderStats(summary) {
    const today = summary.today || {};
    const last = summary.last_request_at;
    const reused = today.reused || 0;
    const sourceNote = (today.cache_reported || 0) > 0 ? t("cache_reported_note") : t("cache_estimated_note");

    const cards = [];
    const first = el("div", "stat");
    first.dataset.tip = t("stat_tokens_tip");
    first.append(
      el("div", "label", t("stat_tokens")),
      el("div", "value", num(today.total || 0)),
      el("div", "sub"),
    );
    first.querySelector(".sub").append(
      statSub(t("sub_prompt"), num(today.prompt || 0)),
      statSub(t("sub_completion"), num(today.completion || 0)),
    );
    cards.push(first);

    const second = el("div", "stat");
    second.dataset.tip = t("stat_cache_tip");
    second.append(
      el("div", "label", t("stat_cache")),
      el("div", "value", formatPercent(today.cache_percent || 0)),
      el("div", "sub"),
    );
    second.querySelector(".sub").append(
      statSub(t("sub_reused"), num(reused)),
      statSub(t("legend_new"), num(today.new || 0)),
      el("span", "note", sourceNote),
    );
    cards.push(second);

    const third = el("div", "stat");
    third.append(
      el("div", "label", t("stat_requests")),
      el("div", "value", num(today.requests || 0)),
      el("div", "sub"),
    );
    third.querySelector(".sub").append(
      statSub(t("sub_ok"), num(today.ok || 0)),
      statSub(t("sub_errors"), num(today.errors || 0)),
    );
    cards.push(third);

    const fourth = el("div", "stat");
    fourth.title = summary.log_path || t("memory_only");
    fourth.append(
      el("div", "label", t("stat_journal")),
      el("div", "value", num(summary.requests_total || 0)),
      el("div", "sub"),
    );
    const foot = fourth.querySelector(".sub");
    if (last) {
      const line = el("span");
      line.append(el("span", "k", t("last_request") + " "));
      const when = el("b", null, rel(last));
      when.dataset.ts = String(last);
      line.append(when);
      foot.append(line);
    } else {
      foot.append(el("span", "note", t("never")));
    }
    cards.push(fourth);

    const stats = $("#stats");
    const days = summary.days || [];
    const trends = [
      day => day.total,
      day => day.prompt ? 100 * day.reused / day.prompt : 0,
      day => day.requests,
    ];
    cards.forEach((card, index) => {
      const previous = stats.children[index]?.querySelector(".value");
      if (previous?.textContent !== $(".value", card).textContent) card.classList.add("updated");
      if (!trends[index] || !days.length) return;
      const values = days.map(trends[index]);
      const peak = Math.max(1, ...values);
      const trace = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      trace.setAttribute("class", "trace");
      trace.setAttribute("viewBox", "0 0 100 24");
      trace.setAttribute("aria-hidden", "true");
      const path = document.createElementNS(trace.namespaceURI, "path");
      path.setAttribute("d", values.map((v, i) =>
        `${i ? 'L' : 'M'}${98 * i / Math.max(1, values.length - 1) + 1} ${22 - 20 * v / peak}`
      ).join(" "));
      path.setAttribute("pathLength", "100");
      path.setAttribute("stroke-dasharray", "100 120");
      trace.append(path);
      card.append(trace);
    });
    stats.replaceChildren(...cards);
  }

  // --- quota ----------------------------------------------------------------

  function groupRank(name) {
    const text = String(name || "").toLowerCase();
    if (text.includes("gemini")) return 0;
    if (text.includes("claude")) return 1;
    return 2;
  }

  function groupIcon(name) {
    const text = String(name || "").toLowerCase();
    if (text.includes("gemini")) return { html: GEMINI_ICON, cls: "gemini" };
    if (text.includes("claude")) return { html: CLAUDE_ICON, cls: "claude" };
    return { html: GENERIC_ICON, cls: "other" };
  }

  function windowLabel(window) {
    if (window === "weekly") return t("weekly");
    if (window === "5h") return t("five_hours");
    return window || "—";
  }

  function ring(percent, tone) {
    const wrap = el("div", "ring");
    const radius = 18;
    const circumference = 2 * Math.PI * radius;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 46 46");
    svg.setAttribute("width", "44");
    svg.setAttribute("height", "44");
    svg.setAttribute("aria-hidden", "true");
    const track = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    track.setAttribute("cx", "23");
    track.setAttribute("cy", "23");
    track.setAttribute("r", String(radius));
    track.setAttribute("class", "track");
    const arc = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    arc.setAttribute("cx", "23");
    arc.setAttribute("cy", "23");
    arc.setAttribute("r", String(radius));
    arc.setAttribute("class", "arc " + tone);
    arc.setAttribute("stroke-dasharray", (circumference * Math.max(0, Math.min(100, percent)) / 100).toFixed(2) + " " + circumference.toFixed(2));
    svg.append(track, arc);
    wrap.append(svg, el("span", "pct", formatPercent(percent)));
    return wrap;
  }

  function windowCard(window) {
    const percent = Math.max(0, Math.min(100, Number(window.remaining_percent) || 0));
    const used = Math.max(0, Math.min(100, Number(window.used_percent) || 0));
    // White while there is room, gray in the middle, red only when the window
    // is nearly exhausted.
    const tone = percent < 15 ? "low" : percent < 50 ? "warn" : "ok";
    const card = el("div", "window");
    const dial = ring(percent, tone);
    if (tone === "low") dial.classList.add("low");
    card.append(dial);
    const info = el("div", "winfo");
    info.append(el("div", "wlabel", windowLabel(window.window)));
    const when = until(window.reset_at);
    const meta = el("div", "wmeta", when ? t("resets_in", { when }) : t("no_reset"));
    if (window.reset_at) meta.title = absTime(Date.parse(window.reset_at) / 1000);
    info.append(meta);
    card.append(info);
    card.dataset.tip = windowLabel(window.window) + "\n" + t("remaining_tip") + ": " + formatPercent(percent) + "\n" + t("used_label") + ": " + formatPercent(used);
    return card;
  }

  function quotaGroup(group) {
    const node = el("div", "group");
    const head = el("div", "group-head");
    const icon = groupIcon(group.name);
    const iconBox = el("div", "gicon " + icon.cls);
    iconBox.innerHTML = icon.html;
    const text = el("div", "group-text");
    text.append(el("div", "gname", group.name || "—"));
    if (group.models) {
      const sub = el("div", "gsub", group.models);
      sub.title = group.models;
      text.append(sub);
    }
    head.append(iconBox, text);
    node.append(head);
    const windows = el("div", "windows");
    (group.windows || []).forEach(window => windows.append(windowCard(window)));
    node.append(windows);
    return node;
  }

  function renderQuota(payload) {
    const body = $("#quotaBody");
    body.replaceChildren();
    $("#quotaStamp").textContent = payload && payload.available ? t("quota_note") : "";
    if (!payload || !payload.available) {
      const empty = el("div", "quota-empty");
      empty.append(el("div", "empty-title", t("quota_unavailable")));
      const hint = payload && payload.mode === "mock" ? t("quota_mock_hint") : t("quota_error");
      empty.append(el("p", null, hint));
      if (payload && payload.error && payload.error.message) {
        empty.append(el("p", "quota-error", payload.error.message));
      }
      body.append(empty);
      return;
    }
    const groups = [...(payload.groups || [])].sort((a, b) => groupRank(a.name) - groupRank(b.name));
    if (!groups.length) {
      const empty = el("div", "quota-empty");
      empty.append(el("div", "empty-title", t("quota_unavailable")), el("p", null, t("quota_error")));
      body.append(empty);
      return;
    }
    const readings = JSON.stringify(groups.map(group => group.windows?.map(w => w.remaining_percent)));
    body.classList.toggle("draw", body.dataset.readings !== readings);
    body.dataset.readings = readings;
    groups.forEach(group => body.append(quotaGroup(group)));
  }

  // --- chart ----------------------------------------------------------------

  function renderChart(summary) {
    const chart = $("#chart");
    const labels = $("#days");
    chart.replaceChildren();
    labels.replaceChildren();
    const days = summary.days || [];
    const max = Math.max(1, ...days.map(day => Number(day.total) || 0));
    const scale = 148 / max;
    const bars = el("div", chart.dataset.ready ? "bars" : "bars draw");
    chart.dataset.ready = "true";
    const todayKey = summary.today && summary.today.date;
    days.forEach(day => {
      const total = Number(day.total) || 0;
      const bar = el("div", "bar");
      if (day.date === todayKey) bar.classList.add("today");
      if (total > 0) {
        const reused = Math.min(Number(day.reused) || 0, total);
        const completion = Math.min(Number(day.completion) || 0, Math.max(0, total - reused));
        const fresh = Math.max(0, total - reused - completion);
        [[reused, "reused"], [fresh, "new"], [completion, "completion"]].forEach(([value, cls]) => {
          if (value <= 0) return;
          const segment = el("span", "bar-seg " + cls);
          segment.style.height = Math.max(2, value * scale).toFixed(1) + "px";
          bar.append(segment);
        });
      } else {
        bar.append(el("span", "bar-zero"));
      }
      bar.dataset.tip = dayLabel(day.date) + "\n" + t("tokens_label") + ": " + num(total)
        + "\n" + t("legend_reused") + ": " + num(day.reused || 0)
        + " · " + t("legend_completion") + ": " + num(day.completion || 0)
        + "\n" + countLabel(day.requests || 0, "requests_word");
      bar.style.setProperty("--delay", `${bars.childElementCount * 28}ms`);
      bar.setAttribute("role", "img");
      bar.setAttribute("aria-label", bar.dataset.tip);
      bars.append(bar);
      const label = el("span", null, day.date.slice(-2));
      label.title = dayLabel(day.date);
      if (day.date === todayKey) label.classList.add("today");
      labels.append(label);
    });
    chart.append(bars);
  }

  // --- requests -------------------------------------------------------------

  function exampleCurl() {
    if (exampleCurl.value) return Promise.resolve(exampleCurl.value);
    return api("/v1/models")
      .then(payload => (payload && payload.data && payload.data[0] && payload.data[0].id) || "claude-opus-5-5")
      .catch(() => "claude-opus-5-5")
      .then(model => {
        const body = JSON.stringify({ model, messages: [{ role: "user", content: "hello" }] });
        exampleCurl.value = "curl -s " + location.origin + "/v1/chat/completions \\\n  -H 'content-type: application/json' \\\n  -d '" + body + "'";
        return exampleCurl.value;
      });
  }

  function requestRow(record) {
    const row = el("button", "req-row");
    row.type = "button";
    row.dataset.status = record.status || "ok";
    row.setAttribute("aria-label", (record.model || "") + " " + t("status_" + (record.status || "ok")));
    row.addEventListener("click", () => openDrawer(record.id));

    const when = el("span", "when");
    when.append(el("span", "clock", timeOfDay(record.time)));
    const ago = el("span", "ago", rel(record.time));
    ago.dataset.ts = String(record.time);
    when.append(ago);
    row.append(when);

    const model = el("span", "model-line");
    const id = el("span", "model-id", record.model || "—");
    id.title = record.model || "";
    model.append(id);
    if (record.effort) model.append(el("span", "effort", record.effort));
    if (record.status && record.status !== "ok") model.append(el("span", "flag " + record.status, t("status_" + record.status)));
    row.append(model);

    const tokens = record.tokens || {};
    const total = Number(tokens.total) || 0;
    const cell = el("span", "tokens-cell");
    const line = el("span", "token-line");
    line.append(el("b", null, num(total)));
    cell.append(line);
    const bar = el("span", "tbar");
    const reused = Math.min(Number(tokens.reused) || 0, total);
    const completion = Math.min(Number(tokens.completion) || 0, Math.max(0, total - reused));
    const fresh = Math.max(0, total - reused - completion);
    [[reused, "reused"], [fresh, "new"], [completion, "completion"]].forEach(([value, cls]) => {
      if (value <= 0 || total <= 0) return;
      const segment = el("span", cls);
      segment.style.width = ((value / total) * 100).toFixed(2) + "%";
      bar.append(segment);
    });
    if (!total) bar.classList.add("empty");
    cell.append(bar);
    cell.dataset.tip = t("usage_prompt") + ": " + num(tokens.prompt || 0)
      + "\n" + t("usage_cached") + ": " + (tokens.cached == null ? t("not_reported") : num(tokens.cached))
      + "\n" + t("usage_matched") + ": " + num(tokens.matched || 0)
      + "\n" + t("usage_new") + ": " + num(tokens.new || 0)
      + "\n" + t("usage_completion") + ": " + num(tokens.completion || 0)
      + "\n" + t("usage_total") + ": " + num(total);
    row.append(cell);

    row.append(el("span", "latency", duration(record.latency_ms)));

    const status = el("span", "status");
    status.append(el("i", "dot " + (record.status || "ok")));
    status.title = t("status_" + (record.status || "ok"));
    row.append(status);
    return row;
  }

  function renderRows(payload) {
    const rows = $("#rows");
    const previous = new Set([...rows.children].map(row => row.dataset.id));
    rows.replaceChildren();
    const records = payload.data || [];
    $("#shown").textContent = t("shown", { shown: num(records.length), total: num(payload.total || 0) });
    if (records.length) {
      records.forEach((record, index) => {
        const row = requestRow(record);
        row.dataset.id = record.id;
        if (!previous.has(row.dataset.id) && index < 12) {
          row.classList.add("arriving");
          row.style.setProperty("--delay", `${index * 26}ms`);
        }
        rows.append(row);
      });
      return;
    }
    const filtered = Boolean(state.filters.q || state.filters.model || state.filters.status);
    const empty = el("div", "empty");
    const icon = el("div", "empty-icon");
    icon.innerHTML = EMPTY_ICON;
    empty.append(icon);
    if (filtered) {
      empty.append(el("h3", null, t("nothing_title")), el("p", null, t("nothing_hint")));
      const clear = el("button", "ghost", t("clear_filters"));
      clear.type = "button";
      clear.addEventListener("click", clearFilters);
      empty.append(clear);
    } else {
      empty.append(el("h3", null, t("empty_title")), el("p", null, t("empty_hint")));
      if (payload.mode === "proxy") empty.append(el("p", "note", t("empty_proxy_hint")));
      empty.append(el("div", "snippet-label", t("empty_curl")));
      const snippet = el("div", "snippet");
      const code = el("code", null, "curl …");
      const copy = el("button", "copy", t("copy"));
      copy.type = "button";
      snippet.append(code, copy);
      empty.append(snippet);
      exampleCurl().then(text => {
        code.textContent = text;
        copy.addEventListener("click", () => copyText(text, copy));
      });
    }
    rows.append(empty);
  }

  function renderModels(models) {
    const select = $("#modelFilter");
    const list = models || [];
    const signature = state.lang + ":" + list.map(model => model.id + "=" + model.requests).join("|");
    if (select.dataset.signature === signature) return;
    select.dataset.signature = signature;
    select.replaceChildren();
    const all = el("option", null, t("all_models"));
    all.value = "";
    select.append(all);
    list.forEach(model => {
      const option = el("option", null, model.id + " (" + num(model.requests) + ")");
      option.value = model.id;
      select.append(option);
    });
    select.value = state.filters.model;
    if (select.value !== state.filters.model) {
      state.filters.model = "";
      select.value = "";
    }
  }

  function modelKind(id) {
    const text = String(id || "").toLowerCase();
    if (text.includes("gemini")) return { html: GEMINI_ICON, cls: "gemini" };
    if (text.includes("claude")) return { html: CLAUDE_ICON, cls: "claude" };
    return { html: GENERIC_ICON, cls: "other" };
  }

  function renderModelList() {
    const list = $("#modelList");
    const needle = ($("#modelSearch").value || "").trim().toLowerCase();
    list.replaceChildren();
    const all = state.modelIds;
    if (all === null) {
      list.append(el("div", "models-note", t("loading")));
      $("#modelsCount").textContent = "";
      return;
    }
    if (all === false) {
      list.append(el("div", "models-note", t("models_unavailable")));
      $("#modelsCount").textContent = "";
      return;
    }
    const shown = all.filter(id => id.toLowerCase().includes(needle));
    $("#modelsCount").textContent = needle ? t("shown", { shown: num(shown.length), total: num(all.length) }) : num(all.length);
    if (!shown.length) {
      list.append(el("div", "models-note", t("models_empty")));
      return;
    }
    shown.forEach(id => {
      const row = el("button", "model-row");
      row.type = "button";
      row.title = id;
      const kind = modelKind(id);
      const icon = el("span", "gicon " + kind.cls);
      icon.innerHTML = kind.html;
      row.append(icon, el("code", null, id), el("span", "model-copy", t("copy")));
      row.addEventListener("click", () => copyText(id, row.querySelector(".model-copy")));
      list.append(row);
    });
  }

  function renderBaseUrl() {
    const url = location.origin + "/v1";
    const row = $("#baseUrlRow");
    row.replaceChildren(el("span", "model-kind-label muted", t("base_url")), el("code", null, url), el("span", "model-copy", t("copy")));
    row.onclick = () => copyText(url, row.querySelector(".model-copy"));
  }

  async function loadModels() {
    try {
      const payload = await api("/v1/models");
      state.modelIds = ((payload && payload.data) || []).map(item => item.id).filter(Boolean);
    } catch (error) {
      if (error && error.auth) {
        showLock();
        return;
      }
      if (state.modelIds === null) state.modelIds = false;
    }
    renderModelList();
  }

  function renderFooter(data) {
    const summary = data.summary || {};
    const path = summary.log_path;
    const left = $("#footLeft");
    left.textContent = t("journal") + ": " + (path || t("memory_only"));
    left.title = path || "";
    $("#footRight").textContent = "openai-proxy " + (data.version || "") + " · " + t("mode_" + (data.mode || "mock"));
  }

  let renderedSignature = "";

  function renderAll() {
    if (!state.data) return;
    // Live refresh runs every 5 s; rebuilding identical markup would drop the
    // focused row, a text selection and hover state for no reason.
    const signature = JSON.stringify([
      state.lang,
      state.data.mode,
      state.data.total,
      state.data.data,
      state.data.models,
      state.data.summary,
    ]);
    if (signature === renderedSignature) return;
    renderedSignature = signature;
    const summary = state.data.summary || {};
    renderStats(summary);
    renderChart(summary);
    renderModels(state.data.models || []);
    renderRows(state.data);
    renderFooter(state.data);
    renderMode(state.data);
  }

  function renderSkeleton() {
    const cards = Array.from({ length: 4 }, () => {
      const card = el("div", "stat");
      card.append(el("div", "sk sk-label"), el("div", "sk sk-value"), el("div", "sk sk-sub"));
      return card;
    });
    $("#stats").replaceChildren(...cards);
    $("#chart").replaceChildren(el("div", "sk sk-chart"));
    $("#days").replaceChildren();
    const rows = Array.from({ length: 6 }, () => {
      const row = el("div", "req-row skeleton-row");
      row.append(el("div", "sk"), el("div", "sk wide"), el("div", "sk"), el("div", "sk"), el("div", "sk"));
      return row;
    });
    $("#rows").replaceChildren(...rows);
  }

  // --- drawer ---------------------------------------------------------------

  function textBlock(title, text, fallback) {
    const section = el("section", "block");
    const head = el("div", "block-head");
    head.append(el("div", "block-title", title));
    section.append(head);
    if (text) {
      const copy = el("button", "copy", t("copy"));
      copy.type = "button";
      copy.addEventListener("click", () => copyText(text, copy));
      head.append(copy);
    }
    const pre = el("pre");
    pre.textContent = text || fallback || "—";
    if (!text) pre.classList.add("muted-block");
    section.append(pre);
    return section;
  }

  function detailsBlock(title, text) {
    const details = el("details", "block block-details");
    details.append(el("summary", "block-title", title));
    const pre = el("pre");
    pre.textContent = text;
    details.append(pre);
    return details;
  }

  function errorBlock(error) {
    const section = el("section", "block");
    const head = el("div", "block-head");
    head.append(el("div", "block-title", t("detail_error")));
    section.append(head);
    const pre = el("pre", "error-text");
    const lines = [];
    if (error.message) lines.push(error.message);
    if (error.code) lines.push(t("error_code") + ": " + error.code);
    if (error.status) lines.push("status: " + error.status);
    pre.textContent = lines.join("\n") || "—";
    section.append(pre);
    return section;
  }

  function usageGrid(record) {
    const tokens = record.tokens || {};
    const grid = el("div", "usage-grid");
    const cells = [
      [t("usage_prompt"), num(tokens.prompt || 0), null, null],
      [t("usage_cached"), tokens.cached == null ? "—" : num(tokens.cached), tokens.cached == null ? t("not_reported") : t("reported"), tokens.cached == null ? t("cached_note") : null],
      [t("usage_matched"), num(tokens.matched || 0), t("estimated"), t("estimated_note")],
      [t("usage_new"), num(tokens.new || 0), null, null],
      [t("usage_completion"), num(tokens.completion || 0), null, null],
      [t("usage_reasoning"), num(tokens.reasoning || 0), null, null],
      [t("usage_total"), num(tokens.total || 0), null, null],
      [t("usage_latency"), duration(record.latency_ms), null, null],
    ];
    cells.forEach(([label, value, note, tip]) => {
      const cell = el("div", "ucell");
      cell.append(el("div", "k", label), el("div", "v", value));
      if (note) cell.append(el("div", "note", note));
      if (tip) cell.dataset.tip = tip;
      grid.append(cell);
    });
    return grid;
  }

  function renderDetail(record) {
    $("#drawerTitle").textContent = record.model || "—";
    const meta = $("#drawerMeta");
    meta.replaceChildren();
    const items = [
      absTime(record.time),
      record.effort,
      t("mode_" + (record.mode || "mock")),
      duration(record.latency_ms),
      t("status_" + (record.status || "ok")),
    ];
    if (record.stream) items.push(t("streamed"));
    items.filter(Boolean).forEach(text => meta.append(el("span", "meta-chip", text)));

    const body = $("#drawerBody");
    body.replaceChildren();
    body.append(usageGrid(record));
    const request = record.request || {};
    const response = record.response || {};
    body.append(textBlock(t("detail_system"), request.system, t("not_set")));
    body.append(textBlock(t("detail_user"), request.user, t("not_set")));
    body.append(textBlock(t("detail_response"), response.text, t("not_set")));
    if (response.reasoning) body.append(textBlock(t("detail_reasoning"), response.reasoning));
    if (response.tool_calls && response.tool_calls.length) {
      body.append(textBlock(t("detail_tools"), JSON.stringify(response.tool_calls, null, 2)));
    }
    if (request.prompt) body.append(detailsBlock(t("detail_full_prompt"), request.prompt));
    if (record.error) body.append(errorBlock(record.error));
  }

  async function openDrawer(id) {
    state.drawerOpen = true;
    state.currentId = id;
    state.lastFocus = document.activeElement;
    document.body.classList.add("open");
    const drawer = $("#drawer");
    drawer.setAttribute("aria-hidden", "false");
    $("#drawerTitle").textContent = "…";
    $("#drawerMeta").replaceChildren();
    $("#drawerBody").replaceChildren(el("div", "drawer-loading", t("loading")));
    drawer.focus();
    try {
      const payload = await api("/dashboard/api/requests/" + encodeURIComponent(id));
      renderDetail(payload.data || {});
    } catch (error) {
      if (error && error.auth) {
        closeDrawer();
        showLock();
        return;
      }
      $("#drawerBody").replaceChildren(el("p", "muted", t("load_error")));
    }
  }

  function closeDrawer() {
    state.drawerOpen = false;
    document.body.classList.remove("open");
    $("#drawer").setAttribute("aria-hidden", "true");
    if (state.lastFocus && typeof state.lastFocus.focus === "function") state.lastFocus.focus();
  }

  async function copyText(text, button) {
    try {
      await navigator.clipboard.writeText(text);
    } catch (error) {
      const area = el("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.append(area);
      area.select();
      try { document.execCommand("copy"); } catch (ignored) { /* clipboard unavailable */ }
      area.remove();
    }
    if (button) {
      button.textContent = t("copied");
      clearTimeout(button.copiedTimer);
      button.copiedTimer = setTimeout(() => { button.textContent = t("copy"); }, 1400);
    }
  }

  // --- auth -----------------------------------------------------------------

  function showLock() {
    const wrap = $("#lockWrap");
    wrap.hidden = false;
    const card = $("#lock");
    card.replaceChildren();
    card.append(el("h3", null, t("auth_title")), el("p", null, t("auth_hint")));
    const input = el("input");
    input.type = "password";
    input.autocomplete = "current-password";
    input.placeholder = t("auth_placeholder");
    input.value = state.apiKey;
    const submit = el("button", "primary", t("auth_submit"));
    submit.type = "submit";
    const form = el("form", "lock-form");
    form.append(input, submit);
    form.addEventListener("submit", event => {
      event.preventDefault();
      const value = input.value.trim();
      if (!value) return;
      state.apiKey = value;
      sessionStorage.setItem("rvagy.key", value);
      wrap.hidden = true;
      refresh();
      refreshLimits();
    });
    card.append(form);
    if (state.apiKey) card.append(el("div", "lock-error", t("auth_error")));
    input.focus();
  }

  // --- data -----------------------------------------------------------------

  let refreshing = false;
  async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try {
      const params = new URLSearchParams({ limit: "50" });
      if (state.filters.q) params.set("q", state.filters.q);
      if (state.filters.model) params.set("model", state.filters.model);
      if (state.filters.status) params.set("status", state.filters.status);
      const payload = await api("/dashboard/api/overview?" + params.toString());
      state.data = payload;
      renderAll();
    } catch (error) {
      if (error && error.auth) {
        showLock();
        return;
      }
      showToast(t("load_error"));
      if (!state.data) {
        $("#stats").replaceChildren();
        $("#rows").replaceChildren(el("div", "empty", el("h3", null, t("load_error"))));
      }
    } finally {
      refreshing = false;
    }
  }

  async function refreshLimits() {
    try {
      const payload = await api("/dashboard/api/limits");
      state.limits = payload;
      renderQuota(payload);
    } catch (error) {
      if (error && error.auth) {
        showLock();
        return;
      }
      if (!state.limits) renderQuota({ available: false, mode: state.data && state.data.mode });
    }
  }

  function clearFilters() {
    state.filters = { q: "", model: "", status: "" };
    $("#search").value = "";
    $("#modelFilter").value = "";
    document.querySelectorAll("#statusFilter button").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.status === "")));
    refresh();
  }

  // --- tooltip and events ---------------------------------------------------

  function initTips() {
    const tip = $("#tip");
    const hide = () => {
      tip.classList.remove("show");
      tip.setAttribute("aria-hidden", "true");
    };
    document.addEventListener("pointerover", event => {
      const node = event.target.closest("[data-tip]");
      if (!node) return;
      tip.textContent = node.dataset.tip;
      tip.classList.add("show");
      tip.setAttribute("aria-hidden", "false");
      tip.classList.remove("below");
      const rect = node.getBoundingClientRect();
      const half = Math.min(130, tip.offsetWidth / 2);
      tip.style.left = Math.max(half + 8, Math.min(window.innerWidth - half - 8, rect.left + rect.width / 2)) + "px";
      if (rect.top < 70) {
        tip.classList.add("below");
        tip.style.top = rect.bottom + 8 + "px";
      } else {
        tip.style.top = rect.top - 8 + "px";
      }
    });
    document.addEventListener("pointerout", event => {
      if (event.target.closest("[data-tip]")) hide();
    });
    document.addEventListener("scroll", hide, true);
  }

  function onKeyDown(event) {
    if (event.key === "Escape") {
      if (state.drawerOpen) {
        closeDrawer();
        return;
      }
      const search = $("#search");
      if (document.activeElement === search && search.value) {
        search.value = "";
        state.filters.q = "";
        refresh();
        return;
      }
    }
    if (event.key === "/" && !event.metaKey && !event.ctrlKey) {
      const target = event.target;
      const tag = target && target.tagName ? target.tagName.toLowerCase() : "";
      if (tag === "input" || tag === "select" || tag === "textarea") return;
      event.preventDefault();
      $("#search").focus();
    }
    if (event.key === "Tab" && state.drawerOpen) {
      const drawer = $("#drawer");
      const focusable = [...drawer.querySelectorAll("button, [href], input, select, textarea, summary, [tabindex]:not([tabindex='-1'])")].filter(node => !node.disabled && node.offsetParent !== null);
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  }

  function bindEvents() {
    document.querySelectorAll("[data-lang]").forEach(node => {
      node.addEventListener("click", () => {
        if (state.lang === node.dataset.lang) return;
        state.lang = node.dataset.lang;
        localStorage.setItem("rvagy.lang", state.lang);
        rebuildFormatters();
        renderChrome();
        renderAll();
        if (state.drawerOpen && state.currentId) openDrawer(state.currentId);
        if (state.limits) renderQuota(state.limits);
        else renderQuota(null);
      });
    });

    $("#liveBtn").addEventListener("click", () => {
      state.live = !state.live;
      renderChrome();
      if (state.live) refresh();
    });

    const refreshButton = $("#refreshBtn");
    refreshButton.addEventListener("animationend", () => refreshButton.classList.remove("turn"));
    refreshButton.addEventListener("click", () => {
      refreshButton.classList.add("turn");
      refresh();
      refreshLimits();
    });

    let searchTimer = null;
    $("#search").addEventListener("input", event => {
      state.filters.q = event.target.value.trim();
      clearTimeout(searchTimer);
      searchTimer = setTimeout(refresh, 220);
    });

    $("#modelFilter").addEventListener("change", event => {
      state.filters.model = event.target.value;
      refresh();
    });

    $("#drawerClose").addEventListener("click", closeDrawer);
    $("#scrim").addEventListener("click", closeDrawer);
    $("#modelSearch").addEventListener("input", renderModelList);

    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        refresh();
        refreshLimits();
      }
    });

    window.addEventListener("resize", () => {
      const tip = $("#tip");
      tip.classList.remove("show");
    });
  }

  function tick() {
    document.querySelectorAll("[data-ts]").forEach(node => {
      const ts = Number(node.dataset.ts);
      if (Number.isFinite(ts)) node.textContent = rel(ts);
    });
  }

  function init() {
    rebuildFormatters();
    bindEvents();
    initTips();
    renderChrome();
    renderSkeleton();
    refresh();
    refreshLimits();
    loadModels();
    setInterval(() => {
      if (document.hidden || !state.live || state.drawerOpen) return;
      refresh();
    }, 5000);
    setInterval(() => {
      if (document.hidden) return;
      refreshLimits();
      loadModels();
    }, 60000);
    setInterval(tick, 30000);
  }

  init();
})();
