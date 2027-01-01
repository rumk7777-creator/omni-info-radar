// 前端纯逻辑测试：node --test tests/web/radar-core.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const require = createRequire(import.meta.url);
const Core = require("../../src/repo_courier/web_assets/radar-core.js");
const here = path.dirname(fileURLToPath(import.meta.url));
const assets = path.join(here, "..", "..", "src", "repo_courier", "web_assets");
const mockFeedPath = path.join(assets, "mock", "feed-today.json");
const rawToday = JSON.parse(readFileSync(mockFeedPath, "utf8"));
const feedToday = Core.normalizeFeed(rawToday, "today");
const byId = Object.fromEntries(feedToday.items.map((entry) => [entry.item.item_id, entry]));
const ids = (list) => list.map((entry) => entry.item.item_id).sort();

test("normalizeFeed：编号、拆出折叠/丢弃、只在服务端明确标注时才算样本", () => {
  const feed = Core.normalizeFeed({
    run_id: "r",
    simulated: true,
    items: [
      null,
      { item: {}, candidate: {} },
      { item: { item_id: "a" }, candidate: { stage: "main" } },
      { item: { item_id: "b" }, candidate: { stage: "folded" }, analysis: { evidence: [] } },
      { item: { item_id: "c" }, candidate: { stage: "rejected" } },
      { item: { item_id: "d", published_at: "2026-12-30T00:00:00+08:00" } },
    ],
    failures: [null, { source_id: "s" }],
  }, "today");
  assert.deepEqual(ids(feed.items), ["a", "d"]);
  assert.equal(feed.items.find((e) => e.item.item_id === "d").position, 6);
  assert.deepEqual(ids(feed.folded), ["b"]);
  assert.deepEqual(ids(feed.dropped), ["c"]);
  assert.equal(feed.failures.length, 1);
  assert.equal(feed.simulated, true);
  assert.equal(feed.lastUpdated, "2026-12-30T00:00:00+08:00");
  assert.equal(Core.normalizeFeed({ items: [] }, "today").simulated, false);
  assert.equal(Core.normalizeFeed({ items: [], simulated: false }, "today").simulated, false);
  assert.equal(Core.normalizeFeed(null, "today").simulated, false);
  assert.equal(feedToday.items.length, 6);
  assert.equal(feedToday.lastUpdated, "2027-01-01T08:00:00+08:00");
});

test("类别：官方 > 开源工具 > 前沿线索 > 实用玩法，每个条目只落一类", () => {
  assert.equal(Core.categoryOf(byId.official), "official");
  assert.equal(Core.categoryOf(byId.repo11), "tools");
  assert.equal(Core.categoryOf(byId.repo20k), "tools");
  assert.equal(Core.categoryOf(byId.early), "frontier");
  assert.equal(Core.categoryOf(byId.short), "practical");
  assert.equal(Core.categoryOf(byId.counter), "practical");
  const release = { item: { content_type: "post" }, analysis: { evidence: [{ basis: "official" }] }, candidate: {} };
  assert.equal(Core.categoryOf(release), "official");
  const toolFrontier = { item: { content_type: "repo" }, analysis: { evidence: [{ basis: "unverified" }] }, candidate: { stage: "explore" } };
  assert.equal(Core.categoryOf(toolFrontier), "tools");
  assert.equal(Core.categoryLabel("official", "en"), "Official");
  assert.equal(Core.categoryLabel("practical", "zh"), "实用玩法");
  assert.deepEqual(ids(feedToday.items.filter((e) => Core.matchesTab(e, "tools"))), ["repo11", "repo20k"]);
  assert.deepEqual(ids(feedToday.items.filter((e) => Core.matchesTab(e, "all"))), ids(feedToday.items));
  assert.deepEqual(ids(feedToday.items.filter((e) => Core.matchesTab(e, "official"))), ["official"]);
});

test("可靠出处与最重要的发现：仅标题/分析未完成不编造摘要", () => {
  assert.equal(Core.reliabilityOf(byId.official), "high");
  assert.equal(Core.reliabilityOf(byId.counter), "high");
  assert.equal(Core.reliabilityOf(byId.early), "low");
  const relay = { item: byId.official.item, analysis: { evidence: [{ basis: "secondary" }], claim: "x" }, candidate: {} };
  assert.equal(Core.reliabilityOf(relay), "low");
  assert.equal(Core.reliabilityOf({ item: { ...byId.official.item, content_status: "title_only" }, analysis: byId.official.analysis, candidate: {} }), "low");
  assert.deepEqual(Core.findingOf(byId.official), { pending: false, text: "官方宣布上线批量对照模式" });
  assert.equal(Core.findingOf({ item: { content_status: "title_only" }, analysis: byId.official.analysis, candidate: {} }).pending, true);
  assert.equal(Core.findingOf({ item: byId.official.item, analysis: { analysis_status: "pending", claim: "猜的" }, candidate: {} }).pending, true);
  assert.equal(Core.basisLabel("unverified", "zh"), "未核实");
  assert.equal(Core.basisLabel("official", "en"), "Vendor claim");
  assert.equal(Core.gradeLabel("A", "zh"), "非常有价值");
  assert.equal(Core.gradeLabel("E", "en"), "Worthless");
});

