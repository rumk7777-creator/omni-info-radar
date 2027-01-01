// 前端纯逻辑测试：node --test tests/web/
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const require = createRequire(import.meta.url);
const Core = require("../../src/repo_courier/web_assets/radar-core.js");
const here = path.dirname(fileURLToPath(import.meta.url));
const mockFeedPath = path.join(here, "..", "..", "src", "repo_courier", "web_assets", "mock", "feed-today.json");

const feedToday = Core.normalizeFeed(JSON.parse(readFileSync(mockFeedPath, "utf8")), "today");
const byId = Object.fromEntries(feedToday.items.map((entry) => [entry.item.item_id, entry]));

test("normalizeFeed 给条目编号并丢弃畸形数据", () => {
  const feed = Core.normalizeFeed({ run_id: "r", items: [null, { item: {} }, { item: { item_id: "a" } }], failures: [null, { source_id: "s" }] }, "today");
  assert.equal(feed.items.length, 1);
  assert.equal(feed.items[0].position, 1);
  assert.equal(feed.failures.length, 1);
  assert.equal(Core.normalizeFeed(null, "today").simulated, true);
  assert.equal(Core.normalizeFeed({ items: [], simulated: false }, "today").simulated, false);
});

test("筛选语义：每条样本落入预期筛选", () => {
  const ids = (filter, topic) => feedToday.items.filter((entry) => Core.matchesFilter(entry, filter, topic)).map((entry) => entry.item.item_id).sort();
  assert.deepEqual(ids("all"), ["counter", "early", "official", "repo11", "repo20k", "short"]);
  assert.deepEqual(ids("fresh"), ["official"]);
  assert.deepEqual(ids("practical"), ["counter", "short"]);
  assert.deepEqual(ids("tools"), ["repo11", "repo20k"]);
  assert.deepEqual(ids("frontier"), ["early"]);
  assert.deepEqual(ids("classic"), []);
  assert.deepEqual(ids("topic", "AI 协作"), ["counter", "early", "official", "repo11", "repo20k", "short"]);
  assert.deepEqual(ids("topic", "不存在的专题"), []);
  assert.deepEqual(ids("topic", ""), ["counter", "early", "official", "repo11", "repo20k", "short"]);
  assert.deepEqual(Core.topics(feedToday.items), ["AI 协作"]);
});

test("按事件聚合：同事件并列官方发布与独立反例，官方在前", () => {
  const groups = Core.groupByEvent(feedToday.items);
  const launch = groups.find((group) => group.event_id === "launch");
  assert.deepEqual(launch.entries.map((entry) => entry.item.item_id), ["official", "counter"]);
  assert.equal(groups.length, 5);
  assert.deepEqual(groups.map((group) => group.event_id), ["repo11", "repo20k", "launch", "short", "early"]);
  assert.equal(Core.eventIdOf({ item: { item_id: "x" } }), "x");
});

test("原文展开规则：仅 content_status=full 且正文不止标题时开放", () => {
  // pack 样本里正文与标题相同，按规则不可展开（没有可展示的原文）。
  assert.equal(Core.canExpandOriginal(byId.official), false);
  assert.equal(Core.canExpandOriginal(byId.repo11), false);
  const longer = { item: { ...byId.official.item, content: "官方宣布上线批量对照模式\n第一步：打开设置…" } };
  assert.equal(Core.canExpandOriginal(longer), true);
  assert.equal(Core.originalSections(longer).excerpt, "官方宣布上线批量对照模式\n第一步：打开设置…");
  const truncated = { item: { ...longer.item, content_status: "title_only" } };
  assert.equal(Core.canExpandOriginal(truncated), false);
  assert.equal(Core.originalSections(truncated).excerpt, "");
  const structured = {
    item: { ...longer.item, metadata: { steps: ["一", "二"], effects: [], limitations: ["仅桌面端"] } },
  };
  assert.deepEqual(Core.originalSections(structured), { steps: ["一", "二"], effects: [], limitations: ["仅桌面端"], excerpt: "官方宣布上线批量对照模式\n第一步：打开设置…" });
});

test("反馈序列对齐 fixtures.feedback_sequence：评分与收藏独立", () => {
  let state = Core.createState();
  let result = Core.applyFeedback(state, { grade: "A" });
  assert.deepEqual(Core.snapshotOf(result.state), { grade: "A", saved: false, reason: null });
  state = result.state;
  result = Core.applyFeedback(state, { saved: true });
  assert.deepEqual(Core.snapshotOf(result.state), { grade: "A", saved: true, reason: null });
  state = result.state;
  result = Core.applyFeedback(state, { grade: null });
  assert.deepEqual(Core.snapshotOf(result.state), { grade: null, saved: true, reason: null });
  assert.equal(result.state.history.length, 3);
});

