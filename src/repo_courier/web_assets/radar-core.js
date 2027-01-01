/* Radar V1 前端纯逻辑：不碰 DOM，可在 Node 里用 node --test 直接验证。
 * 挂载方式：浏览器 → window.RadarCore；Node（CommonJS）→ globalThis.RadarCore。 */
(function (root) {
  "use strict";

  const STAGE_LABELS = {
    main: "精选",
    explore: "探索",
    classic: "经典",
    pending: "待补",
    folded: "已折叠",
    rejected: "未入选",
  };
  const BASIS_LABELS = {
    official: "官方发布",
    independent: "独立实测",
    firsthand: "一手信息",
    secondary: "转述",
    unverified: "未核实",
  };
  const CONTENT_TYPE_LABELS = {
    repo: "工具与项目",
    release: "官方发布",
    post: "社区帖子",
    article: "文章",
    video: "视频",
    question: "问答",
    hot_word: "热榜词",
    comment_thread: "评论串",
  };
  const CONTENT_STATUS_LABELS = {
    full: "全文",
    summary: "摘要",
    meta: "仅元数据",
    title_only: "仅标题",
  };
  const GRADES = ["A", "B", "C", "D", "E"];
  const GRADE_HINTS = { A: "很有用", B: "有用", C: "一般", D: "帮助不大", E: "不相关" };
  const REASONS = [
    "与我的方向相关",
    "有可复现的步骤",
    "信息密度低",
    "重复或转述",
    "与方向无关",
    "广告或软文",
  ];
  // 顶部筛选。语义为前端按样本字段推断（stage / content_type / basis），待 INT-02 定版。
  const FILTERS = [
    { id: "all", label: "全部" },
    { id: "fresh", label: "新鲜动态", hint: "官方发布与新功能" },
    { id: "practical", label: "实用发现", hint: "一手经验与独立实测" },
    { id: "tools", label: "工具与项目", hint: "仓库与开源项目" },
    { id: "frontier", label: "前沿线索", hint: "探索阶段或未核实" },
    { id: "classic", label: "经典回顾", hint: "长期有效的方法" },
    { id: "topic", label: "专题追踪", hint: "按主题筛选" },
  ];
  const VIEWS = ["today", "classic", "sources", "investigate"];
  const MODES = ["item", "event"];
  const GRADE_KEYS = new Set(GRADES);

  function normalizeFeed(raw, view) {
    const items = Array.isArray(raw && raw.items) ? raw.items : [];
    return {
      view: view,
      run_id: (raw && raw.run_id) || "unknown-run",
      simulated: !raw || raw.simulated !== false,
      items: items
        .filter((entry) => entry && entry.item && typeof entry.item.item_id === "string")
        .map((entry, index) => ({
          item: entry.item,
          analysis: entry.analysis || {},
          candidate: entry.candidate || {},
          position: index + 1,
        })),
      failures: (Array.isArray(raw && raw.failures) ? raw.failures : []).filter(Boolean),
    };
  }

  function basesOf(entry) {
    const evidence = (entry.analysis && entry.analysis.evidence) || [];
    return new Set(evidence.map((item) => item && item.basis).filter(Boolean));
  }

  function matchesFilter(entry, filterId, topic) {
    const candidate = entry.candidate || {};
    const item = entry.item || {};
    const stage = candidate.stage || "";
    const type = item.content_type || "";
    const bases = basesOf(entry);
    switch (filterId) {
      case "all":
        return true;
      case "fresh":
        return type === "release" || bases.has("official");
      case "practical":
        return (
          type !== "repo" &&
          type !== "release" &&
          stage === "main" &&
          (bases.has("firsthand") || bases.has("independent"))
        );
      case "tools":
        return type === "repo";
      case "frontier":
        return stage === "explore" || bases.has("unverified");
      case "classic":
        return stage === "classic";
      case "topic":
        return topic ? ((entry.analysis && entry.analysis.topics) || []).includes(topic) : true;
      default:
        return true;
    }
  }

  function topics(entries) {
    const seen = new Set();
    entries.forEach((entry) => ((entry.analysis && entry.analysis.topics) || []).forEach((t) => seen.add(t)));
    return Array.from(seen).sort((a, b) => a.localeCompare(b, "zh-Hans-CN"));
  }

  /* 临时调查的来源选项：按条目的来源平台聚合（不是观察名单里的作者信源）。 */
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

  /* 仅当原文支持时才可展开：有正文（content_status=full 且正文不止标题）才给入口。 */
  function canExpandOriginal(entry) {
    const item = entry.item || {};
    const content = typeof item.content === "string" ? item.content.trim() : "";
    return item.content_status === "full" && content.length > 0 && content !== (item.title || "").trim();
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

  /* 撤销：返回上一步的快照作为 patch；没有历史返回 null。 */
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

  /* 键盘：a–e 评分、s 收藏、z 撤销；输入框内不触发。 */
  function shortcutAction(key, target) {
    const tag = target && target.tagName ? target.tagName.toUpperCase() : "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (target && target.isContentEditable)) {
      return null;
    }
    const upper = typeof key === "string" && key.length === 1 ? key.toUpperCase() : key;
    if (GRADE_KEYS.has(upper)) return { action: "grade", grade: upper };
    if (upper === "S") return { action: "save" };
    if (upper === "Z") return { action: "undo" };
    return null;
  }

  function parseHash(hash) {
    const result = { view: "today", mode: "item", filter: "all", topic: "" };
    const params = new URLSearchParams(String(hash || "").replace(/^#/, ""));
    if (VIEWS.includes(params.get("view"))) result.view = params.get("view");
    if (MODES.includes(params.get("mode"))) result.mode = params.get("mode");
    if (FILTERS.some((filter) => filter.id === params.get("filter"))) result.filter = params.get("filter");
    result.topic = (params.get("topic") || "").slice(0, 60);
    return result;
  }

  function toHash(state) {
    const params = new URLSearchParams();
    params.set("view", state.view);
    if (state.view === "today") {
      params.set("mode", state.mode);
      params.set("filter", state.filter);
      if (state.filter === "topic" && state.topic) params.set("topic", state.topic);
    }
    return "#" + params.toString();
  }

  function describeFailure(failure) {
    const source = failure.source_id || "未知来源";
    const capability = failure.capability ? ` · ${failure.capability}` : "";
    const reason = failure.reason || failure.status || "失败";
    return `${source}${capability}：${reason}`;
  }

  const api = {
    BASIS_LABELS,
    CONTENT_STATUS_LABELS,
    CONTENT_TYPE_LABELS,
    FILTERS,
    GRADE_HINTS,
    GRADES,
    REASONS,
    STAGE_LABELS,
    applyFeedback,
    basesOf,
    canExpandOriginal,
    createState,
    describeFailure,
    eventIdOf,
    feedbackKey,
    groupByEvent,
    matchesFilter,
    matchesSources,
    normalizeFeed,
    originalSections,
    parseHash,
    sameSnapshot,
    shortcutAction,
    snapshotOf,
    sourcePlatforms,
    toHash,
    topics,
    undo,
    undoPatch,
  };
  root.RadarCore = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