test("头条：无筛选且多于一条时取排序最前的可靠条目；材料不足或筛选时不显示", () => {
  const list = feedToday.items;
  assert.equal(Core.selectHeadline(list, false).item.item_id, "repo11");
  assert.equal(Core.selectHeadline([byId.early, byId.early], false), null);
  assert.equal(Core.selectHeadline([byId.official], false), null);
  assert.equal(Core.selectHeadline(list, true), null);
  assert.equal(Core.selectHeadline([], false), null);
  const lowOnly = [byId.early, byId.repo11];
  assert.equal(Core.selectHeadline(lowOnly, false).item.item_id, "repo11");
});

test("按事件聚合与折叠转述", () => {
  const groups = Core.groupByEvent(feedToday.items);
  const launch = groups.find((group) => group.event_id === "launch");
  assert.deepEqual(launch.entries.map((entry) => entry.item.item_id), ["official", "counter"]);
  assert.equal(groups.length, 5);
  const feed = Core.normalizeFeed(rawToday, "today");
  const foldedEntry = { item: { item_id: "copy" }, candidate: { event_id: "launch", stage: "folded", reason: "无新增事实" }, analysis: {} };
  assert.deepEqual(Core.foldedUnder(byId.official, [foldedEntry]), [foldedEntry]);
  assert.deepEqual(Core.foldedUnder(byId.short, [foldedEntry]), []);
  assert.equal(Core.eventIdOf({ item: { item_id: "x" } }), "x");
  void feed;
});

test("筛选与搜索（只查已加载记录）", () => {
  assert.equal(Core.evidenceCount(byId.official), 1);
  const twoSources = { item: { ...byId.official.item }, analysis: { ...byId.official.analysis, evidence: [{ url: "https://a.invalid/1" }, { url: "https://b.invalid/2" }] }, candidate: {} };
  // 出处数 = 去重后的链接数（条目自身链接 + 证据链接）
  assert.equal(Core.evidenceCount(twoSources), 3);
  assert.equal(Core.matchesFilters(byId.official, { source: "example" }), true);
  assert.equal(Core.matchesFilters(byId.official, { source: "mock-official" }), true);
  assert.equal(Core.matchesFilters(byId.official, { source: "github" }), false);
  assert.equal(Core.matchesFilters(byId.official, { topic: "AI 协作" }), true);
  assert.equal(Core.matchesFilters(byId.official, { evidenceOnly: true }), false);
  assert.equal(Core.matchesFilters(twoSources, { evidenceOnly: true }), true);
  assert.equal(Core.searchMatches(byId.official, "批量 对照"), true);
  assert.equal(Core.searchMatches(byId.official, "官方动态"), true);
  assert.equal(Core.searchMatches(byId.official, "厂商说法"), true);
  assert.equal(Core.searchMatches(byId.official, "zzz"), false);
  assert.equal(Core.searchMatches(byId.official, "   "), true);
  assert.deepEqual(Core.topics(feedToday.items), ["AI 协作"]);
  assert.deepEqual(Core.sourcePlatforms(feedToday.items).map((g) => [g.platform, g.count]), [["example", 4], ["github", 2]]);
  assert.equal(Core.matchesSources(byId.official, ["example"]), true);
  assert.equal(Core.matchesSources(byId.repo11, ["github", "mock-counter"]), true);
  assert.equal(Core.matchesSources(byId.official, ["github"]), false);
});

test("反馈序列对齐 fixtures.feedback_sequence：评分与收藏独立；再次选择同一项撤销", () => {
  let state = Core.createState();
  let result = Core.applyFeedback(state, { grade: "A" });
  assert.deepEqual(Core.snapshotOf(result.state), { grade: "A", saved: false, reason: null });
  state = result.state;
  state = Core.applyFeedback(state, { saved: true }).state;
  state = Core.applyFeedback(state, { grade: null }).state;
  assert.deepEqual(Core.snapshotOf(state), { grade: null, saved: true, reason: null });
  assert.equal(state.history.length, 3);
  const toggle = Core.applyFeedback(Core.applyFeedback(Core.createState(), { grade: "B" }).state, { grade: "B" });
  assert.equal(toggle.changed, false);
  assert.equal(Core.applyFeedback(Core.createState(), { grade: "F" }).changed, false);
  assert.equal(Core.applyFeedback(Core.createState(), { reason: "  有步骤 " }).state.reason, "有步骤");
  assert.equal(Core.applyFeedback(Core.createState(), { saved: true }).state.grade, null);
});

