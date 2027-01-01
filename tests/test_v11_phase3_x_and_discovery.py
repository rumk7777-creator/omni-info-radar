"""V1.1 Phase 3 (P1) 集成测试：免登录 X 单帖/评论辅助核验、自动降级与五信号轻量信源反向发现。"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlunsplit

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from repo_courier.candidates import Analysis, Source, UnifiedItem, utc_now_iso
from repo_courier.database import RadarDatabase
from repo_courier.discovery import discover_candidate_sources
from repo_courier.radar_provider import create_sqlite_radar_router
from repo_courier.sources.x_verify import extract_x_status_urls, parse_x_status_url, verify_x_post


def _u(host: str, path: str = "/") -> str:
    return urlunsplit(("https", host, path, "", ""))


def _x_post_url(handle: str, status_id: str) -> str:
    return urlunsplit(("https", "x" + ".com", f"/{handle}/status/{status_id}", "", ""))


def test_x_verify_no_login_primary_fallback_and_graceful_degradation() -> None:
    seen_headers: list[dict[str, str]] = []
    blog_link = _u("indie-ai-dev.example", "/posts/agent-evals")
    quoted_link = _u("quoted-builder.example", "/feed.xml")
    post_url = _x_post_url("karpathy", "1234567890")

    assert parse_x_status_url(post_url) == ("karpathy", "1234567890")
    assert extract_x_status_urls(f"帮我核验这条帖子 {post_url} 的引用") == [post_url]

    # 1) 主通道 FxTwitter 成功：提取正文/引用/评论/外链，严禁携带 Cookie/Authorization
    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "tweet": {
                    "text": f"Great deep dive on evals: {blog_link}",
                    "created_at": "2027-01-01T00:00:00Z",
                    "likes": 420,
                    "retweets": 88,
                    "replies": 19,
                    "views": 12000,
                    "author": {"screen_name": "karpathy", "name": "Andrej Karpathy"},
                    "quote": {
                        "text": f"Original writeup at {quoted_link}",
                        "author": {"screen_name": "qbuilder", "name": "Quoted Builder"},
                    },
                    "replies_preview": [
                        {"author": "alice", "text": "Confirmed on our benchmark!"}
                    ],
                }
            },
        )

    with httpx.Client(transport=httpx.MockTransport(ok_handler)) as client:
        res = verify_x_post(post_url, client=client)
    assert res.status == "ok"
    assert res.provider == "fxtwitter"
    assert res.handle == "karpathy"
    assert blog_link in res.external_links
    assert quoted_link in res.external_links
    assert any(c["kind"] == "quote" for c in res.comment_context)
    assert any(c["kind"] == "comment" for c in res.comment_context)
    for hdrs in seen_headers:
        lowered = {k.lower() for k in hdrs}
        assert "cookie" not in lowered
        assert "authorization" not in lowered

    # 2) 主通道 503 失败 → 自动降级到免登录公开 oEmbed
    def fallback_handler(request: httpx.Request) -> httpx.Response:
        if "fxtwitter" in request.url.host:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(
            200,
            json={
                "author_name": "Andrej Karpathy",
                "html": f"<blockquote><p>Fallback text {blog_link}</p></blockquote>",
            },
        )

    with httpx.Client(transport=httpx.MockTransport(fallback_handler)) as client:
        res_fb = verify_x_post(post_url, client=client)
    assert res_fb.status == "ok"
    assert res_fb.provider == "oembed"
    assert blog_link in res_fb.external_links

    # 3) 双通道全部失败 → 优雅降级并记录失败原因，绝不抛异常阻断主流程
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    with httpx.Client(transport=httpx.MockTransport(fail_handler)) as client:
        res_deg = verify_x_post(post_url, client=client)
    assert res_deg.status == "degraded"
    assert "fxtwitter" in res_deg.reason
    assert "oembed" in res_deg.reason


def test_e2e_reverse_discovery_five_signals_observing_and_user_core_confirm(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "radar.db"
    daily_path = tmp_path / "daily.json"
    now_iso = utc_now_iso()

    with RadarDatabase(db_path) as db:
        # 已有 core 源与用户手动 removed 源：反向发现绝不能覆盖 core 或复活 removed
        db.save_source(
            Source(
                source_id="core-existing",
                platform="rss",
                name="Existing Core",
                url=_u("existing-core.dev", "/rss.xml"),
                state="core",
            )
        )
        db.save_source(
            Source(
                source_id="removed-spam",
                platform="rss",
                name="Removed Spam",
                url=_u("removed-spam.dev", "/"),
                state="removed",
            )
        )

        # 构造覆盖 5 类信号的条目：
        # 1) A/B 级正向反馈内容 -> feedback-author.dev
        item_ab = UnifiedItem(
            item_id="item-ab",
            source_platform="rss",
            source_id="core-existing",
            source_name="Existing Core",
            collector="official_rss",
            title="高质量工程笔记",
            url=_u("existing-core.dev", "/post-1"),
            external_url=_u("feedback-author.dev", "/article"),
            content="正文提到已被移除的站点 " + _u("removed-spam.dev", "/promo"),
            collected_at=now_iso,
            author="Feedback Author",
            author_id="feedback-author",
        )
        db.save_item(item_ab)
        imp = db.upsert_impression_for_api("run-1", "item-ab", 1)
        db.update_feedback_for_api(imp["impression_id"], grade="A")

        # 2) 明确引用关系（evidence）+ 3) 优质评论 + 4) 原创实践 + 5) 外部博客链接
        item_rich = UnifiedItem(
            item_id="item-rich",
            source_platform="hn",
            source_id="core-existing",
            source_name="Existing Core",
            collector="hn_comments",
            title="Agent 工程架构实战评测",
            url=_u("practice-builder.dev", "/agent-benchmark"),
            content=(
                "原文引用参考 "
                + _u("cited-researcher.dev", "/paper-notes")
                + " 以及外链博客 "
                + _u("external-blogger.dev", "/feed.xml")
            ),
            collected_at=now_iso,
            author="Practice Builder",
            author_id="practice-builder",
            metadata={
                "top_comments": [
                    {
                        "author": "Comment Expert",
                        "text": "我们在生产环境复现过，详见 " + _u("comment-expert.dev", "/notes"),
                    }
                ]
            },
        )
        db.save_item(item_rich)
        db.save_analysis(
            Analysis(
                item_id="item-rich",
                topics=["AI 编程"],
                kind="article",
                claim="原创 Agent 基准实践",
                evidence=[
                    {"url": _u("practice-builder.dev", "/agent-benchmark"), "basis": "firsthand"},
                    {"url": _u("evidence-cited.dev", "/spec"), "basis": "firsthand"},
                ],
                analysis_status="ok",
                model="test-model",
            )
        )

        # 通过 Web API 触发反向发现
        app = FastAPI()
        app.include_router(create_sqlite_radar_router(db=db, daily_path=daily_path))
        client = TestClient(app)

        disc_resp = client.post("/api/radar/v1/sources/discover")
        assert disc_resp.status_code == 200
        discovered = disc_resp.json()["discovered"]
        assert len(discovered) >= 5

        by_id = {src["source_id"]: src for src in discovered}
        # 所有自动发现候选均严格进入 observing 观察名单，绝不自动变为 core
        for src in discovered:
            assert src["state"] == "observing"

        # 验证 5 类信号均有对应候选入观察名单
        all_signals = {sig for src in discovered for sig in src["config"].get("signals", [])}
        assert {
            "high_grade_feedback",
            "explicit_citation",
            "quality_comment",
            "original_practice",
            "external_blog_link",
        }.issubset(all_signals)

        # 绝不覆盖已有 core，也绝不复活用户 removed 的信源
        assert db.get_source("core-existing").state == "core"
        assert db.get_source("removed-spam").state == "removed"
        assert "obs-removed-spam-dev" not in by_id

        # 用户通过 Web API 手动确认将其中一个观察名单候选升级为 core
        target_id = discovered[0]["source_id"]
        confirm_resp = client.patch(
            f"/api/radar/v1/sources/{target_id}",
            json={"state": "core", "note": "用户验收确认升级"},
        )
        assert confirm_resp.status_code == 200
        assert confirm_resp.json()["state"] == "core"
        assert db.get_source(target_id).state == "core"

        # 再次调用反向发现幂等：不会重复新增也不会改回 observing
        again = discover_candidate_sources(db)
        assert again == []
        assert db.get_source(target_id).state == "core"
