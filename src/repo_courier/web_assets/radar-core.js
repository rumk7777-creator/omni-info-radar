/* Radar 前端纯逻辑：不碰 DOM，可在 Node 里用 node --test 直接验证。
 * 挂载方式：浏览器 → window.RadarCore；Node（CommonJS）→ globalThis.RadarCore。 */
(function (root) {
  "use strict";

  /* 依据类型 → 展示标签（决议第 2 节：厂商说法 / 个人实测 / 独立复现 / 转述 / 未核实）。 */
  const BASIS_LABELS = {
    official: "厂商说法",
    firsthand: "个人实测",
    independent: "独立复现",
    secondary: "转述",
    unverified: "未核实",
  };
  const BASIS_LABELS_EN = {
    official: "Vendor claim",
    firsthand: "Personal test",
    independent: "Independent replication",
    secondary: "Relay",
    unverified: "Unverified",
  };
  const RELIABLE_BASES = ["official", "independent", "firsthand"];
  const STAGE_LABELS = { main: "精选", explore: "探索", classic: "经典", pending: "待补", folded: "已折叠", rejected: "未入选" };
  const CONTENT_STATUS_LABELS = { full: "全文", summary: "摘要", meta: "仅元数据", title_only: "仅标题" };
  const CATEGORY_LABELS = { official: "官方动态", tools: "开源工具", frontier: "前沿线索", practical: "实用玩法" };
  const CATEGORY_LABELS_EN = { official: "Official", tools: "Open source", frontier: "Frontier", practical: "Practical" };
  const GRADES = ["A", "B", "C", "D", "E"];
  const GRADE_LABELS = { A: "非常有价值", B: "比较有用", C: "一般", D: "不感兴趣", E: "完全无价值" };
  const GRADE_LABELS_EN = { A: "Very valuable", B: "Useful", C: "Neutral", D: "Not interested", E: "Worthless" };
  const REASONS = ["与我的方向相关", "有可复现的步骤", "信息密度低", "重复或转述", "与方向无关", "广告或软文"];
  // 主栏类别（单选，每个条目只落一类；顺序即优先级：官方 > 工具 > 前沿 > 实用）。
  const TABS = [
    { id: "all", label: "全部" },
    { id: "practical", label: "实用玩法" },
    { id: "official", label: "官方动态" },
    { id: "tools", label: "开源工具" },
    { id: "frontier", label: "前沿线索" },
  ];
  const PAGES = ["today", "archive", "saved", "classic", "sources"];
  const VISIBLE_STAGES = { main: 1, explore: 1, classic: 1 };
  const GRADE_KEYS = new Set(GRADES);

  function normalizeFeed(raw, view) {
    const all = Array.isArray(raw && raw.items) ? raw.items : [];
    const items = [];
    const folded = [];
    const dropped = [];
    all.forEach((entry, index) => {
      if (!entry || !entry.item || typeof entry.item.item_id !== "string") return;
      const normalized = { item: entry.item, analysis: entry.analysis || {}, candidate: entry.candidate || {}, position: index + 1 };
      const stage = normalized.candidate.stage;
      if (stage === "folded") folded.push(normalized);
      else if (stage && !VISIBLE_STAGES[stage]) dropped.push(normalized);
      else items.push(normalized);
    });
    const stamps = items.map((entry) => entry.item.published_at || entry.item.collected_at).filter(Boolean).sort();
    return {
      view,
      run_id: (raw && raw.run_id) || "unknown-run",
      // 只有服务端明确标注 simulated=true 才算样本；缺省不标。
      simulated: Boolean(raw && raw.simulated),
      items,
      folded,
      dropped,
      failures: (Array.isArray(raw && raw.failures) ? raw.failures : []).filter(Boolean),
      lastUpdated: stamps.length ? stamps[stamps.length - 1] : null,
    };
  }

  function basesOf(entry) {
    const evidence = (entry.analysis && entry.analysis.evidence) || [];
    return new Set(evidence.map((item) => item && item.basis).filter(Boolean));
  }

  function categoryOf(entry) {
    const item = entry.item || {};
    const bases = basesOf(entry);
    if (item.content_type === "release" || bases.has("official")) return "official";
    if (item.content_type === "repo") return "tools";
    if ((entry.candidate && entry.candidate.stage) === "explore" || bases.has("unverified")) return "frontier";
    return "practical";
  }

  /* 可靠出处：有官方 / 独立复现 / 个人实测依据，且分析完成、正文可用。 */
  function reliabilityOf(entry) {
    const bases = basesOf(entry);
    const item = entry.item || {};
    if (item.content_status && item.content_status !== "full") return "low";
    if (RELIABLE_BASES.some((basis) => bases.has(basis))) return "high";
    if (bases.has("unverified") || bases.has("secondary")) return "low";
    return "unknown";
  }

  /* 最重要的发现：只有标题 / 分析未完成时不编造摘要，标记为等待补充。 */
  function findingOf(entry) {
    const analysis = entry.analysis || {};
    const item = entry.item || {};
    const pending = item.content_status === "title_only" || analysis.analysis_status === "pending" || !analysis.claim;
    return pending ? { pending: true, text: "" } : { pending: false, text: String(analysis.claim) };
  }

  function matchesTab(entry, tab) {
    return !tab || tab === "all" || categoryOf(entry) === tab;
  }

  function evidenceCount(entry) {
    const urls = new Set();
    (entry.analysis && entry.analysis.evidence ? entry.analysis.evidence : []).forEach((proof) => proof && proof.url && urls.add(proof.url));
    if (entry.item && entry.item.url) urls.add(entry.item.url);
    return urls.size;
  }

  function matchesFilters(entry, filters) {
    const f = filters || {};
    const item = entry.item || {};
    if (f.source && item.source_id !== f.source && item.source_platform !== f.source) return false;
    if (f.topic && !((entry.analysis && entry.analysis.topics) || []).includes(f.topic)) return false;
    if (f.evidenceOnly && evidenceCount(entry) < 2) return false;
    return true;
  }

  /* 搜索只查已加载记录：空格分词，任一词命中即可；类别/依据同时匹配内部 id 与中英文标签。 */
  function searchMatches(entry, query) {
    const words = String(query || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return true;
    const item = entry.item || {};
    const analysis = entry.analysis || {};
    const category = categoryOf(entry);
    const bases = Array.from(basesOf(entry));
    const haystack = [
      item.title, item.author, item.source_name, item.source_platform, analysis.claim,
      entry.candidate && entry.candidate.why, (analysis.topics || []).join(" "), category,
      categoryLabel(category, "zh"), categoryLabel(category, "en"),
      bases.join(" "), bases.map((basis) => basisLabel(basis, "zh")).join(" "), bases.map((basis) => basisLabel(basis, "en")).join(" "),
    ].join(" ").toLowerCase();
    return words.some((word) => haystack.includes(word));
  }

  /* 头条：无筛选、列表多于一条时，取排序最前且出处可靠的一条。 */
  function selectHeadline(entries, filtersActive) {
    if (filtersActive || !entries || entries.length <= 1) return null;
    return entries.find((entry) => reliabilityOf(entry) === "high"
      && (!entry.candidate.stage || entry.candidate.stage === "main")
      && (!entry.analysis.analysis_status || entry.analysis.analysis_status === "ok")
      && !findingOf(entry).pending) || null;
  }

  function topics(entries) {
    const seen = new Set();
    (entries || []).forEach((entry) => ((entry.analysis && entry.analysis.topics) || []).forEach((t) => seen.add(t)));
    return Array.from(seen).sort((a, b) => a.localeCompare(b, "zh-Hans-CN"));
  }

  function sourcePlatforms(entries) {
    const groups = new Map();
    (entries || []).forEach((entry) => {
      const item = entry.item || {};
      const platform = item.source_platform || item.source_id || "unknown";
      if (!groups.has(platform)) groups.set(platform, { platform, name: item.source_name || platform, count: 0 });
      groups.get(platform).count += 1;
    });
    return Array.from(groups.values()).sort((a, b) => a.platform.localeCompare(b.platform));
  }

  function matchesSources(entry, sources) {
    if (!sources || !sources.length) return true;
    const item = entry.item || {};
    return sources.includes(item.source_id) || sources.includes(item.source_platform);
  }

  function eventIdOf(entry) {
    return (entry.candidate && entry.candidate.event_id) || entry.item.item_id;
  }

  const EVENT_ORDER = { official: 0, independent: 1, firsthand: 2, secondary: 3, unverified: 4 };

  function groupByEvent(entries) {
    const groups = [];
    const index = new Map();
    entries.forEach((entry) => {
      const id = eventIdOf(entry);
      if (!index.has(id)) {
        const group = { event_id: id, entries: [] };
        index.set(id, group);
        groups.push(group);
      }
      index.get(id).entries.push(entry);
    });
    groups.forEach((group) => {
      group.entries.sort((a, b) => {
        const rank = (entry) => {
          const bases = Array.from(basesOf(entry)).map((basis) => (basis in EVENT_ORDER ? EVENT_ORDER[basis] : 9));
          return bases.length ? Math.min.apply(null, bases) : 9;
        };
        return rank(a) - rank(b) || a.position - b.position;
      });
    });
    return groups;
  }

  function foldedUnder(entry, folded) {
    return (folded || []).filter((item) => eventIdOf(item) === eventIdOf(entry));
  }

  /* 仅当原文支持时才可展开：有正文（content_status=full 且正文不止标题）才给入口。 */
  function canExpandOriginal(entry) {
    const item = entry.item || {};
    const content = typeof item.content === "string" ? item.content.trim() : "";
    const okStatus = item.content_status === "full" || item.content_status === "summary";
    return okStatus && content.length > 0 && content !== (item.title || "").trim();
  }

  function originalSections(entry) {
    const metadata = (entry.item && entry.item.metadata) || {};
    const list = (value) => (Array.isArray(value) ? value.filter((line) => typeof line === "string" && line.trim()) : []);
    return {
      steps: list(metadata.steps),
      effects: list(metadata.effects),
      limitations: list(metadata.limitations),
      excerpt: canExpandOriginal(entry) ? (entry.item.content || "").trim() : "",
    };
  }

  function createState(init) {
    const history = (init && Array.isArray(init.history) ? init.history : [])
      .filter((entry) => entry && typeof entry === "object")
      .map(snapshotOf);
    return {
      grade: (init && GRADE_KEYS.has(init.grade) && init.grade) || null,
      saved: Boolean(init && init.saved),
      reason: (init && typeof init.reason === "string" && init.reason) || null,
      history,
    };
  }

  function snapshotOf(state) {
    return { grade: state.grade ?? null, saved: Boolean(state.saved), reason: state.reason ?? null };
  }

  function sameSnapshot(a, b) {
    return a.grade === b.grade && Boolean(a.saved) === Boolean(b.saved) && (a.reason || null) === (b.reason || null);
  }

  /* 只改 patch 里显式给出的键（对齐 fixtures.feedback_sequence：{"grade":"A"} 不动 saved）。 */
  function applyFeedback(state, patch) {
    const next = createState(state);
    let changed = false;
    ["grade", "saved", "reason"].forEach((key) => {
      if (!Object.prototype.hasOwnProperty.call(patch || {}, key)) return;
      let value = patch[key];
      if (key === "grade" && value !== null && !GRADE_KEYS.has(value)) return;
      if (key === "reason" && typeof value === "string") value = value.trim() || null;
      if (key === "saved" ? Boolean(value) !== next.saved : (value || null) !== (next[key] || null)) {
        next[key] = key === "saved" ? Boolean(value) : value || null;
        changed = true;
      }
    });
    if (changed) next.history.push(snapshotOf(state));
    return { state: next, changed, previous: snapshotOf(state) };
  }

  function undoPatch(state) {
    if (!state.history.length) return null;
    return state.history[state.history.length - 1];
  }

  /* 撤销：回到上一步快照并弹出该步历史（不借 applyFeedback，否则会把被撤销的值再压回历史变成"重做"）。 */
  function undo(state) {
    const before = snapshotOf(state);
    const patch = undoPatch(state);
    if (!patch) return { state: createState(state), changed: false, previous: before, undone: null };
    const next = createState({ ...patch, history: state.history.slice(0, -1) });
    return { state: next, changed: !sameSnapshot(patch, before), previous: before, undone: before };
  }

  function feedbackKey(runId, itemId) {
    return runId + "\u0000" + itemId;
  }

  /* 键盘：a–e 评分、s 收藏、z 撤销、/ 搜索、Esc 关闭；输入框内不触发。 */
  function shortcutAction(key, target) {
    const tag = target && target.tagName ? target.tagName.toUpperCase() : "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (target && target.isContentEditable)) return null;
    const upper = typeof key === "string" && key.length === 1 ? key.toUpperCase() : key;
    if (GRADE_KEYS.has(upper)) return { action: "grade", grade: upper };
    if (upper === "S") return { action: "save" };
    if (upper === "Z") return { action: "undo" };
    if (key === "/") return { action: "search" };
    if (key === "Escape") return { action: "escape" };
    return null;
  }

  function parseHash(hash) {
    const result = { page: "today", tab: "all", topic: "", source: "", evidence: false, byEvent: false };
    const params = new URLSearchParams(String(hash || "").replace(/^#/, ""));
    if (PAGES.includes(params.get("page"))) result.page = params.get("page");
    if (TABS.some((tab) => tab.id === params.get("tab"))) result.tab = params.get("tab");
    result.topic = (params.get("topic") || "").slice(0, 60);
    result.source = (params.get("source") || "").slice(0, 80);
    result.evidence = params.get("evidence") === "1";
    result.byEvent = params.get("event") === "1";
    return result;
  }

  function toHash(route) {
    const params = new URLSearchParams();
    params.set("page", route.page);
    if (route.page === "today") {
      if (route.tab && route.tab !== "all") params.set("tab", route.tab);
      if (route.topic) params.set("topic", route.topic);
      if (route.source) params.set("source", route.source);
      if (route.evidence) params.set("evidence", "1");
      if (route.byEvent) params.set("event", "1");
    }
    return "#" + params.toString();
  }

  function parseDate(iso) {
    if (!iso) return null;
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  /* zh：近 60 天或同年显示"12 月 31 日"，更早的跨年显示"2023 年"；en：Dec 31 / 2023。 */
  function formatDate(iso, lang, now) {
    const date = parseDate(iso);
    if (!date) return iso ? String(iso).slice(0, 10) : "";
    const today = now ? new Date(now) : new Date();
    const recent = Math.abs(today.getTime() - date.getTime()) <= 60 * 86400000;
    const sameYear = recent || date.getFullYear() === today.getFullYear();
    if (lang === "en") {
      if (!sameYear) return String(date.getFullYear());
      return date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
    }
    return sameYear ? date.getMonth() + 1 + " 月 " + date.getDate() + " 日" : date.getFullYear() + " 年";
  }

  function formatDateTime(iso, lang) {
    const date = parseDate(iso);
    if (!date) return iso ? String(iso) : "";
    return date.toLocaleString(lang === "en" ? "en-US" : "zh-CN", { hour12: false });
  }

  function todayLabel(lang, now) {
    const date = now ? new Date(now) : new Date();
    return lang === "en"
      ? date.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" })
      : date.toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "long" });
  }

  /* 外部链接只放行 http(s)，其余一律当无链接。 */
  function safeUrl(url) {
    if (typeof url !== "string") return "";
    const trimmed = url.trim();
    return /^https?:\/\//i.test(trimmed) ? trimmed : "";
  }

  function describeFailure(failure, lang) {
    const source = (failure && failure.source_id) || (lang === "en" ? "unknown source" : "未知来源");
    const capability = failure && failure.capability ? " · " + failure.capability : "";
    const reason = (failure && (failure.reason || failure.status)) || (lang === "en" ? "failed" : "失败");
    return source + capability + "：" + reason;
  }

  function gradeLabel(grade, lang) {
    return (lang === "en" ? GRADE_LABELS_EN : GRADE_LABELS)[grade] || "";
  }

  function basisLabel(basis, lang) {
    return (lang === "en" ? BASIS_LABELS_EN : BASIS_LABELS)[basis] || basis || "";
  }

  function categoryLabel(category, lang) {
    return (lang === "en" ? CATEGORY_LABELS_EN : CATEGORY_LABELS)[category] || "";
  }

  const I18N = {
    zh: {
      navToday: "今日精选", navArchive: "历史档案", navSaved: "我的收藏", navClassic: "经典回顾", navSources: "信源库",
      search: "搜索情报", searchAll: "搜索全部情报", settings: "设置",
      searchResults: "搜索结果", investigation: "临时调查", items: "条情报", localOnly: "仅检索已加载记录",
      lastUpdate: "最后成功更新", noUpdate: "尚无成功更新", sample: "模拟数据", sampleNote: "样本模式：当前数据来自内置样本，不代表真实采集结果。",
      refresh: "刷新", refreshing: "刷新中…", refreshHint: "读取当前偏好并触发一次刷新", investigate: "临时调查",
      lastReadable: "上次可读结果", showLast: "本轮所有来源失败，显示上次可读结果（{date}）。", showLastAfterError: "未能获取本轮数据，显示上次可读结果（{date}）。",
      loadFailed: "读取失败：{message}", notConnected: "{name} 接口未连接", noReadable: "暂无可读结果", retry: "重试",
      failuresTitle: "本轮有 {count} 个来源失败", failuresNote: "这些来源本轮无数据，其他结果不受影响；空响应不记为作者低质量。",
      sourcesFailedAll: "本轮所有来源都失败了，没有可展示的新内容。",
      topStory: "今日头条", read: "阅读详情", original: "查看原文", discussion: "查看评论入口",
      save: "收藏", saved: "已收藏", unsave: "取消收藏",
      tabAll: "全部", filter: "筛选", filterItems: "筛选情报", byEvent: "按事件阅读",
      sourceField: "来源", allSources: "所有来源", evidenceOnly: "仅看有多个出处的情报", apply: "应用筛选", reset: "重置",
      filtered: "已筛选：{labels}", backToday: "返回今日精选", browseTopic: "专题内浏览", eventGroup: "事件 {id} · {count} 条",
      rate: "评价", pending: "等待补充", lead: "线索（未核实）", legend: "A 非常有价值　B 比较有用　C 一般　D 不感兴趣　E 完全无价值。再次选择同一等级即可撤销。",
      emptySavedTitle: "还没有收藏", emptySavedBody: "点情报旁的书签，稍后就能在这里找到它。",
      emptyArchiveTitle: "历史档案为空", emptyArchiveBody: "完成抓取后，所有存入本地数据库的情报都会按时间保留在这里。",
      emptySearchTitle: "没有找到匹配的情报", emptySearchBody: "换个关键词，或检查已启用的信源。", backHome: "回到首页",
      firstTitle: "生成第一份情报", firstBody: "还没有任何采集结果。可用内置信源起步，或先调整关注方向。", firstAction: "生成第一份情报", adjust: "调整关注方向",
      emptyTodayTitle: "今天还没有可展示的内容", emptyTodayBody: "首页空位允许留空，不用低分内容填充。可以稍后刷新。",
      collectFailedTitle: "本轮采集失败", collectFailedBody: "所有来源都没有返回结果，稍后重试。",
      details: "情报详情", close: "关闭", why: "为什么值得看", steps: "步骤和结果", limits: "限制", unknowns: "未知项", sources: "出处与证据",
      originalDiscussion: "原文与评论入口", foldedTitle: "同一转述（已折叠，{count} 条）", foldedNote: "与原消息重复，已从列表折叠；不同原因与证据链接分别保留。",
      related: "同一事件", pendingBody: "等待补充：当前只有标题，摘要待原文补抓后更新，不推测原帖内容。", excerptNote: "原文未单列步骤/效果/限制，以上为原文摘录。",
      meta: "类别：{category} · 依据：{basis}", noSteps: "原文未提供可复现的步骤。", noLimits: "未记录限制；以原文为准。",
      invTitle: "临时调查", invIntro: "在已有记录中按主题调查，不改变长期偏好。", invTopic: "调查主题", invPlaceholder: "例如：Codex 授权",
      invFrom: "开始日期", invTo: "结束日期", invRange: "时间范围", invDefault: "默认近 30 天", invSources: "来源（默认全部）", invStart: "开始调查", invRunning: "调查中…",
      invMerged: "已有相同调查在运行，已合并。", invEmpty: "调查范围内没有匹配内容", invEmptyBody: "可以放宽时间范围、更换主题或勾选更多来源后重试。", invNote: "仅调查，不修改长期偏好",
      srcTitle: "信源库", srcIntro: "管理观察名单与核心信源；只在本地更新状态，不在平台执行关注。", weekly: "本周作者建议", core: "核心信源", observing: "观察中", removed: "已移除",
      foundVia: "发现路径", samples: "已抽查 {count} 篇", samplePost: "样本原帖", makeCore: "加入核心", keepObserving: "继续观察", remove: "移除", observe: "观察", viewAll: "查看全部",
      topicTracking: "专题追踪", relatedItems: "{count} 条相关情报", sourceDiscovery: "信源发现", legacyChannels: "原有频道", legacyHint: "在旧预览中配置频道与凭证", legacyNote: "频道启停暂无契约接口，此处只读。",
      openPreview: "打开旧预览", emptySources: "观察名单为空", emptySourcesBody: "反向发现的新作者会先进这里，等待你选择。",
      setReading: "阅读与偏好", setSources: "信源管理", setModels: "模型与接口", interests: "长期关注方向", exclusions: "排除项", compact: "紧凑阅读（收起列表摘要）", language: "界面语言",
      quickRate: "快捷评价", shortcutHint: "在情报详情或聚焦的卡片上按 A–E 评价。按 / 开始搜索，Esc 退出。", saveSettings: "保存设置", prefsSaved: "已保存阅读偏好",
      prefsDisconnected: "偏好接口未连接：本次修改只在本页生效，不会持久化。", prefsFailed: "偏好保存失败：{message}",
      modelService: "模型服务", modelBackend: "由本机后端配置（config.yaml）", noSecrets: "当前页面不读取、不保存任何密钥。", noModelOk: "无模型时仍可浏览已有结果或规则版，不必先填写 Key。",
      openPreviewModel: "打开旧预览使用自定义模型或 Token（仅当次请求，不保存）", apiStatus: "接口状态", connected: "已连接", notConnectedStatus: "未连接", requestFailed: "请求失败",
      gaps: "接口缺口", about: "关于", project: "项目主页", dataLayer: "数据层", sampleSource: "模拟样本（未接真实数据层）",
      toastRated: "已评价 {grade} · {label}，再次选择可撤销", toastCleared: "评价已撤销", toastSaved: "已加入我的收藏", toastUnsaved: "已取消收藏", toastRestored: "保存失败，已恢复：{message}",
      toastRefreshed: "已更新，共 {count} 条", toastRefreshMerged: "已有刷新在运行，已合并", toastRefreshFailed: "刷新失败：{message}", toastRefreshNoChange: "刷新完成，内容无变化",
      toastSource: "已更新：{name} → {state}", toastSourceFailed: "更新失败，已恢复：{message}", toastCopied: "已复制",
      footer: "RepoCourier · 本地单用户，默认仅本机访问", footerSample: "模拟数据",
      gapPrefs: "preferences：契约无此接口，本分支扩展实现", gapLastSuccess: "failures 缺 last_success_at，无法显示来源级最近成功时间", gapGeneratedAt: "feed 缺 generated_at，以条目时间近似", gapChannels: "频道启停无契约接口（旧预览中配置）", gapModel: "radar 无模型/Token 传入接口，沿用旧预览请求级凭证",
      page: "页", name: "名称",
    },
    en: {
      navToday: "Today", navArchive: "Archive", navSaved: "Saved", navClassic: "Classics", navSources: "Sources",
      search: "Search items", searchAll: "Search all loaded items", settings: "Settings",
      searchResults: "Search results", investigation: "Investigation", items: "items", localOnly: "Loaded records only",
      lastUpdate: "Last successful update", noUpdate: "No successful update yet", sample: "Sample data", sampleNote: "Sample mode: built-in samples, not real collection results.",
      refresh: "Refresh", refreshing: "Refreshing…", refreshHint: "Read current preferences and trigger one refresh", investigate: "Investigate",
      lastReadable: "Last readable result", showLast: "All sources failed this round; showing the last readable result ({date}).", showLastAfterError: "Could not load this round; showing the last readable result ({date}).",
      loadFailed: "Failed to load: {message}", notConnected: "{name} API not connected", noReadable: "No readable result yet", retry: "Retry",
      failuresTitle: "{count} source(s) failed this round", failuresNote: "These sources returned nothing; other results are unaffected.",
      sourcesFailedAll: "Every source failed this round; there is nothing new to show.",
      topStory: "Top story", read: "Read", original: "Original", discussion: "Discussion",
      save: "Save", saved: "Saved", unsave: "Unsave",
      tabAll: "All", filter: "Filter", filterItems: "Filter items", byEvent: "By event",
      sourceField: "Source", allSources: "All sources", evidenceOnly: "Only items with multiple sources", apply: "Apply", reset: "Reset",
      filtered: "Filtered: {labels}", backToday: "Back to Today", browseTopic: "Browsing topic", eventGroup: "Event {id} · {count}",
      rate: "Rate", pending: "Pending", lead: "Lead (unverified)", legend: "A Very valuable　B Useful　C Neutral　D Not interested　E Worthless. Select the same grade again to undo.",
      emptySavedTitle: "No saved items yet", emptySavedBody: "Use the bookmark next to an item to find it here later.",
      emptyArchiveTitle: "Archive is empty", emptyArchiveBody: "Items saved in your local SQLite database will appear here after your first run.",
      emptySearchTitle: "No matching items", emptySearchBody: "Try another keyword or check enabled sources.", backHome: "Back to Today",
      firstTitle: "Generate your first briefing", firstBody: "Nothing has been collected yet. Start with the built-in sources or adjust your interests.", firstAction: "Generate first briefing", adjust: "Adjust interests",
      emptyTodayTitle: "Nothing to show today", emptyTodayBody: "Slots may stay empty; low-scoring items are not used as filler. Refresh later.",
      collectFailedTitle: "Collection failed this round", collectFailedBody: "No source returned anything. Try again later.",
      details: "Item details", close: "Close", why: "Why it matters", steps: "Steps and results", limits: "Limits", unknowns: "Unknowns", sources: "Sources and evidence",
      originalDiscussion: "Original and discussion", foldedTitle: "Relays of the same story (folded, {count})", foldedNote: "Duplicates of the original, folded from the list; distinct reasons and evidence links are kept.",
      related: "Same event", pendingBody: "Pending: only the title is available; the summary will update once the full text is fetched.", excerptNote: "The original doesn't list steps/effects/limits; this is an excerpt.",
      meta: "Category: {category} · Basis: {basis}", noSteps: "No reproducible steps in the original.", noLimits: "No limits recorded; see the original.",
      invTitle: "Investigation", invIntro: "Search loaded records by topic without changing long-term preferences.", invTopic: "Topic", invPlaceholder: "e.g. Codex auth",
      invFrom: "Start date", invTo: "End date", invRange: "Time range", invDefault: "Default: last 30 days", invSources: "Sources (all by default)", invStart: "Start", invRunning: "Investigating…",
      invMerged: "The same investigation is already running; merged.", invEmpty: "No matches in this range", invEmptyBody: "Widen the date range, change the topic or select more sources.", invNote: "Investigation only; long-term preferences unchanged",
      srcTitle: "Sources", srcIntro: "Manage your watch list and core sources; state is local only.", weekly: "Weekly suggestions", core: "Core sources", observing: "Observing", removed: "Removed",
      foundVia: "Found via", samples: "{count} samples checked", samplePost: "Sample post", makeCore: "Make core", keepObserving: "Keep observing", remove: "Remove", observe: "Observe", viewAll: "View all",
      topicTracking: "Topic tracking", relatedItems: "{count} related items", sourceDiscovery: "Source discovery", legacyChannels: "Legacy channels", legacyHint: "Configure channels and credentials in the legacy preview", legacyNote: "No API for toggling channels yet; read-only here.",
      openPreview: "Open legacy preview", emptySources: "Watch list is empty", emptySourcesBody: "Newly discovered authors appear here first.",
      setReading: "Reading & preferences", setSources: "Sources", setModels: "Models & APIs", interests: "Long-term interests", exclusions: "Exclusions", compact: "Compact reading (hide summaries)", language: "Language",
      quickRate: "Quick rating", shortcutHint: "Press A–E on the focused card or in details. Press / to search, Esc to close.", saveSettings: "Save", prefsSaved: "Preferences saved",
      prefsDisconnected: "Preferences API not connected: changes apply to this page only and won't persist.", prefsFailed: "Failed to save preferences: {message}",
      modelService: "Model service", modelBackend: "Configured on the local backend (config.yaml)", noSecrets: "This page never reads or stores keys.", noModelOk: "You can browse existing or rule-based results without a model.",
      openPreviewModel: "Open the legacy preview to use a custom model or token (per request, never stored)", apiStatus: "API status", connected: "Connected", notConnectedStatus: "Not connected", requestFailed: "Request failed",
      gaps: "Known gaps", about: "About", project: "Project home", dataLayer: "Data layer", sampleSource: "Mock samples (no real data layer)",
      toastRated: "Rated {grade} · {label}; select again to undo", toastCleared: "Rating cleared", toastSaved: "Saved", toastUnsaved: "Unsaved", toastRestored: "Save failed, restored: {message}",
      toastRefreshed: "Updated, {count} items", toastRefreshMerged: "A refresh is already running; merged", toastRefreshFailed: "Refresh failed: {message}", toastRefreshNoChange: "Refreshed, no change",
      toastSource: "Updated: {name} → {state}", toastSourceFailed: "Update failed, restored: {message}", toastCopied: "Copied",
      footer: "RepoCourier · Local single user, local access only", footerSample: "Sample data",
      gapPrefs: "preferences: not in the contract; extension in this branch", gapLastSuccess: "failures lacks last_success_at", gapGeneratedAt: "feed lacks generated_at; approximated from items", gapChannels: "No API for toggling channels (legacy preview)", gapModel: "No model/token input for radar runs; legacy preview keeps per-request credentials",
      page: "Page", name: "Name",
    },
  };

  function t(lang, key, vars) {
    const table = I18N[lang] || I18N.zh;
    let text = Object.prototype.hasOwnProperty.call(table, key) ? table[key] : (I18N.zh[key] || key);
    Object.entries(vars || {}).forEach(([name, value]) => { text = text.split("{" + name + "}").join(String(value)); });
    return text;
  }

  const api = {
    BASIS_LABELS, CATEGORY_LABELS, CONTENT_STATUS_LABELS, GRADE_LABELS, GRADES, I18N, REASONS, STAGE_LABELS, TABS,
    applyFeedback, basisLabel, basesOf, canExpandOriginal, categoryLabel, categoryOf, createState, describeFailure,
    evidenceCount, eventIdOf, feedbackKey, findingOf, foldedUnder, formatDate, formatDateTime, groupByEvent,
    matchesFilters, matchesSources, matchesTab, normalizeFeed, originalSections, parseHash, reliabilityOf,
    safeUrl, sameSnapshot, searchMatches, selectHeadline, shortcutAction, snapshotOf, sourcePlatforms, t,
    toHash, todayLabel, topics, undo, undoPatch, gradeLabel,
  };
  root.RadarCore = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