test("撤销恢复前值，可连续回退；无历史时不变", () => {
  let state = Core.createState();
  state = Core.applyFeedback(state, { grade: "A" }).state;
  state = Core.applyFeedback(state, { saved: true }).state;
  state = Core.applyFeedback(state, { grade: "E", reason: "重复" }).state;
  const undoOnce = Core.undo(state);
  assert.deepEqual(Core.snapshotOf(undoOnce.state), { grade: "A", saved: true, reason: null });
  const undoTwice = Core.undo(undoOnce.state);
  assert.deepEqual(Core.snapshotOf(undoTwice.state), { grade: "A", saved: false, reason: null });
  assert.equal(Core.undo(Core.undo(undoTwice.state).state).changed, false);
  assert.equal(Core.undoPatch(Core.createState()), null);
  const tolerant = Core.createState({ grade: "Q", saved: 1, reason: 5, history: [{ grade: "B" }, null, "x"] });
  assert.deepEqual(Core.snapshotOf(tolerant), { grade: null, saved: true, reason: null });
  assert.equal(tolerant.history.length, 1);
});

test("快捷键：A–E / S / Z / / / Esc；输入框内禁用", () => {
  assert.deepEqual(Core.shortcutAction("a", { tagName: "DIV" }), { action: "grade", grade: "A" });
  assert.deepEqual(Core.shortcutAction("E", { tagName: "BODY" }), { action: "grade", grade: "E" });
  assert.deepEqual(Core.shortcutAction("s", null), { action: "save" });
  assert.deepEqual(Core.shortcutAction("Z", { tagName: "ARTICLE" }), { action: "undo" });
  assert.deepEqual(Core.shortcutAction("/", { tagName: "BODY" }), { action: "search" });
  assert.deepEqual(Core.shortcutAction("Escape", { tagName: "BUTTON" }), { action: "escape" });
  for (const tag of ["INPUT", "TEXTAREA", "SELECT"]) {
    for (const key of ["a", "s", "/", "Escape"]) assert.equal(Core.shortcutAction(key, { tagName: tag }), null);
  }
  assert.equal(Core.shortcutAction("a", { tagName: "DIV", isContentEditable: true }), null);
  assert.equal(Core.shortcutAction("x", { tagName: "DIV" }), null);
});

test("hash 路由：非法值回落默认，today 之外不保留筛选", () => {
  assert.deepEqual(Core.parseHash(""), { page: "today", tab: "all", topic: "", source: "", evidence: false, byEvent: false });
  assert.deepEqual(Core.parseHash("#page=today&tab=tools&topic=AI&source=github&evidence=1&event=1"), { page: "today", tab: "tools", topic: "AI", source: "github", evidence: true, byEvent: true });
  assert.deepEqual(Core.parseHash("#page=bogus&tab=bogus"), { page: "today", tab: "all", topic: "", source: "", evidence: false, byEvent: false });
  assert.equal(Core.parseHash("#page=sources").page, "sources");
  assert.equal(Core.toHash({ page: "today", tab: "tools", topic: "AI 协作", source: "", evidence: true, byEvent: false }), "#page=today&tab=tools&topic=AI+%E5%8D%8F%E4%BD%9C&evidence=1");
  assert.equal(Core.toHash({ page: "classic", tab: "tools", topic: "", source: "x", evidence: false, byEvent: true }), "#page=classic");
});

test("日期与链接：本地化日期、只放行 http(s)", () => {
  const now = new Date("2027-01-01T12:00:00+08:00");
  assert.equal(Core.formatDate("2026-12-31T10:00:00+08:00", "zh", now), "12 月 31 日");
  assert.equal(Core.formatDate("2023-06-01T10:00:00+08:00", "zh", now), "2023 年");
  assert.equal(Core.formatDate("2026-12-31T10:00:00+08:00", "en", now), "Dec 31");
  assert.equal(Core.formatDate("", "zh", now), "");
  assert.equal(Core.formatDate("garbage", "zh", now), "garbage");
  assert.equal(Core.formatDateTime("2027-01-01T08:00:00+08:00", "zh").includes("2027"), true);
  assert.equal(Core.safeUrl("https://example.invalid/a"), "https://example.invalid/a");
  assert.equal(Core.safeUrl("http://example.invalid/a"), "http://example.invalid/a");
  assert.equal(Core.safeUrl("javascript:alert(1)"), "");
  assert.equal(Core.safeUrl("data:text/html,x"), "");
  assert.equal(Core.safeUrl(""), "");
  assert.equal(Core.safeUrl(null), "");
});

test("文案与失败来源", () => {
  assert.equal(Core.t("zh", "navToday"), "今日精选");
  assert.equal(Core.t("en", "navToday"), "Today");
  assert.equal(Core.t("zh", "failuresTitle", { count: 3 }), "本轮有 3 个来源失败");
  assert.equal(Core.t("en", "showLastAfterError", { date: "D" }), "Could not load this round; showing the last readable result (D).");
  assert.equal(Core.t("en", "missing-key"), "missing-key");
  for (const key of Object.keys(Core.I18N.zh)) assert.equal(key in Core.I18N.en, true, "en missing " + key);
  assert.equal(Core.describeFailure({ source_id: "x-public", capability: "search", reason: "timeout" }), "x-public · search：timeout");
  assert.equal(Core.describeFailure({}, "en"), "unknown source：failed");
  assert.equal(Core.feedbackKey("r", "i"), "r\u0000i");
});