test("只改显式给出的字段；无效值与重复值不记历史", () => {
  const start = Core.createState();
  const invalid = Core.applyFeedback(start, { grade: "F" });
  assert.equal(invalid.changed, false);
  assert.equal(invalid.state.grade, null);
  const saved = Core.applyFeedback(start, { saved: true });
  assert.equal(saved.state.saved, true);
  assert.equal(saved.state.grade, null);
  const repeated = Core.applyFeedback(saved.state, { saved: true });
  assert.equal(repeated.changed, false);
  assert.equal(repeated.state.history.length, 1);
  const reason = Core.applyFeedback(saved.state, { reason: "  有可复现的步骤 " });
  assert.equal(reason.state.reason, "有可复现的步骤");
});

test("撤销恢复前值，可连续回退；无历史时不变", () => {
  let state = Core.createState();
  state = Core.applyFeedback(state, { grade: "A" }).state;
  state = Core.applyFeedback(state, { saved: true }).state;
  state = Core.applyFeedback(state, { grade: "E", reason: "重复" }).state;
  assert.deepEqual(Core.snapshotOf(state), { grade: "E", saved: true, reason: "重复" });

  const undoOnce = Core.undo(state);
  assert.deepEqual(Core.snapshotOf(undoOnce.state), { grade: "A", saved: true, reason: null });
  assert.deepEqual(undoOnce.undone, { grade: "E", saved: true, reason: "重复" });
  const undoTwice = Core.undo(undoOnce.state);
  assert.deepEqual(Core.snapshotOf(undoTwice.state), { grade: "A", saved: false, reason: null });
  const undoThrice = Core.undo(undoTwice.state);
  assert.deepEqual(Core.snapshotOf(undoThrice.state), { grade: null, saved: false, reason: null });
  const exhausted = Core.undo(undoThrice.state);
  assert.equal(exhausted.changed, false);
  assert.equal(Core.undoPatch(Core.createState()), null);
});

test("createState 丢弃非法历史快照", () => {
  const state = Core.createState({ grade: "Q", saved: 1, reason: 5, history: [{ grade: "B" }, null, "x"] });
  assert.deepEqual(Core.snapshotOf(state), { grade: null, saved: true, reason: null });
  assert.equal(state.history.length, 1);
});

test("快捷键：A–E 评分、S 收藏、Z 撤销；输入框内不触发", () => {
  assert.deepEqual(Core.shortcutAction("a", { tagName: "DIV" }), { action: "grade", grade: "A" });
  assert.deepEqual(Core.shortcutAction("E", { tagName: "BODY" }), { action: "grade", grade: "E" });
  assert.deepEqual(Core.shortcutAction("s", null), { action: "save" });
  assert.deepEqual(Core.shortcutAction("Z", { tagName: "ARTICLE" }), { action: "undo" });
  for (const tag of ["INPUT", "TEXTAREA", "SELECT"]) {
    assert.equal(Core.shortcutAction("a", { tagName: tag }), null);
    assert.equal(Core.shortcutAction("s", { tagName: tag }), null);
  }
  assert.equal(Core.shortcutAction("a", { tagName: "DIV", isContentEditable: true }), null);
  assert.equal(Core.shortcutAction("x", { tagName: "DIV" }), null);
  assert.equal(Core.shortcutAction("Enter", { tagName: "DIV" }), null);
});

test("hash 路由：非法值回落默认，today 之外不保留筛选", () => {
  assert.deepEqual(Core.parseHash(""), { view: "today", mode: "item", filter: "all", topic: "" });
  assert.deepEqual(Core.parseHash("#view=classic&mode=event&filter=tools"), { view: "classic", mode: "event", filter: "tools", topic: "" });
  assert.deepEqual(Core.parseHash("#view=bogus&mode=bogus&filter=bogus&topic=AI"), { view: "today", mode: "item", filter: "all", topic: "AI" });
  assert.equal(Core.toHash({ view: "today", mode: "event", filter: "topic", topic: "AI 协作" }), "#view=today&mode=event&filter=topic&topic=AI+%E5%8D%8F%E4%BD%9C");
  assert.equal(Core.toHash({ view: "classic", mode: "event", filter: "tools", topic: "" }), "#view=classic");
});

test("失败来源文案", () => {
  assert.equal(Core.describeFailure({ source_id: "x-public", capability: "search", reason: "timeout" }), "x-public · search：timeout");
  assert.equal(Core.describeFailure({}), "未知来源：失败");
  assert.equal(Core.feedbackKey("r", "i"), "r\u0000i");
});

test("临时调查来源：按平台聚合，平台名或 source_id 任一命中", () => {
  assert.deepEqual(Core.sourcePlatforms(feedToday.items).map((g) => [g.platform, g.count]), [["example", 4], ["github", 2]]);
  assert.equal(Core.matchesSources(byId.official, []), true);
  assert.equal(Core.matchesSources(byId.official, ["example"]), true);
  assert.equal(Core.matchesSources(byId.official, ["mock-official"]), true);
  assert.equal(Core.matchesSources(byId.official, ["github"]), false);
  assert.equal(Core.matchesSources(byId.repo11, ["github", "mock-counter"]), true);
});
