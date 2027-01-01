/* Radar V1 页面逻辑（DOM 层）。纯逻辑在 radar-core.js；本文件不内联任何脚本/样式以满足 CSP。 */
(function () {
  "use strict";

  const Core = window.RadarCore;
  const API = "/api/radar/v1";
  const CACHE_KEY = "radar.feedback.v1";
  const GRADE_HINT_TEXT = { A: "很有用", B: "有用", C: "一般", D: "帮助不大", E: "不相关" };

  const state = {
    route: Core.parseHash(location.hash),
    api: null,
    simulated: false,
    feeds: new Map(),
    feedback: new Map(),
    impressions: new Map(),
    impressionPromises: new Map(),
    busy: new Set(),
    failuresDismissed: false,
    cards: [],
    currentCard: null,
    pointerCard: null,
    sources: null,
    sourcesSimulated: true,
    investigating: false,
    refreshing: false,
  };

  const $ = (id) => document.getElementById(id);

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    const kids = typeof children === "string" || children instanceof Node ? [children] : children || [];
    Object.entries(attrs || {}).forEach(([name, value]) => {
      if (value === undefined || value === null || value === false) return;
      if (name === "class") node.className = value;
      else if (name === "text") node.textContent = value;
      else if (name === "dataset") Object.entries(value).forEach(([key, item]) => { node.dataset[key] = item; });
      else if (name === "children") [].concat(value).filter(Boolean).forEach((child) => node.append(child));
      else node.setAttribute(name, value === true ? "" : String(value));
    });
    kids.filter(Boolean).forEach((child) => node.append(child));
    return node;
  }

  function show(id, visible) {
    $(id).hidden = !visible;
  }

  function showError(message) {
    $("error-banner").textContent = message;
    show("error-banner", true);
  }

  function showPanel(id) {
    ["feed-panel", "sources-panel", "investigate-panel"].forEach((panel) => show(panel, panel === id));
    $("feed-eyebrow").textContent = state.route.view === "classic" ? "CLASSIC REVISITS" : "TODAY'S PICKS";
    $("feed-title").textContent = state.route.view === "classic" ? "经典回顾" : "今日精选";
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function errorText(error) {
    if (!error) return "未知错误";
    if (typeof error.detail === "string") return error.detail;
    return error.message || "请求失败";
  }

  let toastTimer = 0;
  function toast(message, isError) {
    const node = $("toast");
    node.textContent = message;
    node.classList.toggle("is-error", Boolean(isError));
    node.classList.add("is-visible");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => node.classList.remove("is-visible"), 2800);
  }

  /* ---------- 本地缓存：刷新后立即恢复；API 不可用时作为唯一存储 ---------- */
  function loadCache() {
    try {
      const raw = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
      if (!raw || raw.version !== 1) return;
      Object.entries(raw.feedback || {}).forEach(([key, value]) => state.feedback.set(key, Core.createState(value)));
      Object.entries(raw.impressions || {}).forEach(([key, value]) => state.impressions.set(key, value));
    } catch (error) {
      state.feedback.clear();
      state.impressions.clear();
    }
  }

  function saveCache() {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify({
        version: 1,
        feedback: Object.fromEntries(state.feedback),
        impressions: Object.fromEntries(state.impressions),
      }));
    } catch (error) {
      /* 隐私模式下 localStorage 不可写：状态只在本次会话内保持 */
    }
  }

  /* ---------- API 客户端：接口未通时回退到包内静态样本并显式标注模拟 ---------- */
  async function api(path, options) {
    const response = await fetch(API + path, Object.assign(
      { headers: { "Content-Type": "application/json" } },
      options || {},
    ));
    if (!response.ok) {
      const error = new Error("HTTP " + response.status);
      error.status = response.status;
      try { error.detail = (await response.json()).detail; } catch (parseError) { /* 无 JSON 正文 */ }
      throw error;
    }
    return response.json();
  }

  async function loadFeed(view, force) {
    if (!force && state.feeds.has(view)) return state.feeds.get(view);
    let raw;
    try {
      raw = await api("/feed?view=" + encodeURIComponent(view));
      state.api = true;
    } catch (error) {
      const response = await fetch("/assets/mock/feed-" + view + ".json", { cache: "no-store" });
      if (!response.ok) throw new Error("接口与静态样本均不可用（HTTP " + response.status + "）");
      raw = await response.json();
      state.api = false;
    }
    const feed = Core.normalizeFeed(raw, view);
    state.simulated = feed.simulated || !state.api;
    state.feeds.set(view, feed);
    return feed;
  }

  function renderModeBanner() {
    const banner = $("mode-banner");
    if (state.api && !state.simulated) {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    $("mode-banner-text").textContent = state.api
      ? "后端接口未接通：当前展示 gpt02-pack 固定样本（example.invalid，仅展示、不联网），不代表真实采集结果；反馈只保存在本地模拟存储。"
      : "API 未挂载或不可达：当前为静态样本，反馈保存在浏览器本地，不会上报。";
  }

  function renderFailureBanner(feed) {
    const banner = $("failure-banner");
    const failures = (feed && feed.failures) || [];
    if (state.failuresDismissed || !failures.length) {
      banner.hidden = true;
      return;
    }
    $("failure-title").textContent = failures.length === 1
      ? "本轮有 1 个来源失败"
      : "本轮有 " + failures.length + " 个来源失败";
    $("failure-list").replaceChildren(...failures.map((failure) => el("li", { text: Core.describeFailure(failure) })));
    banner.hidden = false;
  }

  /* ---------- 路由（hash） ---------- */
  function setRoute(patch) {
    const next = Object.assign({}, state.route, patch);
    if (next.filter !== "topic") next.topic = "";
    const hash = Core.toHash(next);
    if (location.hash === hash) applyRoute();
    else location.hash = hash;
  }

  function applyRoute() {
    state.route = Core.parseHash(location.hash);
    document.querySelectorAll(".view-tabs a").forEach((link) => {
      link.setAttribute("aria-current", link.dataset.view === state.route.view ? "page" : "false");
    });
    syncModeToggle();
    if (state.route.view === "sources") renderSources();
    else if (state.route.view === "investigate") renderInvestigate();
    else renderFeed();
  }

  /* ---------- 印象登记：卡片实际渲染后批量 POST，按 run_id + item_id 幂等 ---------- */
  function keyOf(feed, entry) {
    return Core.feedbackKey(feed.run_id, entry.item.item_id);
  }

  function queueImpressions(feed, entries) {
    if (!state.api) return Promise.resolve();
    const todo = entries.filter((entry) => !state.impressions.has(keyOf(feed, entry)));
    if (!todo.length) return Promise.resolve();
    const promise = api("/impressions", {
      method: "POST",
      body: JSON.stringify({
        impressions: todo.map((entry) => ({
          run_id: feed.run_id,
          item_id: entry.item.item_id,
          position: entry.position,
          need_id: entry.candidate.need_id || null,
          score_version: entry.candidate.score_version || null,
        })),
      }),
    }).then((result) => {
      (result.impressions || []).forEach((impression) => {
        const key = Core.feedbackKey(impression.run_id, impression.item_id);
        state.impressions.set(key, impression.impression_id);
        if (state.busy.has(key)) return;
        const local = state.feedback.get(key);
        state.feedback.set(key, Core.createState({
          grade: impression.grade,
          saved: impression.saved,
          reason: impression.reason,
          history: local ? local.history : impression.history,
        }));
        syncFeedback(key);
      });
      saveCache();
    }).catch((error) => {
      toast("印象登记失败，反馈仍会尝试保存：" + errorText(error), true);
    });
    todo.forEach((entry) => state.impressionPromises.set(keyOf(feed, entry), promise));
    return promise;
  }

  /* ---------- 反馈：乐观更新，失败回滚；收藏与评价完全独立 ---------- */
  function feedbackBlocks(key) {
    return Array.from(document.querySelectorAll(".feedback")).filter((block) => block.feedbackKey === key);
  }

  function setStatus(key, message, isError) {
    feedbackBlocks(key).forEach((block) => {
      const status = block.querySelector(".feedback-status");
      status.textContent = message || "";
      status.classList.toggle("is-error", Boolean(isError));
    });
  }

  function syncFeedback(key) {
    const current = state.feedback.get(key) || Core.createState();
    feedbackBlocks(key).forEach((block) => {
      block.querySelectorAll(".grade-button").forEach((button) => {
        button.setAttribute("aria-pressed", String(button.dataset.grade === current.grade));
      });
      const saveButton = block.querySelector(".save-button");
      saveButton.setAttribute("aria-pressed", String(current.saved));
      saveButton.textContent = current.saved ? "★ 已收藏" : "☆ 收藏";
      block.querySelector(".undo-button").disabled = !current.history.length || state.busy.has(key);
      block.classList.toggle("is-busy", state.busy.has(key));
      const select = block.querySelector(".reason-select");
      const input = block.querySelector(".reason-input");
      if (document.activeElement === input || document.activeElement === select) return;
      const preset = Array.from(select.options).some((option) => option.value && option.value !== "__custom__" && option.value === current.reason);
      if (preset) {
        select.value = current.reason;
        input.value = "";
      } else if (current.reason) {
        select.value = "__custom__";
        input.value = current.reason;
      } else {
        select.value = "";
        input.value = "";
      }
    });
  }

  async function persist(feed, entry, patch) {
    if (!state.api) return null;
    const key = keyOf(feed, entry);
    const pending = state.impressionPromises.get(key);
    if (pending) await pending;
    const impressionId = state.impressions.get(key);
    if (!impressionId) throw new Error("印象尚未登记");
    return api("/feedback/" + encodeURIComponent(impressionId), { method: "PUT", body: JSON.stringify(patch) });
  }

  function describeChange(previous, next) {
    const parts = [];
    if (previous.grade !== next.grade) parts.push("评价 " + (previous.grade || "无") + " → " + (next.grade || "无"));
    if (previous.saved !== next.saved) parts.push(next.saved ? "已收藏" : "已取消收藏");
    if ((previous.reason || null) !== (next.reason || null)) parts.push("原因已更新");
    return parts.join("，") || "无变化";
  }

  function applyAndPersist(feed, entry, patch, verb) {
    const key = keyOf(feed, entry);
    const before = state.feedback.get(key) || Core.createState();
    const result = Core.applyFeedback(before, patch);
    if (!result.changed) return Promise.resolve();
    state.feedback.set(key, result.state);
    state.busy.add(key);
    saveCache();
    syncFeedback(key);
    setStatus(key, "保存中…");
    return persist(feed, entry, patch).then((response) => {
      if (response) {
        const local = state.feedback.get(key);
        state.feedback.set(key, Core.createState({
          grade: response.grade, saved: response.saved, reason: response.reason, history: local.history,
        }));
      }
      setStatus(key, verb + "：" + describeChange(result.previous, state.feedback.get(key)) + (state.simulated ? "（模拟）" : ""));
    }).catch((error) => {
      state.feedback.set(key, before);
      setStatus(key, "保存失败，已恢复：" + errorText(error), true);
      toast("反馈未保存：" + errorText(error), true);
    }).finally(() => {
      state.busy.delete(key);
      saveCache();
      syncFeedback(key);
    });
  }

  function setGrade(feed, entry, grade) {
    const current = state.feedback.get(keyOf(feed, entry)) || Core.createState();
    if (current.grade === grade) {
      const patch = current.reason ? { grade: null, reason: null } : { grade: null };
      return applyAndPersist(feed, entry, patch, "已清除评价");
    }
    return applyAndPersist(feed, entry, { grade }, "已评价 " + grade);
  }

  function toggleSaved(feed, entry) {
    const current = state.feedback.get(keyOf(feed, entry)) || Core.createState();
    return applyAndPersist(feed, entry, { saved: !current.saved }, "已更新收藏");
  }

  function undo(feed, entry) {
    const key = keyOf(feed, entry);
    const current = state.feedback.get(key) || Core.createState();
    const result = Core.undo(current);
    if (!result.changed) {
      setStatus(key, "没有可撤销的操作");
      return Promise.resolve();
    }
    state.feedback.set(key, result.state);
    state.busy.add(key);
    saveCache();
    syncFeedback(key);
    setStatus(key, "撤销中…");
    return persist(feed, entry, Core.snapshotOf(result.state)).then((response) => {
      if (response) {
        const local = state.feedback.get(key);
        state.feedback.set(key, Core.createState({
          grade: response.grade, saved: response.saved, reason: response.reason, history: local.history,
        }));
      }
      setStatus(key, "已撤销：" + describeChange(result.undone, state.feedback.get(key)) + (state.simulated ? "（模拟）" : ""));
    }).catch((error) => {
      state.feedback.set(key, current);
      setStatus(key, "撤销失败，已恢复：" + errorText(error), true);
    }).finally(() => {
      state.busy.delete(key);
      saveCache();
      syncFeedback(key);
    });
  }

  /* ---------- 卡片 ---------- */
  function basisBadges(entry) {
    const seen = new Set();
    return Array.from(Core.basesOf(entry)).filter((basis) => {
      if (seen.has(basis)) return false;
      seen.add(basis);
      return true;
    }).map((basis) => el("span", {
      class: "badge badge-basis-" + basis,
      text: Core.BASIS_LABELS[basis] || basis,
      title: "依据类型：" + (Core.BASIS_LABELS[basis] || basis),
    }));
  }

  function buildOriginalDetails(entry) {
    const sections = Core.originalSections(entry);
    const details = el("details", { class: "original-details" });
    details.append(el("summary", { text: "展开原文：步骤 / 效果 / 限制" }));
    const titled = (title, lines) => lines.length
      ? [el("h4", { text: title }), el("ul", { children: lines.map((line) => el("li", { text: line })) })]
      : [];
    details.append(...titled("步骤", sections.steps), ...titled("效果", sections.effects), ...titled("限制", sections.limitations));
    if (!sections.steps.length && !sections.effects.length && !sections.limitations.length) {
      details.append(el("p", { class: "excerpt", text: sections.excerpt }));
      details.append(el("p", { class: "feedback-status", text: "原文未单列步骤/效果/限制，以上为原文摘录。" }));
    }
    return details;
  }

  function buildFeedback(feed, entry) {
    const key = keyOf(feed, entry);
    const block = el("div", { class: "feedback" });
    block.feedbackKey = key;
    const row = el("div", { class: "feedback-row" });
    row.append(el("span", { class: "feedback-label", text: "评价" }));
    const group = el("div", { class: "grade-group", role: "group", "aria-label": "评价（A 很有用 → E 不相关）" });
    Core.GRADES.forEach((grade) => {
      group.append(el("button", {
        type: "button",
        class: "grade-button " + (grade <= "B" ? "positive" : grade >= "D" ? "negative" : ""),
        dataset: { grade },
        "aria-pressed": "false",
        "aria-label": grade + " · " + GRADE_HINT_TEXT[grade],
        title: grade + " · " + GRADE_HINT_TEXT[grade] + "（键盘 " + grade + "）",
      }, [grade, el("small", { text: GRADE_HINT_TEXT[grade] })]));
    });
    row.append(group);
    row.append(el("button", {
      type: "button",
      class: "save-button",
      "aria-pressed": "false",
      "aria-label": "收藏（与评价独立）",
      title: "收藏（键盘 S）",
      text: "☆ 收藏",
    }));
    row.append(el("button", { type: "button", class: "undo-button", text: "撤销", title: "撤销上一步，恢复前值（键盘 Z）" }));
    const reasonRow = el("div", { class: "reason-row" });
    const select = el("select", { class: "reason-select", "aria-label": "可选原因" }, [
      el("option", { value: "", text: "原因（可选）" }),
      ...Core.REASONS.map((reason) => el("option", { value: reason, text: reason })),
      el("option", { value: "__custom__", text: "其他（手动填写）" }),
    ]);
    const input = el("input", { class: "reason-input", type: "text", maxlength: "200", placeholder: "补充原因", "aria-label": "补充原因" });
    reasonRow.append(select, input);
    const status = el("p", { class: "feedback-status", "aria-live": "polite" });
    block.append(row, reasonRow, status);
    block.addEventListener("click", (event) => {
      const gradeButton = event.target.closest(".grade-button");
      if (gradeButton) return void setGrade(feed, entry, gradeButton.dataset.grade);
      if (event.target.closest(".save-button")) return void toggleSaved(feed, entry);
      if (event.target.closest(".undo-button")) return void undo(feed, entry);
    });
    select.addEventListener("change", () => {
      const value = select.value === "__custom__" ? input.value.trim() : select.value;
      applyAndPersist(feed, entry, { reason: value || null }, "已更新原因");
      syncFeedback(key);
    });
    input.addEventListener("change", () => {
      if (select.value !== "__custom__") select.value = "__custom__";
      applyAndPersist(feed, entry, { reason: input.value.trim() || null }, "已更新原因");
    });
    return block;
  }

  function buildCard(feed, entry, options) {
    const { item, analysis, candidate } = entry;
    const card = el("article", { class: "radar-card", tabindex: "-1", "aria-label": item.title || item.item_id });
    card._entry = entry;
    card._feed = feed;
    const stage = candidate.stage || "";
    const meta = el("div", { class: "card-meta" });
    if (stage) meta.append(el("span", { class: "badge badge-stage-" + stage, text: Core.STAGE_LABELS[stage] || stage }));
    if (item.content_type) meta.append(el("span", { class: "badge", text: Core.CONTENT_TYPE_LABELS[item.content_type] || item.content_type }));
    meta.append(...basisBadges(entry));
    if (item.content_status && item.content_status !== "full") {
      meta.append(el("span", { class: "badge", text: "正文：" + (Core.CONTENT_STATUS_LABELS[item.content_status] || item.content_status) }));
    }
    if (candidate.score !== null && candidate.score !== undefined) {
      meta.append(el("span", { class: "score", text: "综合分 " + Number(candidate.score).toFixed(2) }));
    }
    const href = item.external_url || item.url || "";
    const title = el("h2", { class: "card-title" });
    if (href) {
      title.append(el("a", { href, target: "_blank", rel: "noopener noreferrer", title: "打开原文（新标签页）" }, [
        item.title || href,
        el("span", { class: "external-mark", "aria-hidden": "true", text: "↗" }),
      ]));
    } else {
      title.append(el("span", { text: item.title || item.item_id }), el("span", { class: "external-mark", text: "（无原始链接）" }));
    }
    const claim = analysis.claim || (analysis.analysis_status && analysis.analysis_status !== "ok"
      ? "分析未完成（" + analysis.analysis_status + "），暂不下结论"
      : "暂无核心发现");
    const evidence = el("ul", { class: "evidence-list" });
    (analysis.evidence || []).forEach((proof) => {
      if (!proof) return;
      const url = proof.url || href;
      const line = el("li");
      const basis = proof.basis ? (Core.BASIS_LABELS[proof.basis] || proof.basis) : "依据";
      line.append(el("span", { class: "badge badge-basis-" + (proof.basis || ""), text: basis }));
      if (proof.locator) line.append(el("span", { class: "locator", text: proof.locator }));
      if (url) line.append(el("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: url }));
      evidence.append(line);
    });
    if (!evidence.children.length) evidence.append(el("li", { class: "locator", text: "暂无依据" }));
    const unknowns = el("ul", { class: "unknown-list" });
    (analysis.unknowns || []).forEach((text) => unknowns.append(el("li", { text })));
    if (!unknowns.children.length) unknowns.append(el("li", { class: "is-empty", text: "暂无记录" }));
    const sourceLine = el("p", { class: "card-meta" }, [
      el("span", { text: "来源：" + (item.source_name || item.source_id || item.source_platform || "未知") }),
      analysis.topics && analysis.topics.length ? el("span", { text: "主题：" + analysis.topics.join(" / ") }) : "",
    ].filter(Boolean));
    card.append(meta, title);
    card.append(el("div", { class: "card-block" }, [el("span", { class: "label", text: "核心发现" }), el("p", { class: "claim", text: claim })]));
    card.append(el("div", { class: "card-block" }, [el("span", { class: "label", text: "为何值得看" }), el("p", { text: candidate.why || candidate.reason || "暂无说明" })]));
    card.append(el("div", { class: "card-block" }, [el("span", { class: "label", text: "依据" }), evidence]));
    card.append(el("div", { class: "card-block" }, [el("span", { class: "label", text: "未知项" }), unknowns]));
    if (Core.canExpandOriginal(entry)) card.append(buildOriginalDetails(entry));
    else if (item.content_status && item.content_status !== "full") card.append(el("p", { class: "content-warning", text: "正文不可用（" + (Core.CONTENT_STATUS_LABELS[item.content_status] || item.content_status) + "），不展示步骤/效果/限制，等待补抓。" }));
    card.append(sourceLine);
    if (options && options.feedback === false) {
      card.append(el("p", { class: "feedback-status", text: "临时调查结果只读：不改变长期偏好。" }));
    } else {
      card.append(buildFeedback(feed, entry));
    }
    return card;
  }

  /* ---------- 信息流渲染：按条 / 按事件 ---------- */
  function renderFilterBar() {
    const visible = state.route.view === "today";
    show("filter-bar", visible);
    $("mode-toggle").hidden = !visible;
    if (!visible) return;
    const bar = $("filter-bar");
    bar.replaceChildren(...Core.FILTERS.map((filter) => el("button", {
      type: "button",
      class: "chip",
      dataset: { filter: filter.id },
      "aria-pressed": String(state.route.filter === filter.id),
      title: filter.hint || "",
    }, filter.label)));
  }

  function renderTopicBar(feed) {
    const bar = $("topic-bar");
    const visible = state.route.view === "today" && state.route.filter === "topic";
    bar.hidden = !visible;
    if (!visible) return;
    const topics = Core.topics(feed.items);
    bar.replaceChildren(el("span", { class: "feedback-label", text: "专题：" }), ...topics.map((topic) => el("button", {
      type: "button",
      class: "chip",
      dataset: { topic },
      "aria-pressed": String(state.route.topic === topic),
    }, topic)));
  }

  function renderEmptyState(feed, entries) {
    const empty = $("empty-state");
    if (entries.length) {
      empty.hidden = true;
      return;
    }
    if (!feed.items.length) {
      $("empty-title").textContent = "本轮没有可展示的内容";
      $("empty-description").textContent = "首页最多 10 条、空位允许留空，不会用低分内容填充。" + (feed.failures.length ? "本轮有来源失败，可稍后手动刷新。" : "可稍后手动刷新。");
      $("empty-reset").hidden = true;
    } else {
      $("empty-title").textContent = "当前筛选下没有符合条件的内容";
      $("empty-description").textContent = "可以换一个筛选，或清除筛选查看全部。";
      $("empty-reset").hidden = false;
    }
    empty.hidden = false;
  }

  function renderSummary(feed, entries) {
    const versions = new Set(entries.map((entry) => entry.candidate.score_version).filter(Boolean));
    $("feed-summary").textContent =
      "运行 " + feed.run_id + " · 共 " + feed.items.length + " 条 · 当前显示 " + entries.length + " 条" +
      (versions.size ? " · 评分版本 " + Array.from(versions).join("/") : "") +
      (state.simulated ? " · 模拟数据" : "");
  }

  function trackCards() {
    state.cards = Array.from(document.querySelectorAll("#feed-list .radar-card, #investigate-results .radar-card"));
    state.currentCard = null;
    updateCurrentCard();
  }

  function updateCurrentCard() {
    const active = document.activeElement;
    const focused = active && active.closest ? active.closest(".radar-card") : null;
    const headerHeight = parseInt(getComputedStyle(document.documentElement).getPropertyValue("--header-height"), 10) || 60;
    let current = focused || (state.pointerCard && state.pointerCard.isConnected ? state.pointerCard : null);
    if (!current) {
      current = state.cards.find((card) => card.getBoundingClientRect().bottom >= headerHeight + 48)
        || state.cards[state.cards.length - 1]
        || null;
    }
    if (current !== state.currentCard) {
      state.currentCard = current;
      state.cards.forEach((card) => card.classList.toggle("is-active", card === current));
    }
  }

  async function renderFeed() {
    // 快速切换筛选时只让最后一次渲染生效，避免旧请求覆盖新结果。
    const token = (state.renderToken = (state.renderToken || 0) + 1);
    showPanel("feed-panel");
    renderFilterBar();
    const list = $("feed-list");
    list.replaceChildren();
    show("empty-state", false);
    show("loading-state", true);
    $("refresh-button").disabled = true;
    let feed;
    try {
      feed = await loadFeed(state.route.view);
    } catch (error) {
      if (token !== state.renderToken) return;
      show("loading-state", false);
      showError("加载失败：" + errorText(error));
      $("refresh-button").disabled = false;
      return;
    }
    if (token !== state.renderToken) return;
    show("error-banner", false);
    show("loading-state", false);
    $("refresh-button").disabled = false;
    renderModeBanner();
    renderFailureBanner(feed);
    renderTopicBar(feed);
    const entries = feed.items.filter((entry) => state.route.view !== "today" || Core.matchesFilter(entry, state.route.filter, state.route.topic));
    renderSummary(feed, entries);
    renderEmptyState(feed, entries);
    const rendered = [];
    if (state.route.mode === "event" && state.route.view === "today") {
      Core.groupByEvent(entries).forEach((group) => {
        const section = el("section", { class: "event-group", "aria-label": "事件 " + group.event_id });
        section.append(el("div", { class: "event-heading" }, [
          el("strong", { text: "事件" }),
          el("code", { text: group.event_id }),
          el("span", { text: group.entries.length + " 条" + (group.entries.length > 1 ? " · 官方发布与独立反例并列" : " · 单条") }),
        ]));
        const cards = el("div", { class: "event-cards" });
        group.entries.forEach((entry) => {
          cards.append(buildCard(feed, entry));
          rendered.push(entry);
        });
        section.append(cards);
        list.append(section);
      });
    } else {
      entries.forEach((entry) => {
        list.append(buildCard(feed, entry));
        rendered.push(entry);
      });
    }
    const savedKeys = rendered.map((entry) => keyOf(feed, entry));
    savedKeys.forEach(syncFeedback);
    trackCards();
    queueImpressions(feed, rendered);
  }

  /* ---------- 观察名单 ---------- */
  function derivedSources(feed) {
    const seen = new Map();
    feed.items.forEach((entry) => {
      const sourceId = entry.item.source_id || entry.item.source_platform;
      if (!seen.has(sourceId)) {
        const name = entry.item.source_name || sourceId;
        seen.set(sourceId, {
          source_id: sourceId,
          name: name + "（" + sourceId + "）",
          platform: entry.item.source_platform || "",
          url: "",
          state: "observing",
          discovered_via: "静态样本推导",
          samples_checked: 1,
        });
      } else {
        seen.get(sourceId).samples_checked += 1;
      }
    });
    return Array.from(seen.values());
  }

  async function loadSources() {
    if (state.sources) return state.sources;
    try {
      const result = await api("/sources");
      state.sources = result.sources || [];
      state.sourcesSimulated = result.simulated !== false;
    } catch (error) {
      const feed = await loadFeed("today");
      state.sources = derivedSources(feed);
      state.sourcesSimulated = true;
    }
    return state.sources;
  }

  function buildSourceRow(source) {
    const row = el("article", { class: "source-row", dataset: { sourceId: source.source_id } });
    const copy = el("div");
    copy.append(el("h3", { text: source.name || source.source_id }));
    copy.append(el("p", { class: "source-meta" }, [
      el("span", { text: (source.platform || "未知平台") + " · " + (source.state === "core" ? "核心信源" : source.state === "removed" ? "已移除" : "观察中") }),
      source.samples_checked !== undefined ? el("span", { text: "已抽查 " + source.samples_checked + " 篇" }) : "",
      el("span", { text: "发现路径：" + (source.discovered_via || "—") }),
    ].filter(Boolean)));
    if (source.url) copy.append(el("p", { class: "source-url" }, [el("a", { href: source.url, target: "_blank", rel: "noopener noreferrer", text: source.url })]));
    const actions = el("div", { class: "source-actions", role: "group", "aria-label": "处理 " + (source.name || source.source_id) });
    [["core", "核心"], ["observing", "继续观察"], ["removed", "移除"]].forEach(([value, label]) => {
      actions.append(el("button", {
        type: "button",
        class: "ghost-button",
        dataset: { state: value },
        "aria-pressed": String(source.state === value),
      }, label));
    });
    actions.addEventListener("click", (event) => {
      const button = event.target.closest("[data-state]");
      if (!button || button.getAttribute("aria-pressed") === "true") return;
      patchSource(source.source_id, button.dataset.state);
    });
    row.append(copy, actions);
    return row;
  }

  async function patchSource(sourceId, next) {
    const source = state.sources.find((item) => item.source_id === sourceId);
    const previous = source.state;
    source.state = next;
    renderSourceList();
    if (!state.api) {
      toast("已更新（静态样本，仅本页有效）：" + (source.name || sourceId) + " → " + next);
      return;
    }
    try {
      const updated = await api("/sources/" + encodeURIComponent(sourceId), { method: "PATCH", body: JSON.stringify({ state: next }) });
      Object.assign(source, updated);
      toast("已更新：" + (source.name || sourceId) + " → " + next + (state.simulated ? "（模拟）" : ""));
    } catch (error) {
      source.state = previous;
      toast("更新失败，已恢复：" + errorText(error), true);
    }
    renderSourceList();
  }

  function renderSourceList() {
    const list = $("sources-list");
    const groups = [
      ["observing", "候选（观察中，等待你的选择）"],
      ["core", "核心信源"],
      ["removed", "已移除"],
    ];
    const nodes = [];
    groups.forEach(([groupState, title]) => {
      const members = state.sources.filter((source) => (source.state || "observing") === groupState);
      if (!members.length) return;
      nodes.push(el("h2", { class: "event-heading", text: title + " · " + members.length + " 位" }));
      members.forEach((source) => nodes.push(buildSourceRow(source)));
    });
    list.replaceChildren(...nodes);
    show("sources-empty", !state.sources.length);
    const observing = state.sources.filter((source) => (source.state || "observing") === "observing").length;
    $("sources-summary").textContent = "观察中 " + observing + " 位（每周上限 10 位）" + (state.sourcesSimulated ? " · 模拟数据" : "");
  }

  async function renderSources() {
    showPanel("sources-panel");
    renderModeBanner();
    renderFailureBanner(null);
    try {
      await loadSources();
      state.simulated = state.simulated || state.sourcesSimulated;
      renderSourceList();
    } catch (error) {
      showError("观察名单加载失败：" + errorText(error));
    }
    state.cards = [];
  }

  /* ---------- 临时调查 ---------- */
  function isoDaysAgo(days) {
    const date = new Date(Date.now() - days * 86400000);
    return date.toISOString().slice(0, 10);
  }

  function setupInvestigateForm() {
    $("investigate-from").value = isoDaysAgo(29);
    $("investigate-to").value = isoDaysAgo(0);
  }

  async function renderInvestigate() {
    showPanel("investigate-panel");
    renderModeBanner();
    renderFailureBanner(null);
    state.cards = [];
    try {
      const [today, classic] = await Promise.all([loadFeed("today"), loadFeed("classic")]);
      const platforms = Core.sourcePlatforms([...today.items, ...classic.items]);
      const picker = $("investigate-sources");
      picker.replaceChildren(...platforms.map((group) => el("label", {}, [
        el("input", { type: "checkbox", name: "source", value: group.platform, checked: true }),
        group.name + "（" + group.platform + " · " + group.count + " 条）",
      ])));
      if (!platforms.length) picker.append(el("span", { class: "feedback-status", text: "暂无可选来源" }));
      renderModeBanner();
    } catch (error) {
      showError("来源列表加载失败：" + errorText(error));
    }
  }

  function localInvestigation(request) {
    const feed = state.feeds.get("today");
    const needle = request.topic.trim().toLowerCase();
    const start = request.date_from, end = request.date_to;
    const items = (feed ? feed.items : []).filter((entry) => {
      const haystack = [entry.item.title, entry.item.content, entry.analysis.claim].join(" ").toLowerCase();
      if (!haystack.includes(needle)) return false;
      if (!Core.matchesSources(entry, request.sources)) return false;
      const day = (entry.item.published_at || entry.item.collected_at || "").slice(0, 10);
      return !day || (start <= day && day <= end);
    });
    return { status: "completed", summary: "静态样本本地筛选：找到 " + items.length + " 条匹配（未调用后端）", items };
  }

  async function pollRun(runId) {
    for (let attempt = 0; attempt < 40; attempt += 1) {
      const run = await api("/runs/" + encodeURIComponent(runId));
      if (run.status === "completed") return run;
      if (run.status === "failed") throw new Error(run.summary || "运行失败");
      $("investigate-status").textContent = "运行中… " + (run.run_id || "") + (run.deduplicated ? "（已合并重复触发）" : "");
      await sleep(500);
    }
    throw new Error("等待运行完成超时");
  }

  function renderInvestigationResult(run, feedForCards) {
    const results = $("investigate-results");
    results.replaceChildren();
    $("investigate-status").textContent = run.summary || "";
    const items = run.items || [];
    if (!items.length) {
      results.append(el("div", { class: "empty-state" }, [
        el("span", { class: "empty-mark", "aria-hidden": "true", text: "∅" }),
        el("h2", { text: "调查范围内没有匹配内容" }),
        el("p", { text: "可以放宽日期范围、更换题目或勾选更多来源后重试。" }),
      ]));
    } else {
      results.append(el("h2", { class: "event-heading", text: "结果 " + items.length + " 条 · 只读" }));
      items.forEach((entry, index) => results.append(buildCard(feedForCards, { item: entry.item, analysis: entry.analysis || {}, candidate: entry.candidate || {}, position: index + 1 }, { feedback: false })));
    }
  }

  async function submitInvestigation(event) {
    event.preventDefault();
    const topic = $("investigate-topic").value.trim();
    const errorNode = $("investigate-form-error");
    errorNode.hidden = true;
    if (!topic) {
      errorNode.textContent = "请填写调查题目";
      errorNode.hidden = false;
      return;
    }
    if (state.investigating) return;
    state.investigating = true;
    $("investigate-submit").disabled = true;
    $("investigate-status").textContent = "已提交，运行中…";
    const request = {
      topic,
      date_from: $("investigate-from").value || isoDaysAgo(29),
      date_to: $("investigate-to").value || isoDaysAgo(0),
      sources: Array.from(document.querySelectorAll('#investigate-sources input[name="source"]:checked')).map((input) => input.value),
    };
    try {
      const feedForCards = await loadFeed("today");
      let run;
      if (state.api) {
        const created = await api("/runs", { method: "POST", body: JSON.stringify(Object.assign({ mode: "investigate" }, request)) });
        run = await pollRun(created.run_id);
        run.deduplicated = created.deduplicated;
      } else {
        run = localInvestigation(request);
      }
      renderInvestigationResult(run, feedForCards);
      toast(run.summary || "调查完成");
    } catch (error) {
      errorNode.textContent = "调查失败：" + errorText(error);
      errorNode.hidden = false;
      $("investigate-status").textContent = "";
    } finally {
      state.investigating = false;
      $("investigate-submit").disabled = false;
    }
  }

  /* ---------- 手动刷新：运行中合并重复触发 ---------- */
  async function refresh() {
    if (state.refreshing) return;
    state.refreshing = true;
    const button = $("refresh-button");
    button.disabled = true;
    const label = button.textContent;
    button.textContent = "刷新中…";
    try {
      if (state.api) {
        const created = await api("/runs", { method: "POST", body: JSON.stringify({ mode: "refresh" }) });
        if (created.status === "running") await pollRunForRefresh(created.run_id);
        state.feeds.clear();
        await renderFeed();
        toast(created.deduplicated ? "已有刷新在运行，已合并" : "刷新完成" + (state.simulated ? "（模拟）" : ""));
      } else {
        state.feeds.clear();
        await renderFeed();
        toast("静态样本：刷新无变化（模拟）");
      }
    } catch (error) {
      toast("刷新失败：" + errorText(error), true);
    } finally {
      button.textContent = label;
      button.disabled = false;
      state.refreshing = false;
    }
  }

  async function pollRunForRefresh(runId) {
    for (let attempt = 0; attempt < 40; attempt += 1) {
      const run = await api("/runs/" + encodeURIComponent(runId));
      if (run.status === "completed") return run;
      if (run.status === "failed") throw new Error(run.summary || "刷新失败");
      await sleep(500);
    }
    throw new Error("等待刷新完成超时");
  }

  /* ---------- 键盘 A–E / S / Z：作用于当前卡片（焦点所在或视口首条） ---------- */
  function handleShortcut(event) {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const action = Core.shortcutAction(event.key, event.target);
    if (!action) return;
    const card = state.currentCard;
    if (!card || !card._entry) return;
    const block = card.querySelector(".feedback");
    if (!block) return;
    event.preventDefault();
    const { _feed: feed, _entry: entry } = card;
    if (action.action === "grade") setGrade(feed, entry, action.grade);
    else if (action.action === "save") toggleSaved(feed, entry);
    else undo(feed, entry);
  }

  /* ---------- 事件绑定与启动 ---------- */
  function bind() {
    window.addEventListener("hashchange", applyRoute);
    document.addEventListener("keydown", handleShortcut);
    // 未捕获异常显示在错误条，避免页面静默空白。
    window.addEventListener("error", (event) => showError("页面脚本错误：" + (event.message || "未知")));
    window.addEventListener("unhandledrejection", (event) => showError("页面脚本错误：" + errorText(event.reason)));
    document.addEventListener("focusin", updateCurrentCard);
    window.addEventListener("scroll", () => {
      state.pointerCard = null;
      requestAnimationFrame(updateCurrentCard);
    }, { passive: true });
    document.addEventListener("pointerdown", (event) => {
      const card = event.target.closest(".radar-card");
      state.pointerCard = card || null;
      if (card) updateCurrentCard();
    });
    $("filter-bar").addEventListener("click", (event) => {
      const chip = event.target.closest("[data-filter]");
      if (chip) setRoute({ filter: chip.dataset.filter, topic: "" });
    });
    $("topic-bar").addEventListener("click", (event) => {
      const chip = event.target.closest("[data-topic]");
      if (chip) setRoute({ topic: state.route.topic === chip.dataset.topic ? "" : chip.dataset.topic });
    });
    $("mode-toggle").addEventListener("click", (event) => {
      const button = event.target.closest("[data-mode]");
      if (button) setRoute({ mode: button.dataset.mode });
    });
    $("empty-reset").addEventListener("click", () => setRoute({ filter: "all", topic: "" }));
    $("failure-dismiss").addEventListener("click", () => {
      state.failuresDismissed = true;
      $("failure-banner").hidden = true;
    });
    $("refresh-button").addEventListener("click", refresh);
    $("investigate-form").addEventListener("submit", submitInvestigation);
    setupInvestigateForm();
  }

  function syncModeToggle() {
    document.querySelectorAll("#mode-toggle button").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.mode === state.route.mode));
    });
  }

  loadCache();
  bind();
  applyRoute();
})();
