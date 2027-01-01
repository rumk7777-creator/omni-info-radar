import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from repo_courier import web, web_service

PACK_FEED_TODAY = web_service.MOCK_DIR / "feed-today.json"


def request(app, method: str, path: str, **kwargs) -> httpx.Response:
    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(send())


@pytest.fixture
def state_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "radar_state.json"
    monkeypatch.setenv("RADAR_WEB_STATE_PATH", str(path))
    monkeypatch.delenv("RADAR_API_MODE", raising=False)
    return path


def make_impression(app, item_id: str = "repo11", position: int = 1) -> str:
    response = request(
        app,
        "POST",
        "/api/radar/v1/impressions",
        json={"run_id": "mock-run", "item_id": item_id, "position": position},
    )
    assert response.status_code == 200
    return response.json()["impression_id"]


def test_feed_returns_pack_samples_marked_simulated(state_path) -> None:
    app = web.create_app()
    today = request(app, "GET", "/api/radar/v1/feed?view=today")
    classic = request(app, "GET", "/api/radar/v1/feed?view=classic")
    pack = json.loads(PACK_FEED_TODAY.read_text(encoding="utf-8"))

    assert today.status_code == 200
    assert today.json()["simulated"] is True
    assert [entry["item"]["item_id"] for entry in today.json()["items"]] == [
        entry["item"]["item_id"] for entry in pack["items"]
    ]
    assert today.json()["failures"] == pack["failures"]
    assert classic.json()["items"][0]["candidate"]["stage"] == "classic"
    assert today.headers["cache-control"] == "no-store"


def test_feed_rejects_unknown_view(state_path) -> None:
    response = request(web.create_app(), "GET", "/api/radar/v1/feed?view=weekly")

    assert response.status_code == 400
    assert "today" in response.json()["detail"]


def test_feedback_sequence_matches_fixtures(state_path) -> None:
    """对齐 gpt02-pack/fixtures.json 的 feedback_sequence：评分与收藏互不影响。"""
    app = web.create_app()
    impression_id = make_impression(app)

    steps = (
        ({"grade": "A"}, {"grade": "A", "saved": False}),
        ({"saved": True}, {"grade": "A", "saved": True}),
        ({"grade": None}, {"grade": None, "saved": True}),
    )
    for body, expected in steps:
        response = request(app, "PUT", f"/api/radar/v1/feedback/{impression_id}", json=body)
        assert response.status_code == 200
        payload = response.json()
        assert {key: payload[key] for key in expected} == expected
        assert payload["simulated"] is True


def test_feedback_only_touches_explicit_fields(state_path) -> None:
    app = web.create_app()
    impression_id = make_impression(app)
    url = f"/api/radar/v1/feedback/{impression_id}"

    assert request(app, "PUT", url, json={"grade": "B"}).json()["grade"] == "B"
    # 显式 saved=null 不应把布尔置空，也不应算作一次变更。
    null_saved = request(app, "PUT", url, json={"saved": None})
    assert null_saved.json()["saved"] is False
    assert null_saved.json()["changed"] is False
    repeated = request(app, "PUT", url, json={"grade": "B"})
    assert repeated.json()["changed"] is False
    assert len(repeated.json()["history"]) == 1


def test_feedback_validation_errors(state_path) -> None:
    app = web.create_app()
    impression_id = make_impression(app)
    url = f"/api/radar/v1/feedback/{impression_id}"

    invalid_grade = request(app, "PUT", url, json={"grade": "F"})
    assert invalid_grade.status_code == 422
    assert '"input"' not in invalid_grade.text
    assert request(app, "PUT", url, json={}).status_code == 400
    missing = request(app, "PUT", "/api/radar/v1/feedback/missing", json={"grade": "A"})
    assert missing.status_code == 404


def test_undo_restores_previous_value(state_path) -> None:
    app = web.create_app()
    impression_id = make_impression(app)
    url = f"/api/radar/v1/feedback/{impression_id}"

    request(app, "PUT", url, json={"grade": "A"})
    saved = request(app, "PUT", url, json={"saved": True})
    assert saved.json()["previous"] == {"grade": "A", "saved": False, "reason": None}

    restored = request(app, "PUT", url, json=saved.json()["previous"])
    assert {key: restored.json()[key] for key in ("grade", "saved", "reason")} == {
        "grade": "A",
        "saved": False,
        "reason": None,
    }
    assert len(restored.json()["history"]) == 3


