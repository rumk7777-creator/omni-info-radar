/* RepoCourier 阅读首页（WEB-03）· 状态、缓存、API 适配与反馈。
 * 纯逻辑在 radar-core.js，页面渲染在 radar-views.js，对话框与事件在 radar-dialogs.js；共享 window.RadarApp。 */
(function (root) {
  "use strict";

  const Core = root.RadarCore;
  const API = "/api/radar/v1";
  const CACHE_KEY = "radar.feedback.v1";
  const LAST_KEY = "radar.lastFeed.v1";
  const LANG_KEY = "repo-courier-language";
  const EMPTY_FEED = { items: [], failures: [] };

  const state = {
    lang: "zh",
    route: Core.parseHash(location.hash),
    q: "",
    investigate: null,            // { request, status: running|done, items, feed, merged }
    api: {},                      // 接口名 → true | false | "error"
    simulated: false,
    feeds: new Map(),             // view → feed
    feedMeta: new Map(),          // view → { error, fromCache, cachedAt }
    feedback: new Map(),          // key → { grade, saved, reason, history }
    impressions: new Map(),       // key → impression_id（仅本次页面会话有效）
    impressionPromises: new Map(),
    registered: new Set(),        // 本次会话已登记印象的 key
    chains: new Map(),            // key → 进行中的反馈变更链
    busy: new Set(),
    widgets: new Map(),           // key → { grades: [], saves: [] }
    sources: null,
    sourcesSimulated: true,
    preferences: { interests: [], exclusions: [], compact: false },
    options: null,
    activeItem: null,
    dialog: { mode: "", opener: null, itemId: null, menu: "prefs" },
    refreshing: false,
    refreshMerged: false,
    investigating: false,
    failuresDismissed: false,
    renderToken: 0,
    toastTimer: 0,
  };

  const t = (key, vars) => Core.t(state.lang, key, vars);

  /* ---------- DOM 小工具：外部文本一律 textContent，不拼进 innerHTML ---------- */
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([name, value]) => {
      if (value === undefined || value === null || value === false) return;
      if (name === "class") node.className = value;
      else if (name === "text") node.textContent = value;
      else if (name === "dataset") Object.entries(value).forEach(([key, item]) => { node.dataset[key] = item; });
      else node.setAttribute(name, value === true ? "" : String(value));
    });
    children.flat(Infinity).filter(Boolean).forEach((child) => node.append(child));
    return node;
  }
  const btn = (attrs, ...children) => el("button", Object.assign({ type: "button" }, attrs), children);
  const link = (attrs, ...children) => el("a", Object.assign({ target: "_blank", rel: "noopener noreferrer" }, attrs), children);
  const div = (cls, ...children) => el("div", { class: cls }, children);
  const flat = (nodes) => [].concat(nodes).filter(Boolean);
  function icon(name, size) {
    const span = el("span", { class: "icon-slot", "aria-hidden": "true" });
    span.innerHTML = root.RadarArt.icon(name, size);
    return span;
  }

  function toast(message, isError) {
    const node = document.getElementById("toast");
    node.textContent = message;
    node.classList.toggle("error", Boolean(isError));
    node.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { node.hidden = true; }, 2800);
  }

  /* ---------- 本地缓存：反馈镜像（刷新即恢复）与上次可读结果（降级展示，带实际日期） ---------- */
  function loadCache() {
    try {
      state.lang = localStorage.getItem(LANG_KEY) === "en" ? "en" : "zh";
      const raw = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
      if (!raw || raw.version !== 1) return;
      // 只缓存反馈镜像用于首屏立即显示；impression_id 不跨加载缓存（服务端状态重建后旧 id 会失效）。
      Object.entries(raw.feedback || {}).forEach(([key, value]) => state.feedback.set(key, Core.createState(value)));
    } catch (error) {
      state.feedback.clear();
    }
  }
  function saveCache() {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify({ version: 1, feedback: Object.fromEntries(state.feedback) }));
    } catch (error) { /* 隐私模式下不可写：状态只在本次会话内保持 */ }
  }
  function saveLastResult(view, feed) {
    try {
      const all = JSON.parse(localStorage.getItem(LAST_KEY) || "{}");
      all[view] = { savedAt: new Date().toISOString(), raw: { run_id: feed.run_id, simulated: feed.simulated, items: feed.items.concat(feed.folded), failures: feed.failures } };
      localStorage.setItem(LAST_KEY, JSON.stringify(all));
    } catch (error) { /* 空间不足时放弃缓存 */ }
  }
  function readLastResult(view) {
    try { return (JSON.parse(localStorage.getItem(LAST_KEY) || "{}"))[view] || null; } catch (error) { return null; }
  }

  /* ---------- API 适配层：404 → 未连接；其他 → 请求失败；样本由服务端显式标注 ---------- */
  async function request(path, options) {
    const response = await fetch(API + path, Object.assign({ headers: { "Content-Type": "application/json" } }, options || {}));
    if (!response.ok) {
      const error = new Error("HTTP " + response.status);
      error.status = response.status;
      try { error.detail = (await response.json()).detail; } catch (parseError) { /* 无 JSON 正文 */ }
      throw error;
    }
    return response.json();
  }
  function errorText(error) {
    if (error && typeof error.detail === "string" && error.detail) return error.detail;
    return (error && error.message) || String(error || "未知错误");
  }

  async function loadFeed(view, force) {
    if (!force && state.feeds.has(view)) return state.feeds.get(view);
    try {
      const raw = await request("/feed?view=" + encodeURIComponent(view));
      state.api.feed = true;
      const feed = Core.normalizeFeed(raw, view);
      state.feeds.set(view, feed);
      state.feedMeta.set(view, { error: null, fromCache: false, cachedAt: null });
      state.simulated = feed.simulated;
      if (feed.items.length) saveLastResult(view, feed);
      return feed;
    } catch (error) {
      state.api.feed = error.status === 404 ? false : "error";
      const cached = readLastResult(view);
      const feed = Core.normalizeFeed(cached ? cached.raw : EMPTY_FEED, view);
      state.feeds.set(view, feed);
      state.feedMeta.set(view, { error, fromCache: Boolean(cached), cachedAt: cached ? cached.savedAt : null });
      state.simulated = feed.simulated;
      return feed;
    }
  }

  async function loadSources() {
    if (state.sources) return state.sources;
    const result = await request("/sources");
    state.api.sources = true;
    state.sources = result.sources || [];
    state.sourcesSimulated = result.simulated !== false;
    return state.sources;
  }

  async function loadPreferences() {
    try {
      const result = await request("/preferences");
      state.api.preferences = true;
      state.preferences = { interests: result.interests || [], exclusions: result.exclusions || [], compact: Boolean(result.compact) };
    } catch (error) {
      state.api.preferences = error.status === 404 ? false : "error";
    }
    document.body.classList.toggle("compact", Boolean(state.preferences.compact));
  }

  async function loadOptions() {
    if (state.options) return state.options;
    try {
      const response = await fetch("/api/options", { cache: "no-store" });
      if (!response.ok) throw new Error("HTTP " + response.status);
      state.options = (await response.json()).sources || [];
      state.api.options = true;
    } catch (error) {
      state.options = [];
      state.api.options = "error";
    }
    return state.options;
  }

  /* 接口状态探测：GET 已挂载的只写路由返回 405，未挂载返回 404。 */
  async function probeApi() {
    const probes = [["feed", "/feed?view=today"], ["impressions", "/impressions"], ["feedback", "/feedback/0"], ["sources", "/sources"], ["runs", "/runs"], ["preferences", "/preferences"]];
    await Promise.all(probes.map(async ([name, path]) => {
      try {
        const response = await fetch(API + path);
        state.api[name] = response.status === 404 ? false : (response.ok || response.status === 405 ? true : "error");
      } catch (error) {
        state.api[name] = "error";
      }
    }));
  }

  /* ---------- 印象登记：卡片实际渲染后批量 POST，按 run_id + item_id 幂等；每次页面加载都重新登记 ---------- */
  function keyOf(feed, entry) { return Core.feedbackKey(feed.run_id, entry.item.item_id); }

  function allLoadedEntries() {
    const seen = new Set();
    const result = [];
    ["today", "classic", "archive"].forEach((view) => {
      const feed = state.feeds.get(view);
      if (!feed) return;
      feed.items.forEach((entry) => {
        const id = entry.item.item_id;
        if (seen.has(id)) return;
        seen.add(id);
        result.push({ feed, entry });
      });
    });
    return result;
  }

  function findEntry(key) {
    const found = allLoadedEntries().find(({ feed, entry }) => keyOf(feed, entry) === key);
    if (found) return found;
    if (state.investigate && state.investigate.feed) {
      const hit = (state.investigate.items || []).find((entry) => keyOf(state.investigate.feed, entry) === key);
      if (hit) return { feed: state.investigate.feed, entry: hit };
    }
    return null;
  }

  function queueImpressions(feed, entries) {
    if (state.api.impressions === false || state.api.feed === false) return Promise.resolve();
    const todo = entries.filter((entry) => !state.registered.has(keyOf(feed, entry)));
    if (!todo.length) return Promise.resolve();
    todo.forEach((entry) => state.registered.add(keyOf(feed, entry)));
    const promise = request("/impressions", {
      method: "POST",
      body: JSON.stringify({
        impressions: todo.map((entry) => ({
          run_id: feed.run_id, item_id: entry.item.item_id, position: entry.position,
          need_id: entry.candidate.need_id || null, score_version: entry.candidate.score_version || null,
        })),
      }),
    }).then((result) => {
      state.api.impressions = true;
      (result.impressions || []).forEach((impression) => {
        const key = Core.feedbackKey(impression.run_id, impression.item_id);
        state.impressions.set(key, impression.impression_id);
        if (state.busy.has(key)) return;
        state.feedback.set(key, Core.createState({ grade: impression.grade, saved: impression.saved, reason: impression.reason, history: impression.history }));
        syncItem(key);
      });
      saveCache();
    }).catch((error) => {
      todo.forEach((entry) => state.registered.delete(keyOf(feed, entry)));
      if (error.status === 404) state.api.impressions = false;
      toast((error.status === 404 ? t("notConnected", { name: "impressions" }) : t("requestFailed")) + "：" + errorText(error), true);
    });
    return promise;
  }

  /* ---------- 反馈：只改变更字段；乐观更新，失败回滚；收藏与评价独立 ---------- */
  function feedbackState(key) { return state.feedback.get(key) || Core.createState(); }

  function registerWidget(key, kind, node) {
    if (!state.widgets.has(key)) state.widgets.set(key, { grades: [], saves: [] });
    state.widgets.get(key)[kind].push(node);
  }

  function syncItem(key) {
    const current = feedbackState(key);
    const widgets = state.widgets.get(key);
    if (!widgets) return;
    widgets.grades = widgets.grades.filter((node) => node.isConnected);
    widgets.saves = widgets.saves.filter((node) => node.isConnected);
    widgets.grades.forEach((widget) => {
      widget.querySelectorAll(".grade").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.grade === current.grade)));
      const label = widget.querySelector(".gradeLabel");
      label.textContent = current.grade ? Core.gradeLabel(current.grade, state.lang) : t("rate");
      label.classList.toggle("on", Boolean(current.grade));
    });
    widgets.saves.forEach((button) => {
      const on = current.saved;
      button.setAttribute("aria-pressed", String(on));
      button.classList.toggle("on", on);
      button.classList.toggle("active", on);
      const span = button.querySelector("span:not(.icon-slot)");
      if (span) span.textContent = on ? t("saved") : t("save");
      button.setAttribute("aria-label", on ? t("unsave") : t("save"));
      button.title = on ? t("unsave") : t("save");
    });
  }

  async function persist(feed, entry, patch) {
    const key = keyOf(feed, entry);
    let impressionId = state.impressions.get(key);
    if (!impressionId) {
      state.registered.delete(key);
      await queueImpressions(feed, [entry]);
      impressionId = state.impressions.get(key);
    }
    if (!impressionId) throw new Error(t("notConnected", { name: "impressions" }));
    try {
      return await request("/feedback/" + encodeURIComponent(impressionId), { method: "PUT", body: JSON.stringify(patch) });
    } catch (error) {
      // 服务端状态重建后旧 id 会 404：重新登记一次再重试。
      if (error.status !== 404) throw error;
      state.impressions.delete(key);
      state.registered.delete(key);
      await queueImpressions(feed, [entry]);
      const fresh = state.impressions.get(key);
      if (!fresh) throw error;
      return request("/feedback/" + encodeURIComponent(fresh), { method: "PUT", body: JSON.stringify(patch) });
    }
  }

  function changeFeedback(feed, entry, patch, verb) {
    const key = keyOf(feed, entry);
    const before = feedbackState(key);
    const result = Core.applyFeedback(before, patch);
    if (!result.changed) return state.chains.get(key) || Promise.resolve();
    state.feedback.set(key, result.state);
    state.busy.add(key);
    saveCache();
    syncItem(key);
    // 同一条目的变更串行执行，避免并发失败时把更新的乐观状态回滚成旧值。
    const run = (state.chains.get(key) || Promise.resolve()).catch(() => {}).then(() => persist(feed, entry, patch)).then((response) => {
      state.api.feedback = true;
      const local = state.feedback.get(key);
      state.feedback.set(key, Core.createState({ grade: response.grade, saved: response.saved, reason: response.reason, history: local.history }));
      if (verb === "rate") toast(t("toastRated", { grade: response.grade, label: Core.gradeLabel(response.grade, state.lang) }));
      else if (verb === "clear") toast(t("toastCleared"));
      else if (verb === "save") toast(t("toastSaved"));
      else if (verb === "unsave") toast(t("toastUnsaved"));
    }).catch((error) => {
      if (error.status === 404) state.api.feedback = false;
      const current = state.feedback.get(key);
      if (current && Core.sameSnapshot(Core.snapshotOf(current), Core.snapshotOf(result.state))) state.feedback.set(key, before);
      toast(t("toastRestored", { message: errorText(error) }), true);
    }).finally(() => {
      state.busy.delete(key);
      saveCache();
      syncItem(key);
      if (state.route.page === "saved" && !document.getElementById("dialog").open) root.RadarApp.render();
    });
    state.chains.set(key, run);
    return run;
  }

  function rate(feed, entry, grade) {
    const current = feedbackState(keyOf(feed, entry));
    if (current.grade === grade) {
      return changeFeedback(feed, entry, current.reason ? { grade: null, reason: null } : { grade: null }, "clear");
    }
    return changeFeedback(feed, entry, { grade }, "rate");
  }

  function toggleSaved(feed, entry) {
    const on = feedbackState(keyOf(feed, entry)).saved;
    return changeFeedback(feed, entry, { saved: !on }, on ? "unsave" : "save");
  }

  function undo(feed, entry) {
    const key = keyOf(feed, entry);
    const current = feedbackState(key);
    const result = Core.undo(current);
    if (!result.changed) return Promise.resolve();
    state.feedback.set(key, result.state);
    state.busy.add(key);
    saveCache();
    syncItem(key);
    const run = (state.chains.get(key) || Promise.resolve()).catch(() => {}).then(() => persist(feed, entry, Core.snapshotOf(result.state))).then(() => {
      state.api.feedback = true;
    }).catch((error) => {
      if (error.status === 404) state.api.feedback = false;
      const latest = state.feedback.get(key);
      if (latest && Core.sameSnapshot(Core.snapshotOf(latest), Core.snapshotOf(result.state))) state.feedback.set(key, current);
      toast(t("toastRestored", { message: errorText(error) }), true);
    }).finally(() => {
      state.busy.delete(key);
      saveCache();
      syncItem(key);
    });
    state.chains.set(key, run);
    return run;
  }

  /* ---------- 运行：刷新 / 临时调查（真实调用 /runs；运行中合并重复触发） ---------- */
  async function pollRun(runId, onTick) {
    for (let attempt = 0; attempt < 60; attempt += 1) {
      const run = await request("/runs/" + encodeURIComponent(runId));
      state.api.runs = true;
      if (run.status === "completed") return run;
      if (run.status === "failed") throw new Error(run.summary || t("requestFailed"));
      if (onTick) onTick(run);
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    throw new Error(t("requestFailed"));
  }

  root.RadarApp = {
    API, Core, state, t, el, btn, link, div, flat, icon, toast, errorText,
    request, loadFeed, loadSources, loadPreferences, loadOptions, probeApi,
    keyOf, allLoadedEntries, findEntry, queueImpressions,
    feedbackState, registerWidget, syncItem, rate, toggleSaved, undo, pollRun,
    loadCache, saveCache,
    render: null,
  };
})(typeof window !== "undefined" ? window : globalThis);
