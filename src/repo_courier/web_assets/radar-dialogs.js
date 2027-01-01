/* RepoCourier 阅读首页（WEB-03）· 对话框、事件委托、键盘与启动。依赖 window.RadarApp。 */
(function (root) {
  "use strict";

  const A = root.RadarApp;
  const { Core, state, t, el, btn, link, div, flat, icon } = A;
  const dlg = document.getElementById("dialog");
  const app = document.getElementById("app");
  const query = document.getElementById("query");
  const LANG_KEY = "repo-courier-language";
  const PROJECT_URL = "https://github.com/datawhalechina/omni-info-radar";

  /* ================= 面板公共 ================= */
  function openPanel(title, body) {
    dlg.replaceChildren(
      div("dh flex between", el("h2", { id: "dialog-title", text: title }), btn({ class: "ico", dataset: { close: "" }, "aria-label": t("close"), title: t("close") }, icon("close", 21))),
      div("body", body));
    if (!dlg.open) {
      dlg.showModal();
      document.body.classList.add("is-locked");
    }
    dlg.scrollTop = 0;
  }

  function closeDialog() {
    if (dlg.open) dlg.close();
    document.body.classList.remove("is-locked");
    const opener = state.dialog.opener;
    state.dialog = { mode: "", opener: null, itemId: null, menu: state.dialog.menu || "prefs" };
    if (opener && opener.isConnected) opener.focus({ preventScroll: true });
  }

  /* ================= 详情：核心信息 → 为何值得看 → 步骤和结果 → 限制 → 原文与评论入口 ================= */
  function openDetails(key, opener) {
    const found = A.findEntry(key);
    if (!found) return;
    const { feed, entry } = found;
    const finding = A.fragments.findingOf(entry);
    const body = div("stack");
    body.append(A.fragments.metaLine(entry), el("h1", { text: entry.item.title || entry.item.item_id }));
    const oneLiner = finding.pending
      ? t("pendingBody")
      : (finding.low ? t("lead") + "：" : "") + finding.text;
    const brief = String((entry.analysis && entry.analysis.brief) || "").trim();
    body.append(
      div(
        "evidence",
        el("h3", { class: "green", text: "一句话概括" }),
        el("p", { class: "desc" + (finding.pending ? " pending" : finding.low ? " lead" : ""), text: oneLiner }),
      ),
    );
    if (brief) {
      const briefNodes = String(brief)
        .split(/\r?\n+/)
        .map((line) => line.trim())
        .filter(Boolean)
        .map((line) => {
          const match = line.match(/^(【[^】]+】)\s*(.*)$/);
          if (match) {
            return el("p", { class: "desc" }, el("strong", { text: match[1] + " " }), match[2]);
          }
          return el("p", { class: "desc", text: line });
        });
      body.append(
        div(
          "",
          el("h3", { text: "重点导读" }),
          ...briefNodes,
        ),
      );
    }
    const sections = Core.originalSections(entry);
    if (sections.steps.length || sections.effects.length) {
      const stepParts = flat([
        sections.steps.length ? el("ul", {}, sections.steps.map((line) => el("li", { text: line }))) : "",
        sections.effects.length ? el("ul", {}, sections.effects.map((line) => el("li", { text: line }))) : "",
      ]);
      body.append(div("", el("h3", { text: t("steps") }), ...stepParts));
    } else if (sections.excerpt) {
      if (!brief) {
        body.append(div("", el("h3", { text: "内容摘录" }), el("p", { class: "desc", text: sections.excerpt })));
      } else {
        const rawBox = el(
          "details",
          { class: "tiny" },
          el("summary", { text: "展开原始正文/摘录" }),
          el("p", { class: "desc", text: sections.excerpt }),
        );
        body.append(rawBox);
      }
    }
    const limits = Core.originalSections(entry).limitations.filter(Boolean);
    const unknowns = (entry.analysis.unknowns || []).filter(Boolean);
    body.append(div("", el("h3", { text: t("limits") }),
      limits.length || unknowns.length ? el("ul", {}, [...limits, ...unknowns].map((line) => el("li", { text: String(line) }))) : el("p", { class: "desc", text: t("noLimits") })));
    const links = div("stack");
    links.append(el("h3", { text: t("originalDiscussion") }));
    const url = Core.safeUrl(entry.item.url);
    const discussion = Core.safeUrl(entry.item.external_url);
    if (url) links.append(link({ class: "link", href: url }, t("original"), icon("external", 15)));
    if (discussion && discussion !== url) links.append(link({ class: "link", href: discussion }, t("discussion"), icon("external", 15)));
    (entry.analysis.evidence || []).filter(Boolean).forEach((proof) => {
      const proofUrl = Core.safeUrl(proof.url);
      links.append(div("flex", el("span", { class: "tag basis", text: Core.basisLabel(proof.basis, state.lang) }),
        proofUrl ? link({ class: "link tiny", href: proofUrl }, proof.locator || proof.url) : el("span", { class: "tiny", text: proof.locator || "" })));
    });
    if (!url && !(entry.analysis.evidence || []).length) links.append(el("p", { class: "tiny", text: "—" }));
    const folded = Core.foldedUnder(entry, feed.folded || []);
    if (folded.length) {
      links.append(el("h3", { text: t("foldedTitle", { count: folded.length }) }), el("p", { class: "tiny", text: t("foldedNote") }));
      folded.forEach((item) => links.append(div("flex", el("span", { class: "tag basis low", text: Core.basisLabel(Array.from(Core.basesOf(item))[0], state.lang) }), el("span", { class: "desc", text: (item.candidate.reason || "") + " · " + (item.item.title || "") }))));
    }
    const related = (feed.items || []).filter((item) => item !== entry && Core.eventIdOf(item) === Core.eventIdOf(entry));
    if (related.length) {
      links.append(el("h3", { text: t("related") }));
      related.forEach((item) => links.append(div("flex", el("span", { class: "tag basis", text: Core.categoryLabel(Core.categoryOf(item), state.lang) }),
        btn({ class: "link", dataset: { read: A.keyOf(feed, item) }, title: t("read") }, item.item.title || item.item.item_id))));
    }
    body.append(links);
    body.append(div("flex between rowend", A.fragments.gradesWidget(key), A.fragments.markButton(key, true)));
    body.append(el("p", { class: "legend", text: t("legend") }));
    const openerNode = opener || (state.dialog.mode === "read" ? state.dialog.opener : null) || document.activeElement;
    openPanel(t("details"), body);
    state.dialog = { mode: "read", opener: openerNode, itemId: key, menu: state.dialog.menu };
    A.syncItem(key);
  }
  A.reopenDetails = () => { if (state.dialog.itemId) openDetails(state.dialog.itemId, state.dialog.opener); };

  /* ================= 筛选 ================= */
  function openFilter() {
    const feeds = ["today", "classic"].map((view) => state.feeds.get(view)).filter(Boolean);
    const platforms = Core.sourcePlatforms(feeds.flatMap((feed) => feed.items));
    const topics = Core.topics((state.feeds.get("today") || { items: [] }).items);
    const form = el("form", { id: "filter-form", class: "stack" });
    form.append(el("h3", { text: t("sourceField") }), div("group",
      el("label", { class: "pill" }, el("input", { type: "radio", name: "source", value: "", checked: !state.route.source }), t("allSources")),
      ...platforms.map((group) => el("label", { class: "pill" }, el("input", { type: "radio", name: "source", value: group.platform, checked: state.route.source === group.platform }), group.name + "（" + group.platform + "）"))));
    if (topics.length) {
      form.append(el("h3", { text: t("topicTracking") }), div("group",
        el("label", { class: "pill" }, el("input", { type: "radio", name: "topic", value: "", checked: !state.route.topic }), t("tabAll")),
        ...topics.map((topic) => el("label", { class: "pill" }, el("input", { type: "radio", name: "topic", value: topic, checked: state.route.topic === topic }), topic))));
    }
    form.append(el("label", { class: "flex" }, el("input", { type: "checkbox", name: "evidence", checked: state.route.evidence }), " " + t("evidenceOnly")));
    form.append(div("flex between", btn({ class: "btn", dataset: { resetFilter: "" } }, t("reset")), el("button", { class: "btn main", type: "submit" }, t("apply"))));
    const opener = document.activeElement;
    openPanel(t("filterItems"), form);
    state.dialog = { mode: "filter", opener, itemId: null, menu: state.dialog.menu };
  }

  /* ================= 临时调查（真实调用 /runs investigate；不修改画像） ================= */
  function openInvestigate() {
    const feed = state.feeds.get("today") || { items: [] };
    const platforms = Core.sourcePlatforms(feed.items);
    const toIso = new Date().toISOString().slice(0, 10);
    const fromIso = new Date(Date.now() - 29 * 86400000).toISOString().slice(0, 10);
    const form = el("form", { id: "invest-form", class: "stack" },
      el("p", { class: "desc", text: t("invIntro") }),
      el("label", { class: "field" }, t("invTopic"), el("input", { class: "box", name: "topic", required: true, maxlength: "60", placeholder: t("invPlaceholder"), "aria-label": t("invTopic") })),
      div("flex wrap", el("label", { class: "field" }, t("invFrom"), el("input", { class: "box", name: "date_from", type: "date", value: fromIso })),
        el("label", { class: "field" }, t("invTo"), el("input", { class: "box", name: "date_to", type: "date", value: toIso })), el("span", { class: "mini", text: t("invDefault") })),
      el("fieldset", { class: "field" }, el("legend", { class: "mini" }, t("invSources")), div("group", ...platforms.map((group) => el("label", { class: "pill" }, el("input", { type: "checkbox", name: "source", value: group.platform, checked: true }), group.name + "（" + group.platform + "）")))),
      div("flex between", el("button", { class: "btn main", type: "submit" }, t("invStart")), el("span", { class: "tiny", text: t("invNote") })));
    const opener = document.activeElement;
    openPanel(t("invTitle"), form);
    state.dialog = { mode: "invest", opener, itemId: null, menu: state.dialog.menu };
    const input = form.querySelector('input[name="topic"]');
    if (input) input.focus();
  }

  async function submitInvestigate(form) {
    const data = new FormData(form);
    const topic = String(data.get("topic") || "").trim();
    if (!topic || state.investigating) return;
    const request = {
      topic,
      date_from: data.get("date_from") || undefined,
      date_to: data.get("date_to") || undefined,
      sources: Array.from(form.querySelectorAll('input[name="source"]:checked')).map((input) => input.value),
    };
    closeDialog();
    state.investigating = true;
    state.investigate = { request, status: "running", items: [], feed: { run_id: "investigation", folded: [] }, merged: false };
    await A.render();
    try {
      const created = await A.request("/runs", { method: "POST", body: JSON.stringify(Object.assign({ mode: "investigate" }, request)) });
      state.api.runs = true;
      const run = await A.pollRun(created.run_id);
      state.investigate = { request, status: "done", items: run.items || [], feed: { run_id: run.run_id, folded: [] }, merged: Boolean(created.deduplicated), summary: run.summary || "" };
    } catch (error) {
      if (error.status === 404) state.api.runs = false;
      state.investigate = { request, status: "done", items: [], feed: { run_id: "investigation", folded: [] }, error: A.errorText(error) };
      toastError(error, "runs");
    } finally {
      state.investigating = false;
      await A.render();
    }
  }

  function toastError(error, name) {
    A.toast((error && error.status === 404 ? t("notConnected", { name }) : t("requestFailed")) + "：" + A.errorText(error), true);
  }

  /* ================= 刷新：读取当前偏好并触发一次 refresh；运行中保留内容、合并重复触发 ================= */
  async function refresh() {
    if (state.refreshing) return;
    if (state.api.runs === false) { A.toast(t("notConnected", { name: "runs" }), true); return; }
    state.refreshing = true;
    state.refreshMerged = false;
    const snapshot = () => ["today", "classic"].map((view) => (state.feeds.get(view) || { items: [] }).items.map((item) => item.item.item_id).join(",")).join("|");
    const before = snapshot();
    const renderPromise = A.render();
    try {
      const created = await A.request("/runs", { method: "POST", body: JSON.stringify({ mode: "refresh" }) });
      state.api.runs = true;
      state.refreshMerged = Boolean(created.deduplicated);
      if (created.status === "running") await A.pollRun(created.run_id);
      await renderPromise;
      await A.loadFeed("today", true);
      await A.loadFeed("classic", true);
      const meta = state.feedMeta.get("today");
      if (meta && meta.error) {
        A.toast(t("toastRefreshFailed", { message: A.errorText(meta.error) }), true);
      } else {
        A.toast(before === snapshot() ? t("toastRefreshNoChange") : t("toastRefreshed", { count: state.feeds.get("today").items.length }));
      }
    } catch (error) {
      if (error.status === 404) state.api.runs = false;
      A.toast(t("toastRefreshFailed", { message: A.errorText(error) }), true);
    } finally {
      state.refreshing = false;
      await A.render();
    }
  }

  /* ================= 设置：阅读与偏好 / 信源管理 / 模型与接口 ================= */
  function statusPill(name, value) {
    const pill = el("span", { class: "status-pill " + (value === true ? "ok" : value === false ? "off" : "err"), text: value === true ? t("connected") : value === false ? t("notConnectedStatus") : t("requestFailed") });
    return el("tr", {}, el("td", {}, el("code", { text: name })), el("td", {}, pill));
  }

  function modelsPanel() {
    const rows = [["feed", state.api.feed], ["impressions", state.api.impressions], ["feedback", state.api.feedback], ["sources", state.api.sources], ["runs", state.api.runs], ["preferences", state.api.preferences]];
    const table = el("table", { class: "gap-table" }, el("thead", {}, el("tr", {}, el("th", { text: t("apiStatus") }), el("th", {}))),
      el("tbody", {}, rows.map(([name, value]) => statusPill(name, value))));
    const gaps = ["gapPrefs", "gapLastSuccess", "gapGeneratedAt", "gapChannels", "gapModel"].map((key) => el("li", { text: t(key) }));
    return div("stack",
      el("h3", { text: t("apiStatus") }), table,
      el("h3", { text: t("gaps") }), el("ul", { class: "tiny" }, ...gaps),
      div("evidence", el("h3", { class: "green", text: t("modelService") }),
        el("p", { class: "desc", text: t("modelBackend") + " · " + t("dataLayer") + "：" + (state.simulated ? t("sampleSource") : t("connected")) }),
        el("p", { class: "desc", text: t("noSecrets") }), el("p", { class: "desc", text: t("noModelOk") }),
        link({ class: "link", href: "/preview" }, t("openPreviewModel"), icon("external", 15))),
      el("h3", { text: t("about") }), link({ class: "link", href: PROJECT_URL }, t("project"), icon("external", 15)));
  }

  function prefsForm() {
    const form = el("form", { id: "prefs-form", class: "stack" },
      el("label", { class: "field" }, t("interests"), el("textarea", { class: "box", name: "interests", rows: "3" }, state.preferences.interests.join("、"))),
      el("label", { class: "field" }, t("exclusions"), el("textarea", { class: "box", name: "exclusions", rows: "2" }, state.preferences.exclusions.join("、"))),
      el("label", { class: "flex" }, el("input", { type: "checkbox", name: "compact", checked: Boolean(state.preferences.compact) }), " " + t("compact")),
      el("label", { class: "field" }, t("language"), el("select", { class: "box", name: "lang" },
        el("option", { value: "zh", selected: state.lang === "zh" }, "中文"), el("option", { value: "en", selected: state.lang === "en" }, "English"))),
      state.api.preferences === false ? el("p", { class: "mini", text: t("prefsDisconnected") }) : "",
      div("evidence", el("h3", { text: t("quickRate") }), el("p", { class: "legend", text: t("legend") }), el("p", { class: "tiny", text: t("shortcutHint") })),
      el("button", { class: "btn main", type: "submit" }, t("saveSettings")));
    return form;
  }

  function sourcesManager() {
    const holder = div("stack",
      el("p", { class: "desc", text: t("srcIntro") }),
      btn({ class: "btn", dataset: { page: "sources" } }, icon("layers", 16), t("navSources")),
      div("placeholder"));
    A.loadSources().then((sources) => {
      const list = holder.querySelector(".placeholder");
      if (!list || !holder.isConnected) return;
      list.replaceChildren(...(sources.length ? sources.map(A.fragments.sourceDetailRow) : [el("p", { class: "tiny", text: t("emptySources") })]));
    }).catch((error) => { if (error.status === 404) state.api.sources = false; });
    return holder;
  }

  function metricsPanel() {
    const holder = div("stack", el("p", { class: "tiny", text: "正在加载运行与反馈统计..." }));
    const pct = (v) => (typeof v === "number" ? (v * 100).toFixed(1) + "%" : "—");
    const row = (label, value) => el("tr", {}, el("td", { text: label }), el("td", {}, el("strong", { text: String(value) })));
    A.request("/metrics").then((data) => {
      if (!holder.isConnected) return;
      const latest = data.latest;
      const fb = data.feedback || {};
      const runRows = latest ? [
        ["实际采集数", latest.collected_count ?? 0],
        ["去重率", pct(latest.dedup_rate)],
        ["推荐数量（今日+经典）", `${latest.recommended_count ?? 0}（今日 ${latest.today_count ?? 0} / 经典 ${latest.classic_count ?? 0}）`],
        ["模型 Token / 调用", `${(latest.model_tokens && latest.model_tokens.total_tokens) || 0} tokens（${(latest.model_tokens && latest.model_tokens.model_calls) || 0} 次）`],
        ["缓存命中率", pct(latest.cache_hit_rate)],
        ["本轮总耗时", `${latest.duration_seconds ?? 0}s`],
        ["信源有效产出率", pct(latest.source_effective_yield_rate)],
        ["无增量重复推荐率", pct(latest.zero_delta_repeat_rate)],
      ] : [];
      const fbRows = [
        ["有效反馈数", fb.effective_feedback_count ?? 0],
        ["用户正向反馈率（A/B）", pct(fb.positive_feedback_rate)],
        ["评价覆盖率", `${pct(fb.rating_coverage_rate)}（${fb.rated_item_count ?? 0}/${fb.shown_item_count ?? 0}）`],
      ];
      const nodes = [];
      if (latest) {
        nodes.push(
          el("h3", { text: `最近一次运行（共记录 ${data.run_count || 0} 次）` }),
          el("table", { class: "gap-table" }, el("tbody", {}, runRows.map(([k, v]) => row(k, v))))
        );
      } else {
        nodes.push(el("p", { class: "desc", text: "还没有新版运行统计记录，双击「启动雷达（抓取并打开）.bat」跑完一轮后这里会自动显示。" }));
      }
      nodes.push(
        el("h3", { text: "实时反馈指标" }),
        el("table", { class: "gap-table" }, el("tbody", {}, fbRows.map(([k, v]) => row(k, v))))
      );
      holder.replaceChildren(...nodes);
    }).catch((error) => {
      if (!holder.isConnected) return;
      holder.replaceChildren(el("p", { class: "mini", text: "统计数据加载失败：" + A.errorText(error) }));
    });
    return holder;
  }

  function openSettings(menu, skipProbe = false) {
    state.dialog.menu = menu || state.dialog.menu || "prefs";
    const tabDefs = [["prefs", t("setReading")], ["sources", t("setSources")], ["metrics", "运行统计"], ["models", t("setModels")]];
    const tabs = div("flex tabs settings-tabs", tabDefs
      .map(([id, label]) => btn({ class: state.dialog.menu === id ? "on" : "", dataset: { menu: id }, "aria-pressed": String(state.dialog.menu === id) }, label)));
    const body = state.dialog.menu === "prefs"
      ? prefsForm()
      : state.dialog.menu === "sources"
        ? sourcesManager()
        : state.dialog.menu === "metrics"
          ? metricsPanel()
          : modelsPanel();
    const opener = state.dialog.opener || document.activeElement;
    openPanel(t("settings"), div("stack", tabs, body));
    state.dialog = { mode: "settings", opener, itemId: null, menu: state.dialog.menu };
    if (state.dialog.menu === "models" && !skipProbe) {
      A.probeApi().then(() => {
        if (state.dialog.mode === "settings" && state.dialog.menu === "models") openSettings("models", true);
      });
    }
  }

  async function submitPrefs(form) {
    const data = new FormData(form);
    const split = (value) => String(value || "").split(/[、，,\n]/).map((item) => item.trim()).filter(Boolean).slice(0, 12);
    const next = { interests: split(data.get("interests")), exclusions: split(data.get("exclusions")), compact: Boolean(data.get("compact")) };
    const lang = data.get("lang") === "en" ? "en" : "zh";
    if (lang !== state.lang) {
      state.lang = lang;
      try { localStorage.setItem(LANG_KEY, lang); } catch (error) { /* 忽略 */ }
    }
    state.preferences = next;
    document.body.classList.toggle("compact", next.compact);
    if (state.api.preferences === false) {
      A.toast(t("prefsDisconnected"), true);
    } else {
      try {
        const saved = await A.request("/preferences", { method: "PUT", body: JSON.stringify(next) });
        state.api.preferences = true;
        state.preferences = { interests: saved.interests || [], exclusions: saved.exclusions || [], compact: Boolean(saved.compact) };
        if (saved.reranked_run_id) state.feeds.clear();
        A.toast(t("prefsSaved"));
      } catch (error) {
        if (error.status === 404) state.api.preferences = false;
        A.toast(error.status === 404 ? t("prefsDisconnected") : t("prefsFailed", { message: A.errorText(error) }), true);
      }
    }
    const keepOpen = state.dialog.mode === "settings";
    await A.render();
    if (keepOpen) openSettings("prefs");
  }

  /* ================= 信源状态：只更新雷达本地状态 ================= */
  async function patchSource(sourceId, next) {
    const source = (state.sources || []).find((item) => item.source_id === sourceId);
    if (!source) return;
    const previous = source.state || "observing";
    if (previous === next) return;
    source.state = next;
    await A.render();
    if (state.dialog.mode === "settings") openSettings("sources");
    if (state.api.sources === false) { A.toast(t("notConnected", { name: "sources" }), true); source.state = previous; await A.render(); return; }
    try {
      const updated = await A.request("/sources/" + encodeURIComponent(sourceId), { method: "PATCH", body: JSON.stringify({ state: next }) });
      Object.assign(source, updated);
      A.toast(t("toastSource", { name: source.name || sourceId, state: sourcesStateLabel(next) }));
    } catch (error) {
      if (error.status === 404) state.api.sources = false;
      source.state = previous;
      A.toast(t("toastSourceFailed", { message: A.errorText(error) }), true);
    }
    await A.render();
    if (state.dialog.mode === "settings") openSettings("sources");
  }
  function sourcesStateLabel(value) { return value === "core" ? t("core") : value === "removed" ? t("removed") : t("observing"); }

  /* ================= 导航 ================= */
  function navigate(patch) {
    const route = Object.assign({ page: "today", tab: "all", topic: "", source: "", evidence: false, byEvent: false }, state.route, patch);
    state.route = route;
    state.q = "";
    query.value = "";
    if (patch.investigate === null || patch.page) state.investigate = null;
    history.replaceState(null, "", Core.toHash(route));
    return A.render({ scrollTop: true });
  }

  function openNamed(name, menu) {
    if (name === "settings") { state.dialog.opener = document.activeElement; openSettings(menu || state.dialog.menu || "prefs"); }
    else if (name === "filter") openFilter();
    else if (name === "invest") openInvestigate();
  }

  /* ================= 事件委托 ================= */
  function onClick(event) {
    const target = event.target.closest("button, a[data-page], [data-topic]");
    if (!target) { if (event.target === dlg) closeDialog(); return; }
    const d = target.dataset;
    if ("close" in d) return closeDialog();
    if ("dismiss" in d) { state.failuresDismissed = true; return A.render(); }
    if (d.page) return navigate({ page: d.page, tab: "all", topic: "", source: "", evidence: false, byEvent: false, investigate: null });
    if ("back" in d) return navigate({ page: "today", investigate: null });
    if (d.tab) { state.route.tab = d.tab; history.replaceState(null, "", Core.toHash(state.route)); return A.render(); }
    if ("event" in d) { state.route.byEvent = !state.route.byEvent; history.replaceState(null, "", Core.toHash(state.route)); return A.render(); }
    if (d.topic) return navigate({ page: "today", topic: state.route.topic === d.topic ? "" : d.topic });
    if (d.read) return openDetails(d.read, target);
    if (d.show) return openNamed(d.show, d.menu);
    if (d.menu) return openSettings(d.menu);
    if (d.rate) { const found = A.findEntry(d.rate); if (found) return A.rate(found.feed, found.entry, d.grade); return; }
    if (d.save) { const found = A.findEntry(d.save); if (found) return A.toggleSaved(found.feed, found.entry); return; }
    if ("refresh" in d) return refresh();
    if ("resetFilter" in d) { closeDialog(); return navigate({ page: "today", source: "", topic: "", evidence: false }); }
    if (d.follow) {
      const source = (state.sources || []).find((item) => item.source_id === d.follow);
      return patchSource(d.follow, (source && source.state) === "observing" ? "removed" : "observing");
    }
    if (d.state && d.sourceId) return patchSource(d.sourceId, d.state);
  }

  function onSubmit(event) {
    const form = event.target;
    if (!form || !form.id) return;
    event.preventDefault();
    if (form.id === "filter-form") {
      const data = new FormData(form);
      closeDialog();
      return navigate({ page: "today", source: data.get("source") || "", topic: data.get("topic") || "", evidence: Boolean(data.get("evidence")) });
    }
    if (form.id === "invest-form") return submitInvestigate(form);
    if (form.id === "prefs-form") return submitPrefs(form);
  }

  /* ================= 键盘：A–E / S / Z 作用于焦点或指针所在条目；输入框内禁用；/ 搜索；Esc 关闭 ================= */
  function onKeydown(event) {
    if (event.ctrlKey || event.altKey || event.metaKey || event.isComposing) return;
    const target = event.target instanceof Element ? event.target : document.body;
    if (target.matches("input, textarea, select")) {
      if (event.key === "Escape" && target === query && query.value) { query.value = ""; state.q = ""; A.render(); }
      return;
    }
    const action = Core.shortcutAction(event.key, target);
    if (!action) return;
    if (action.action === "search") { if (!dlg.open) { event.preventDefault(); query.focus(); query.select(); } return; }
    if (action.action === "escape") { if (dlg.open) { event.preventDefault(); closeDialog(); } return; }
    if (event.repeat) return;
    const found = dlg.open && state.dialog.mode === "read" && state.dialog.itemId ? A.findEntry(state.dialog.itemId) : (state.activeItem ? A.findEntry(state.activeItem) : null);
    if (!found) return;
    event.preventDefault();
    if (action.action === "grade") A.rate(found.feed, found.entry, action.grade);
    else if (action.action === "save") A.toggleSaved(found.feed, found.entry);
    else A.undo(found.feed, found.entry);
  }

  let searchTimer = 0;
  function onSearchInput() {
    clearTimeout(searchTimer);
    const value = query.value;
    searchTimer = setTimeout(() => { state.q = value; A.render(); }, 120);
  }

  function trackActive(event) {
    const host = event.target.closest && event.target.closest(".entry, .hero");
    if (!host || !host.dataset.item) return;
    if (state.activeItem === host.dataset.item) return;
    state.activeItem = host.dataset.item;
    A.highlightActive();
  }

  /* ================= 启动 ================= */
  function init() {
    A.loadCache();
    document.getElementById("brand-mark").innerHTML = root.RadarArt.brand;
    document.querySelectorAll("[data-icon]").forEach((node) => { node.innerHTML = root.RadarArt.icon(node.dataset.icon, node.tagName === "I" ? 16 : 21); });
    document.addEventListener("click", onClick);
    document.addEventListener("submit", onSubmit);
    document.addEventListener("keydown", onKeydown);
    document.addEventListener("pointerover", trackActive);
    document.addEventListener("focusin", trackActive);
    query.addEventListener("input", onSearchInput);
    dlg.addEventListener("cancel", (event) => { event.preventDefault(); closeDialog(); });
    window.addEventListener("hashchange", () => { state.route = Core.parseHash(location.hash); state.q = ""; query.value = ""; state.investigate = null; A.render({ scrollTop: true }); });
    window.addEventListener("error", (event) => A.toast("JavaScript：" + (event.message || ""), true));
    window.addEventListener("unhandledrejection", (event) => A.toast(A.errorText(event.reason), true));
    A.render();
    A.loadPreferences().then(() => { if (state.dialog.mode === "settings") openSettings(state.dialog.menu); });
  }

  init();
})(typeof window !== "undefined" ? window : globalThis);