def test_impressions_are_idempotent_and_batchable(state_path) -> None:
    app = web.create_app()
    first = make_impression(app)
    again = make_impression(app, position=5)

    assert again == first
    batch = request(
        app,
        "POST",
        "/api/radar/v1/impressions",
        json={
            "impressions": [
                {"run_id": "mock-run", "item_id": "repo11", "position": 1},
                {"run_id": "mock-run", "item_id": "short", "position": 5},
            ]
        },
    )
    assert batch.status_code == 200
    returned = batch.json()["impressions"]
    assert [item["impression_id"] for item in returned] == [first, returned[1]["impression_id"]]
    assert returned[0]["position"] == 1
    assert returned[1]["position"] == 5
    empty_batch = request(app, "POST", "/api/radar/v1/impressions", json={"impressions": []})
    assert empty_batch.status_code == 422


def test_feedback_state_survives_restart_via_state_file(state_path) -> None:
    app = web.create_app()
    impression_id = make_impression(app)
    request(
        app, "PUT", f"/api/radar/v1/feedback/{impression_id}", json={"grade": "C", "saved": True}
    )

    restarted = web.create_app()
    response = request(
        restarted,
        "POST",
        "/api/radar/v1/impressions",
        json={"run_id": "mock-run", "item_id": "repo11", "position": 1},
    )

    assert response.json()["impression_id"] == impression_id
    assert (response.json()["grade"], response.json()["saved"]) == ("C", True)
    assert state_path.exists()


def test_preview_routes_do_not_touch_radar_state(state_path) -> None:
    app = web.create_app()

    assert request(app, "GET", "/").status_code == 200
    assert request(app, "GET", "/preview").status_code == 200
    assert request(app, "GET", "/health").json() == {"status": "ok"}
    assert request(app, "GET", "/api/options").status_code == 200

    assert not state_path.exists()
    preview = request(app, "GET", "/preview").text
    assert "今日精选" in preview
    assert 'href="/"' in preview


def test_radar_mode_off_keeps_page_and_reports_disconnected(monkeypatch) -> None:
    """接口未挂载：API 404、页面可用；阅读页不得内置静态样本回退。"""
    monkeypatch.setenv("RADAR_API_MODE", "off")
    monkeypatch.setenv("RADAR_WEB_STATE_PATH", "none")
    app = web.create_app()

    assert request(app, "GET", "/api/radar/v1/feed?view=today").status_code == 404
    page = request(app, "GET", "/")
    assert page.status_code == 200
    assert "/assets/mock/" not in page.text
    for asset in ("radar.js",):
        assert request(app, "GET", f"/assets/{asset}").status_code == 404
    assert request(app, "GET", "/assets/mock/feed-today.json").status_code == 200


def test_unknown_radar_mode_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("RADAR_API_MODE", "real")

    with pytest.raises(ValueError, match="RADAR_API_MODE"):
        web.create_app()


def observing_ids(app) -> list[str]:
    return [
        source["source_id"]
        for source in request(app, "GET", "/api/radar/v1/sources?state=observing").json()["sources"]
    ]


def test_sources_observe_and_patch_flow(state_path) -> None:
    app = web.create_app()
    observing = request(app, "GET", "/api/radar/v1/sources?state=observing")

    assert observing.status_code == 200
    assert observing.json()["simulated"] is True
    assert all(source["state"] == "observing" for source in observing.json()["sources"])
    assert "blog-official-notes" not in observing_ids(app)

    patched = request(
        app, "PATCH", "/api/radar/v1/sources/author-lichen", json={"state": "core"}
    )
    assert patched.status_code == 200
    assert patched.json()["state"] == "core"
    assert "author-lichen" not in observing_ids(app)
    unknown = request(app, "PATCH", "/api/radar/v1/sources/unknown", json={"state": "core"})
    assert unknown.status_code == 404
    bad_state = request(
        app, "PATCH", "/api/radar/v1/sources/author-lichen", json={"state": "paused"}
    )
    assert bad_state.status_code == 422
    assert request(app, "GET", "/api/radar/v1/sources?state=paused").status_code == 400


def test_refresh_run_dedupes_while_running_and_completes(state_path, monkeypatch) -> None:
    monkeypatch.setattr(web_service, "MOCK_RUN_SECONDS", 0.3)
    app = web.create_app()
    first = request(app, "POST", "/api/radar/v1/runs", json={"mode": "refresh"})

    assert first.status_code == 202
    assert first.json()["status"] == "running"
    assert first.json()["deduplicated"] is False
    second = request(app, "POST", "/api/radar/v1/runs", json={"mode": "refresh"})
    assert second.status_code == 200
    assert second.json()["run_id"] == first.json()["run_id"]
    assert second.json()["deduplicated"] is True

    time.sleep(0.35)
    finished = request(app, "GET", f"/api/radar/v1/runs/{first.json()['run_id']}")
    assert finished.json()["status"] == "completed"
    assert finished.json()["summary"]
    assert request(app, "GET", "/api/radar/v1/runs/missing").status_code == 404


