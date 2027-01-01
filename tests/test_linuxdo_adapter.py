"""Linux.do 公开 Discourse JSON 采集器离线单元测试。"""

from __future__ import annotations

from typing import Any

import pytest

from repo_courier.candidates import Source
from repo_courier.radar_runner import default_radar_sources
from repo_courier.sources import default_adapters
from repo_courier.sources.linuxdo import DEFAULT_LINUXDO_URL, LinuxDoAdapter


def _sample_payload() -> dict[str, Any]:
    return {
        "users": [
            {"id": 10, "username": "neo"},
            {"id": 20, "username": "trinity"},
        ],
        "topic_list": {
            "topics": [
                {
                    "id": 50001,
                    "title": "实测本地代理与多模型路由配置",
                    "slug": "local-proxy-routing",
                    "excerpt": "<p>记录完整排查过程与实测延迟对比。</p>",
                    "created_at": "2027-01-01T06:00:00.000Z",
                    "category_id": 4,
                    "tags": ["ai", "proxy"],
                    "posts_count": 18,
                    "views": 640,
                    "like_count": 32,
                    "posters": [
                        {"user_id": 10, "description": "Original Poster"},
                        {"user_id": 20, "description": "Most Recent Poster"},
                    ],
                },
                {
                    "id": 50002,
                    "title": "无摘要的新帖标题",
                    "slug": "title-only-topic",
                    "excerpt": "",
                    "created_at": "2027-01-01T06:10:00.000Z",
                    "category_id": 4,
                    "tags": [],
                    "posts_count": 1,
                    "views": 12,
                    "like_count": 0,
                    "posters": [{"user_id": 20, "description": "Original Poster"}],
                },
            ]
        },
    }


def test_linuxdo_adapter_parses_topics_and_dedups_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_calls: list[tuple[str, str | None]] = []

    def fake_fetch(url: str, proxy: str | None) -> dict[str, Any]:
        seen_calls.append((url, proxy))
        return _sample_payload()

    proxy_marker = "proxy-enabled-marker"
    monkeypatch.setenv("HTTPS_PROXY", proxy_marker)
    source = Source(
        source_id="linuxdo-latest",
        platform="linuxdo",
        name="Linux.do 最新主题",
        url=DEFAULT_LINUXDO_URL,
        use_proxy=True,
    )
    adapter = LinuxDoAdapter(fetcher=fake_fetch)

    first = adapter.fetch(source)
    assert seen_calls == [(DEFAULT_LINUXDO_URL, proxy_marker)]
    assert len(first.items) == 2

    t1, t2 = first.items
    assert t1.source_platform == "linuxdo"
    assert t1.url.endswith("/t/local-proxy-routing/50001")
    assert t1.author == "neo"
    assert t1.content_status == "summary"
    assert t1.metadata["like_count"] == 32
    assert t1.metadata["tags"] == ["ai", "proxy"]
    assert t2.content_status == "meta"
    assert "回复" in t2.summary
    assert t2.author == "trinity"

    second = adapter.fetch(source, cursor=first.next_cursor)
    assert second.items == []


def test_linuxdo_adapter_skips_proxy_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_proxies: list[str | None] = []

    def fake_fetch(url: str, proxy: str | None) -> dict[str, Any]:
        del url
        seen_proxies.append(proxy)
        return {"users": [], "topic_list": {"topics": []}}

    monkeypatch.setenv("HTTPS_PROXY", "proxy-enabled-marker")
    source = Source(
        source_id="linuxdo-direct",
        platform="linuxdo",
        name="Linux.do 直连",
        url=DEFAULT_LINUXDO_URL,
        use_proxy=False,
    )
    LinuxDoAdapter(fetcher=fake_fetch).fetch(source)
    assert seen_proxies == [None]


def test_linuxdo_adapter_fetches_detail_and_filters_low_likes() -> None:
    def fake_fetch(url: str, proxy: str | None) -> dict[str, Any]:
        del proxy
        if url.endswith("/t/50001.json"):
            return {
                "post_stream": {
                    "posts": [
                        {"username": "neo", "cooked": "<p>完整复现步骤与代理分流配置。</p>"},
                        {
                            "username": "morpheus",
                            "cooked": "<p>补充一个实测更稳的参数配置方案，延迟减半。</p>",
                            "score": 15,
                            "actions_summary": [{"id": 2, "count": 9}],
                        },
                    ]
                }
            }
        return _sample_payload()

    source = Source(
        source_id="linuxdo-top",
        platform="linuxdo",
        name="Linux.do 今日热榜",
        url=DEFAULT_LINUXDO_URL,
        use_proxy=False,
        config={"min_likes": 5, "fetch_detail_limit": 2},
    )
    fetched = LinuxDoAdapter(fetcher=fake_fetch).fetch(source)
    assert len(fetched.items) == 1
    item = fetched.items[0]
    assert item.content_status == "full"
    assert "【主帖内容】" in item.content
    assert "【高赞回复】" in item.content
    assert "morpheus" in item.content


def test_linuxdo_registered_in_defaults() -> None:
    assert "linuxdo" in default_adapters()
    assert "linuxdo-latest" in {src.source_id for src in default_radar_sources()}
