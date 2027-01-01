/* RepoCourier 阅读首页（WEB-03）· 片段与页面渲染。依赖 window.RadarApp（radar-api.js）。 */
(function (root) {
  "use strict";

  const A = root.RadarApp;
  const { Core, state, t, el, btn, link, div, flat, icon } = A;
  const app = document.getElementById("app");
  const WEEKLY_LIMIT = 10;

  /* ================= 片段 ================= */
  const categoryClass = { practical: "", official: "c1", tools: "c2", frontier: "c3" };

  function platformIcon(entry) {
    const platform = String(entry.item.source_platform || "").toLowerCase();
    if (platform === "github") return ["GH", "c2"];
    if (platform === "hackernews" || platform === "hn") return ["Y", "c3"];
    if (platform === "x" || platform === "twitter") return ["𝕏", ""];
    if (platform === "rss" || platform === "blog") return ["R", "c1"];
    return [String(entry.item.source_name || platform || "?").charAt(0).toUpperCase(), "c1"];
  }

  function dateText(entry) {
    return Core.formatDate(entry.item.published_at || entry.item.collected_at, state.lang);
  }

  function metaLine(entry) {
    const meta = div("meta");
    meta.append(el("span", { class: "tag " + categoryClass[Core.categoryOf(entry)], text: Core.categoryLabel(Core.categoryOf(entry), state.lang) }));
    Array.from(Core.basesOf(entry)).forEach((basis) => {
      const low = basis === "unverified" || basis === "secondary";
      meta.append(el("span", { class: "tag basis" + (low ? " low" : ""), text: Core.basisLabel(basis, state.lang) }));
    });
    const item = entry.item;
    const [mark, tone] = platformIcon(entry);
    const author = item.author || item.source_name || item.source_id || "";
    const url = Core.safeUrl(item.url);
    const iconBox = el("span", { class: "srcicon " + tone, "aria-hidden": "true", text: mark });
    meta.append(url
      ? link({ class: "src", href: url, title: item.source_name || item.source_platform || "" }, iconBox, author)
      : el("span", { class: "src" }, iconBox, author));
    const date = dateText(entry);
    if (date) meta.append(el("span", { class: "dot", "aria-hidden": "true", text: "·" }), el("span", { text: date }));
    return meta;
  }

  function markButton(key, large) {
    const on = A.feedbackState(key).saved;
    const node = btn({
      class: large ? "mark" + (on ? " on" : "") : "ico mark" + (on ? " on active" : ""),
      dataset: { save: key }, "aria-pressed": String(on), "aria-label": on ? t("unsave") : t("save"), title: on ? t("unsave") : t("save"),
    }, icon("bookmark", large ? 17 : 19), large ? el("span", { text: on ? t("saved") : t("save") }) : "");
    A.registerWidget(key, "saves", node);
    return node;
  }

  function gradesWidget(key) {
    const current = A.feedbackState(key);
    const widget = div("grades flex");
    widget.append(el("span", { class: "gradeLabel" + (current.grade ? " on" : ""), text: current.grade ? Core.gradeLabel(current.grade, state.lang) : t("rate") }));
    Core.GRADES.forEach((grade) => widget.append(btn({
      class: "grade" + (current.grade === grade ? " sel" : ""), dataset: { rate: key, grade }, "aria-pressed": String(current.grade === grade),
      "aria-label": grade + " · " + Core.gradeLabel(grade, state.lang), title: grade + " · " + Core.gradeLabel(grade, state.lang),
    }, grade)));
    A.registerWidget(key, "grades", widget);
    return widget;
  }

  function originalLink(entry, text) {
    const url = Core.safeUrl(entry.item.url);
    return url
      ? link({ class: "link", href: url, title: t("original") }, text || t("original"), icon("external", 15))
      : el("span", { class: "tiny", text: "—" });
  }

  function findingOf(entry) {
    const finding = Core.findingOf(entry);
    if (finding.pending) return { text: t("pending"), pending: true, low: false };
    return { text: finding.text, pending: false, low: Core.reliabilityOf(entry) === "low" };
  }

  function entryNode(feed, entry) {
    const key = A.keyOf(feed, entry);
    const finding = findingOf(entry);
    const node = el("article", { class: "entry", dataset: { item: key, entry: entry.item.item_id } });
    node.append(metaLine(entry), markButton(key, false));
    node.append(el("h2", {}, btn({ class: "title", dataset: { read: key }, title: t("read") }, entry.item.title || entry.item.item_id)));
    node.append(el("p", {
      class: "desc" + (finding.pending ? " pending" : finding.low ? " lead" : ""),
      text: finding.pending ? finding.text : (finding.low ? t("lead") + "：" + finding.text : finding.text),
    }));
    const actions = div(
      "flex",
      btn({ class: "link", dataset: { read: key }, title: t("read") }, t("read")),
      originalLink(entry),
    );
    node.append(div("flex between rowend", gradesWidget(key), actions));
    return node;
  }

  function heroNode(feed, entry) {
    const key = A.keyOf(feed, entry);
    const finding = findingOf(entry);
    const slot = el("div", { class: "scene-slot", "aria-hidden": "true" });
    slot.innerHTML = root.RadarArt.scene();
    const meta = div("meta",
      el("span", { class: "tag" }, icon("star", 14), t("topStory")),
      el("span", { text: (entry.item.author || entry.item.source_name || "") + " · " + (entry.item.source_platform || "") }));
    const date = dateText(entry);
    if (date) meta.append(el("span", { class: "dot", "aria-hidden": "true", text: "·" }), el("span", { text: date }));
    const feature = div("feature", meta,
      el("h2", {}, btn({ dataset: { read: key }, title: t("read") }, entry.item.title || entry.item.item_id)),
      el("p", { class: "desc" + (finding.pending ? " pending" : ""), text: finding.text }),
      div("flex actions", btn({ class: "btn main", dataset: { read: key } }, t("read")), markButton(key, true), originalLink(entry)));
    const hero = el("section", { class: "hero", dataset: { item: key }, "aria-label": t("topStory") });
    hero.append(slot.firstElementChild, feature);
    return hero;
  }

  function titleBar(title, subParts, actions) {
    return div("top flex between",
      div("", div("flex", el("h1", { text: title }), state.simulated ? el("span", { class: "sample", title: t("sampleNote") }, t("sample")) : ""),
        div("flex muted date", ...flat(subParts))),
      div("flex", ...flat(actions)));
  }

  function banner(kind, title, lines, note, action, extra) {
    const copy = div("banner-copy", el("strong", { text: title }));
    if (lines && lines.length) copy.append(el("ul", {}, lines.map((line) => el("li", { text: line }))));
    if (note) copy.append(el("p", { class: "tiny", text: note }));
    const node = el("div", { class: "banner " + kind, role: kind === "error" ? "alert" : "status" });
    node.append(icon(kind === "info" ? "link" : "alert", 18), copy);
    if (action) node.append(action);
    if (extra) node.append(extra);
    return node;
  }

  function retryButton() {
    return btn({ class: "btn small", dataset: { refresh: "" }, disabled: state.refreshing }, t("retry"));
  }
  function refreshButton() {
    return btn({ class: "btn" + (state.refreshing ? " spinner" : ""), dataset: { refresh: "" }, disabled: state.refreshing, title: t("refreshHint"), "aria-label": t("refresh") },
      icon("refresh", 16), el("span", { class: "wide", text: state.refreshing ? t("refreshing") : t("refresh") }));
  }
  function investigateButton() {
    return btn({ class: "btn main", dataset: { show: "invest" } }, icon("scan", 17), t("investigate"));
  }
  function emptyNode(iconName, title, body, actions) {
    const node = div("empty", icon(iconName, 26), el("h2", { text: title }), el("p", { text: body }));
    if (actions && actions.length) node.append(div("flex actions", ...actions));
    return node;
  }

  /* ================= 列表计算 ================= */
  function filtersActive() {
    return state.route.tab !== "all" || Boolean(state.route.topic) || Boolean(state.route.source) || state.route.evidence;
  }
  function filterLabels() {
    return [
      state.route.source, state.route.evidence ? t("evidenceOnly") : "",
      state.route.tab !== "all" ? Core.TABS.find((tab) => tab.id === state.route.tab).label : "",
      state.route.topic ? t("browseTopic") + "：" + state.route.topic : "",
    ].filter(Boolean).join(" · ");
  }
  function currentList() {
    const route = state.route;
    if (route.page === "saved") return A.allLoadedEntries().filter(({ feed, entry }) => A.feedbackState(A.keyOf(feed, entry)).saved);
    if (state.q.trim()) return A.allLoadedEntries().filter(({ entry }) => Core.searchMatches(entry, state.q));
    const view = route.page === "classic" ? "classic" : route.page === "archive" ? "archive" : "today";
    const feed = state.feeds.get(view);
    if (!feed) return [];
    const filters = { topic: route.topic, source: route.source, evidenceOnly: route.evidence };
    return feed.items
      .filter((entry) => route.page !== "today" || (Core.matchesTab(entry, route.tab) && Core.matchesFilters(entry, filters)))
      .map((entry) => ({ feed, entry }));
  }
  function sheetEntries(list, byEvent) {
    const nodes = [];
    if (byEvent && list.length) {
      Core.groupByEvent(list.map((item) => item.entry)).forEach((group) => {
        nodes.push(div("event-head", el("strong", { text: t("related") }), el("code", { text: group.event_id }), el("span", { text: group.entries.length + " " + t("items") })));
        group.entries.forEach((entry) => nodes.push(entryNode(list[0].feed, entry)));
      });
    } else {
      list.forEach(({ feed, entry }) => nodes.push(entryNode(feed, entry)));
    }
    return nodes;
  }

  /* ================= 右栏 ================= */
  function sourceRow(source) {
    const observing = (source.state || "observing") === "observing";
    return div("source flex",
      el("span", { class: "circle avatar c" + ((source.name || "").length % 3) }, String(source.name || "?").slice(0, 1).toUpperCase()),
      div("", el("b", { text: source.name || source.source_id }), el("small", { text: (source.platform || "") + (source.discovered_via ? " · " + source.discovered_via : "") })),
      btn({ class: "btn small right", dataset: { follow: source.source_id }, "aria-pressed": String(observing), title: observing ? t("remove") : t("observe") },
        icon(observing ? "tick" : "plus", 14), observing ? t("observing") : t("observe")));
  }

  function asideNode() {
    const today = state.feeds.get("today") || { items: [] };
    const topics = Core.topics(today.items);
    const icons = ["terminal", "bubble", "wave"];
    const topicList = div("sheet side",
      el("h2", { class: "flex" }, icon("layers", 19), t("topicTracking")),
      ...topics.map((topic, index) => btn({ class: "topic", dataset: { topic }, title: t("browseTopic") },
        el("span", { class: "circle c" + (index % 3) }, icon(icons[index % 3], 19)),
        div("", el("b", { text: topic }), el("small", { text: t("relatedItems", { count: today.items.filter((entry) => Core.matchesFilters(entry, { topic })).length }) })),
        icon("next", 16))));
    const observing = (state.sources || []).filter((source) => (source.state || "observing") === "observing").slice(0, 3);
    const discovery = div("sheet side",
      div("flex between", el("h2", { class: "flex" }, icon("radio", 20), t("sourceDiscovery")), btn({ class: "link more", dataset: { page: "sources" } }, t("viewAll"))),
      ...(observing.length ? observing.map(sourceRow) : [el("p", { class: "subtle", text: state.api.sources === false ? t("notConnected", { name: "sources" }) : t("emptySources") })]));
    return el("aside", { class: "aside", "aria-label": t("topicTracking") }, topicList, discovery);
  }

  /* ================= 提示条 / 状态行 ================= */
  function pageBanners(view) {
    const feed = state.feeds.get(view) || { items: [], failures: [] };
    const meta = state.feedMeta.get(view) || {};
    const nodes = [];
    if (meta.error) {
      const disconnected = state.api.feed === false;
      nodes.push(banner(disconnected ? "info" : "error",
        disconnected ? t("notConnected", { name: "feed" }) : t("loadFailed", { message: A.errorText(meta.error) }), [],
        disconnected ? t("noReadable") : meta.fromCache ? t("showLastAfterError", { date: Core.formatDateTime(meta.cachedAt, state.lang) }) : t("noReadable"),
        disconnected ? null : retryButton()));
    } else if (feed.items.length === 0 && feed.failures.length) {
      nodes.push(banner("warn", t("sourcesFailedAll"), feed.failures.map((failure) => Core.describeFailure(failure, state.lang)),
        meta.fromCache ? t("showLast", { date: Core.formatDateTime(meta.cachedAt, state.lang) }) : t("collectFailedBody"), retryButton()));
    } else if (feed.items.length > 0 && feed.failures.length && !state.failuresDismissed) {
      nodes.push(banner("warn", t("failuresTitle", { count: feed.failures.length }), feed.failures.map((failure) => Core.describeFailure(failure, state.lang)),
        t("failuresNote") + " " + t("lastUpdate") + "：" + (feed.lastUpdated ? Core.formatDateTime(feed.lastUpdated, state.lang) : t("noUpdate")),
        retryButton(), btn({ class: "link", dataset: { dismiss: "" } }, t("close"))));
    }
    return nodes;
  }

  function pageStatus() {
    const parts = flat([
      state.refreshing ? [icon("refresh", 14), el("span", { text: t("refreshing") + (state.refreshMerged ? " · " + t("toastRefreshMerged") : "") })] : "",
      state.simulated ? el("span", { text: t("sampleNote") }) : "",
    ]);
    return parts.length ? el("div", { class: "status-line", "aria-live": "polite" }, ...parts) : null;
  }

  /* ================= 页面：今日 / 经典 / 收藏 / 搜索 ================= */
  function toolbar() {
    return div("flex between tools",
      div("tabs flex", ...Core.TABS.map((tab) => btn({ class: state.route.tab === tab.id ? "on" : "", dataset: { tab: tab.id }, "aria-pressed": String(state.route.tab === tab.id) }, tab.label))),
      btn({ class: "link" + (state.route.byEvent ? " on" : ""), dataset: { event: "" }, "aria-pressed": String(state.route.byEvent) }, icon("layers", 16), t("byEvent")),
      btn({ class: "link" + (state.route.topic || state.route.source || state.route.evidence ? " on" : ""), dataset: { show: "filter" }, title: t("filterItems") }, icon("filter", 16), t("filter")));
  }

  function emptyFor(view, feed) {
    const meta = state.feedMeta.get(view) || {};
    if (state.route.page === "saved") return emptyNode("bookmark", t("emptySavedTitle"), t("emptySavedBody"), [btn({ class: "btn", dataset: { page: "today" } }, t("backHome"))]);
    if (state.route.page === "archive") return emptyNode("scan", t("emptyArchiveTitle"), t("emptyArchiveBody"), [btn({ class: "btn", dataset: { page: "today" } }, t("backHome"))]);
    if (state.q.trim() || filtersActive()) return emptyNode("search", t("emptySearchTitle"), t("emptySearchBody"), [btn({ class: "btn", dataset: { page: "today" } }, t("backHome"))]);
    if (meta.error) return emptyNode("alert", t("noReadable"), t("collectFailedBody"), [retryButton()]);
    if (feed.items.length === 0 && feed.failures.length && !meta.fromCache) return emptyNode("alert", t("collectFailedTitle"), t("collectFailedBody"), [retryButton()]);
    if (feed.items.length === 0) {
      return emptyNode("scan", t("firstTitle"), t("firstBody"), [
        btn({ class: "btn main", dataset: { refresh: "" }, disabled: state.refreshing }, t("firstAction")),
        btn({ class: "btn", dataset: { show: "settings", menu: "prefs" } }, t("adjust")),
      ]);
    }
    return emptyNode("search", t("emptyTodayTitle"), t("emptyTodayBody"));
  }

  function feedPage(view) {
    const feed = state.feeds.get(view) || state.feeds.get("today");
    const list = currentList();
    const isToday = state.route.page === "today" && !state.q.trim();
    const title = state.q.trim() ? t("searchResults") : state.route.page === "saved" ? t("navSaved") : view === "classic" ? t("navClassic") : view === "archive" ? t("navArchive") : (state.route.topic || t("navToday"));
    const sub = [];
    if (isToday) sub.push(el("span", { text: Core.todayLabel(state.lang) }));
    sub.push(el("span", { text: t("lastUpdate") + "：" + (feed.lastUpdated ? Core.formatDateTime(feed.lastUpdated, state.lang) : t("noUpdate")) }));
    sub.push(el("span", { text: "共 " + list.length + " " + t("items") }));
    if (state.q.trim()) sub.push(el("span", { text: t("localOnly") }));
    app.append(titleBar(title, sub, [refreshButton(), investigateButton()]));
    const status = pageStatus();
    if (status) app.append(status);
    pageBanners(view).forEach((node) => app.append(node));
    const sheet = el("section", { class: "sheet", "aria-label": title });
    let headline = null;
    if (isToday) {
      sheet.append(toolbar());
      if (filtersActive()) sheet.append(div("flex between block tight", el("span", { class: "tiny", text: t("filtered", { labels: filterLabels() }) }), btn({ class: "link green", dataset: { page: "today" }, title: t("backToday") }, t("backToday"))));
      else headline = Core.selectHeadline(list.map((item) => item.entry), false);
    }
    const rest = headline ? list.filter(({ entry }) => entry.item.item_id !== headline.item.item_id) : list;
    if (!rest.length && !headline) sheet.append(emptyFor(view, feed));
    else sheet.append(...sheetEntries(rest, isToday && state.route.byEvent));
    if (headline) app.append(heroNode(state.feeds.get("today"), headline));
    app.append(div("columns", sheet, asideNode()));
    const rendered = rest.slice();
    if (headline) rendered.unshift({ feed: state.feeds.get("today"), entry: headline });
    return rendered;
  }

  /* ================= 页面：信源库 ================= */
  function sourcesStateLabel(value) { return value === "core" ? t("core") : value === "removed" ? t("removed") : t("observing"); }

  function sourceDetailRow(source) {
    const current = source.state || "observing";
    const node = div("source-row flex between",
      div("",
        div("flex", el("b", { text: source.name || source.source_id }), el("span", { class: "tag" + (current === "core" ? " c1" : current === "removed" ? " low" : ""), text: sourcesStateLabel(current) })),
        el("p", { class: "tiny meta", text: [source.platform, t("foundVia") + "：" + (source.discovered_via || "—"), source.samples_checked !== undefined ? t("samples", { count: source.samples_checked }) : ""].filter(Boolean).join(" · ") }),
        Core.safeUrl(source.url) ? link({ class: "link tiny", href: Core.safeUrl(source.url) }, t("samplePost"), icon("external", 14)) : ""),
      div("flex actions", [["core", "makeCore"], ["observing", "keepObserving"], ["removed", "remove"]]
        .map(([value, key]) => btn({ class: "btn small", dataset: { state: value, sourceId: source.source_id }, "aria-pressed": String(current === value) }, t(key)))));
    return node;
  }

  function legacyChannelsCard() {
    const card = div("sheet side",
      el("h2", { class: "flex" }, icon("radio", 19), t("legacyChannels")),
      el("p", { class: "subtle", text: t("legacyNote") }),
      link({ class: "link green", href: "/preview" }, t("legacyHint"), icon("external", 14)));
    A.loadOptions().then((options) => {
      if (!card.isConnected) return;
      card.append(...(options.length ? options.map((option) => div("kv", div("", el("b", { text: option.title || option.id }), el("div", { class: "tiny", text: (option.source_count || 0) + " " + t("items") })))) : [el("p", { class: "tiny", text: state.api.options === "error" ? t("requestFailed") : "—" })]));
    });
    return card;
  }

  async function renderSources(token) {
    app.replaceChildren();
    let sources = [];
    try { sources = await A.loadSources(); } catch (error) { state.api.sources = error.status === 404 ? false : "error"; }
    if (token !== state.renderToken) return;
    const observing = sources.filter((source) => (source.state || "observing") === "observing");
    const core = sources.filter((source) => source.state === "core");
    const removed = sources.filter((source) => source.state === "removed");
    app.append(titleBar(t("navSources"), [el("span", { text: t("weekly") + " " + observing.length + "/" + WEEKLY_LIMIT }), state.api.sources === false ? el("span", { text: t("notConnected", { name: "sources" }) }) : ""], [refreshButton(), investigateButton()]));
    app.append(el("p", { class: "tiny", text: t("srcIntro") }));
    const groups = [[t("weekly"), observing], [t("core"), core], [t("removed"), removed]];
    const left = div("sheet", ...flat(groups.map(([label, members]) => [
      el("h2", { class: "section-title", text: label + " · " + members.length }),
      members.length ? members.map(sourceDetailRow) : el("p", { class: "tiny block", text: label === t("weekly") ? t("emptySources") + "：" + t("emptySourcesBody") : "—" }),
    ])));
    app.append(div("columns sources-page", left, el("aside", { class: "aside" }, legacyChannelsCard())));
  }

  /* ================= 页面：临时调查结果 ================= */
  function investigatePage() {
    const inv = state.investigate;
    const items = inv.items || [];
    app.append(titleBar(t("investigation"), [el("span", { text: "“" + inv.request.topic.slice(0, 20) + "”" }), el("span", { text: items.length + " " + t("items") }), el("span", { text: t("invNote") })],
      [btn({ class: "btn", dataset: { back: "" } }, icon("next", 16), t("backToday"))]));
    const status = pageStatus();
    if (status) app.append(status);
    const sheet = el("section", { class: "sheet", "aria-label": t("investigation") });
    const rendered = [];
    if (inv.status === "running") {
      sheet.append(div("block", el("div", { class: "run-status" }, icon("refresh", 14), " " + t("invRunning") + (inv.merged ? " · " + t("invMerged") : ""))));
    } else if (items.length) {
      items.forEach((entry, index) => {
        const wrapped = { item: entry.item, analysis: entry.analysis || {}, candidate: entry.candidate || {}, position: index + 1 };
        sheet.append(entryNode(inv.feed, wrapped));
        rendered.push({ feed: inv.feed, entry: wrapped });
      });
    } else {
      sheet.append(emptyNode("scan", t("invEmpty"), t("invEmptyBody"), [btn({ class: "btn", dataset: { show: "invest" } }, t("investigate"))]));
    }
    app.append(div("columns", sheet, asideNode()));
    return rendered;
  }

  /* ================= 渲染入口 ================= */
  function renderChrome() {
    document.documentElement.lang = state.lang === "en" ? "en" : "zh-CN";
    document.title = state.lang === "en" ? "RepoCourier · Personal radar" : "RepoCourier · 个人情报雷达";
    const nav = document.getElementById("nav");
    nav.replaceChildren();
    [["today", "navToday"], ["archive", "navArchive"], ["saved", "navSaved"], ["classic", "navClassic"], ["sources", "navSources"]].forEach(([page, key]) => {
      const on = state.route.page === page && !state.q.trim() && !state.investigate;
      nav.append(btn({ class: on ? "on" : "", dataset: { page }, "aria-current": on ? "page" : "false" }, t(key)));
    });
    const settings = document.getElementById("settings-button");
    settings.setAttribute("aria-label", t("settings"));
    settings.title = t("settings");
    const search = document.getElementById("query");
    search.placeholder = t("search");
    search.setAttribute("aria-label", t("searchAll"));
    document.getElementById("foot").replaceChildren(
      el("span", { text: t("footer") }), el("span", { class: "dot", "aria-hidden": "true", text: "·" }),
      link({ class: "green", href: "/preview" }, t("openPreview")),
      state.simulated ? [el("span", { class: "dot", "aria-hidden": "true", text: "·" }), el("span", { text: t("footerSample") })] : "");
  }

  async function render(options) {
    const opts = options || {};
    const token = (state.renderToken = state.renderToken + 1);
    state.widgets = new Map();
    renderChrome();
    if (state.route.page === "sources") { await renderSources(token); return; }
    app.replaceChildren();
    await A.loadFeed("today");
    if (token !== state.renderToken) return;
    if (state.route.page === "classic" || state.route.page === "saved" || state.q.trim()) await A.loadFeed("classic");
    if (token !== state.renderToken) return;
    if (state.route.page === "archive" || state.route.page === "saved" || state.q.trim()) await A.loadFeed("archive");
    if (token !== state.renderToken) return;
    if (state.sources === null && state.api.sources !== false) {
      try { await A.loadSources(); } catch (error) { state.api.sources = error.status === 404 ? false : "error"; }
    }
    if (token !== state.renderToken) return;
    const view = state.route.page === "classic" ? "classic" : state.route.page === "archive" ? "archive" : "today";
    const rendered = state.investigate ? investigatePage() : feedPage(view);
    const groups = new Map();
    rendered.forEach(({ feed, entry }) => {
      A.syncItem(A.keyOf(feed, entry));
      if (!groups.has(feed)) groups.set(feed, []);
      groups.get(feed).push(entry);
    });
    groups.forEach((entries, feed) => A.queueImpressions(feed, entries));
    highlightActive();
    if (state.dialog.mode === "read" && root.RadarApp.reopenDetails) root.RadarApp.reopenDetails();
    if (opts.scrollTop) window.scrollTo(0, 0);
  }

  function highlightActive() {
    app.querySelectorAll(".entry, .hero").forEach((node) => node.classList.toggle("is-active", node.dataset.item === state.activeItem));
  }

  A.render = render;
  A.fragments = { banner, emptyNode, retryButton, refreshButton, investigateButton, metaLine, markButton, gradesWidget, originalLink, findingOf, titleBar, sourceDetailRow, legacyChannelsCard };
  A.highlightActive = highlightActive;
})(typeof window !== "undefined" ? window : globalThis);