def test_investigate_filters_by_topic_and_validates_request(state_path, monkeypatch) -> None:
    monkeypatch.setattr(web_service, "MOCK_RUN_SECONDS", 0.0)
    app = web.create_app()
    runs_url = "/api/radar/v1/runs"

    blank_topic = request(app, "POST", runs_url, json={"mode": "investigate", "topic": "  "})
    assert blank_topic.status_code == 400
    reversed_range = request(
        app,
        "POST",
        runs_url,
        json={
            "mode": "investigate",
            "topic": "x",
            "date_from": "2027-02-01",
            "date_to": "2027-01-01",
        },
    )
    assert reversed_range.status_code == 400

    created = request(
        app,
        "POST",
        runs_url,
        json={
            "mode": "investigate",
            "topic": "批量",
            "date_from": "2026-12-01",
            "date_to": "2027-01-31",
        },
    )
    assert created.status_code == 202
    result = request(app, "GET", f"{runs_url}/{created.json()['run_id']}").json()

    assert result["status"] == "completed"
    assert [entry["item"]["item_id"] for entry in result["items"]] == ["official", "counter"]
    assert "2 条匹配" in result["summary"]

    narrowed = request(
        app,
        "POST",
        runs_url,
        json={"mode": "investigate", "topic": "批量", "sources": ["mock-counter"]},
    )
    narrowed_result = request(app, "GET", f"{runs_url}/{narrowed.json()['run_id']}").json()
    assert [entry["item"]["item_id"] for entry in narrowed_result["items"]] == ["counter"]
    assert narrowed_result["request"]["sources"] == ["mock-counter"]
    # 来源也可按平台名过滤
    by_platform = request(
        app,
        "POST",
        runs_url,
        json={"mode": "investigate", "topic": "提示词", "sources": ["github"]},
    )
    platform_result = request(app, "GET", f"{runs_url}/{by_platform.json()['run_id']}").json()
    assert [entry["item"]["item_id"] for entry in platform_result["items"]] == ["repo11", "repo20k"]
    assert request(app, "POST", runs_url, json={"mode": "dig"}).status_code == 422


def test_radar_page_serves_required_assets(state_path) -> None:
    app = web.create_app()
    page = request(app, "GET", "/")
    alias = request(app, "GET", "/radar")

    assert page.status_code == 200
    assert alias.status_code == 200
    assert alias.text == page.text
    markers = (
        "/assets/radar.css",
        "/assets/radar-core.js",
        "/assets/radar-art.js",
        "/assets/radar-api.js",
        "/assets/radar-views.js",
        "/assets/radar-dialogs.js",
        'id="app"',
        'id="dialog"',
    )
    for marker in markers:
        assert marker in page.text
    # CSP 禁止内联脚本/样式/事件
    assert "style=" not in page.text
    assert "onclick" not in page.text
    assert "<script>" not in page.text.replace("<script src=", "")
    assets = ("radar.css", "radar-core.js", "radar-art.js", "radar-api.js", "radar-views.js")
    for asset in assets + ("radar-dialogs.js",):
        served = request(app, "GET", f"/assets/{asset}")
        assert served.status_code == 200
        assert "no-store" in served.headers["cache-control"]


def test_preferences_are_validated_and_persisted(state_path) -> None:
    app = web.create_app()
    assert request(app, "GET", "/api/radar/v1/preferences").json() | {"updated_at": None} == {
        "interests": [],
        "exclusions": [],
        "compact": False,
        "updated_at": None,
        "simulated": True,
    }
    assert request(app, "PUT", "/api/radar/v1/preferences", json={}).status_code == 400

    saved = request(
        app,
        "PUT",
        "/api/radar/v1/preferences",
        json={
            "interests": [" AI 协作 ", "提示词", "ai 协作", ""],
            "exclusions": ["广告"],
            "compact": True,
        },
    )
    assert saved.status_code == 200
    # 去空白、去空项、大小写不敏感去重（与原 PreviewRequest.clean_interests 规则一致）
    assert saved.json()["interests"] == ["AI 协作", "提示词"]
    assert saved.json()["exclusions"] == ["广告"]
    assert saved.json()["compact"] is True
    assert saved.json()["updated_at"]

    # 只改显式给出的字段
    partial = request(app, "PUT", "/api/radar/v1/preferences", json={"compact": False})
    assert partial.json()["interests"] == ["AI 协作", "提示词"]
    assert partial.json()["compact"] is False

    restarted = web.create_app()
    after = request(restarted, "GET", "/api/radar/v1/preferences").json()
    assert after["exclusions"] == ["广告"]
    assert after["compact"] is False
