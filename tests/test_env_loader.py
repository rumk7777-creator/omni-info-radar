"""测试本地 .env 自动加载与优先级逻辑。"""

from __future__ import annotations

from pathlib import Path

from repo_courier.env_loader import load_dotenv, parse_dotenv
from repo_courier.radar_runner import _resolve_today_limit, build_model_client_from_env


def test_parse_dotenv_handles_comments_quotes_export_and_inline_comments() -> None:
    text = """
    # 注释行
    RADAR_API_MODE=sqlite
    export PORT=8001
    RADAR_PROXY="socks5://127.0.0.1:10808"
    SINGLE='hello # not comment'
    UNQUOTED=abc # trailing comment
    EMPTY=
    """
    parsed = parse_dotenv(text)
    assert parsed == {
        "RADAR_API_MODE": "sqlite",
        "PORT": "8001",
        "RADAR_PROXY": "socks5://127.0.0.1:10808",
        "SINGLE": "hello # not comment",
        "UNQUOTED": "abc",
        "EMPTY": "",
    }


def test_load_dotenv_handles_bom_and_respects_existing_env(tmp_path: Path, monkeypatch) -> None:
    env_file = tmp_path / "local.env"
    env_file.write_bytes(
        "\ufeffRADAR_API_MODE=sqlite\nPORT=8001\nRADAR_TODAY_LIMIT=25\n".encode()
    )
    monkeypatch.setenv("PORT", "9000")
    monkeypatch.delenv("RADAR_API_MODE", raising=False)
    monkeypatch.delenv("RADAR_TODAY_LIMIT", raising=False)

    loaded = load_dotenv(env_file)
    assert loaded["RADAR_API_MODE"] == "sqlite"
    assert "PORT" not in loaded
    assert _resolve_today_limit(None) == 25
    assert _resolve_today_limit(12) == 12


def test_load_dotenv_missing_file_returns_empty(tmp_path: Path) -> None:
    assert load_dotenv(tmp_path / "does_not_exist.env") == {}


def test_build_model_client_from_env_normalizes_endpoint(monkeypatch) -> None:
    monkeypatch.setenv("REPO_LLM_API_KEY", "sk-test")
    monkeypatch.setenv("REPO_LLM_MODEL", "deepseek-chat")
    monkeypatch.setenv("REPO_LLM_BASE_URL", "https://api.deepseek.com/v1")

    client, model = build_model_client_from_env()
    assert client is not None
    assert model == "deepseek-chat"
    assert client._config.base_url == "https://api.deepseek.com/v1/chat/completions"
    client.close()

    monkeypatch.setenv("REPO_LLM_BASE_URL", "https://api.deepseek.com/v1/chat/completions")
    client2, _ = build_model_client_from_env()
    assert client2 is not None
    assert client2._config.base_url == "https://api.deepseek.com/v1/chat/completions"
    client2.close()
