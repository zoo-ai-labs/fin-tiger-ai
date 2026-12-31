"""Language settings, request isolation, and persistence of localized replies."""

import asyncio
from uuid import uuid4

import httpx
import pytest

from smart_money_agent import questions
from smart_money_agent.dataset_cli import definitions
from smart_money_agent.i18n import DISCLAIMER_EN
from smart_money_agent.locales import configured_locale, request_locale
from smart_money_agent.mock_api import create_mock_app
from smart_money_agent.settings import Settings


def test_locale_defaults_and_overrides(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_QUESTION_LOCALE", raising=False)
    config = tmp_path / ".env"
    dsns = dict(reader_dsn="postgresql://reader/db", session_dsn="postgresql://session/db")
    assert Settings(_env_file=None, **dsns).question_locale == "en"
    assert configured_locale(env_file=tmp_path / "missing") == "en"
    config.write_text("AGENT_QUESTION_LOCALE=zh\n")
    assert Settings(_env_file=config, **dsns).question_locale == configured_locale(env_file=config) == "zh"
    monkeypatch.setenv("AGENT_QUESTION_LOCALE", "en")
    assert Settings(_env_file=config, **dsns).question_locale == configured_locale(env_file=config) == "en"
    assert questions.q1().startswith("What")
    english = definitions()
    monkeypatch.setenv("AGENT_QUESTION_LOCALE", "zh")
    chinese = definitions()
    assert len(english) == len(chinese) == 13
    for en, zh in zip(english, chinese, strict=True):
        assert en[:-1] == zh[:-1]
        assert en[-1].isascii() and not zh[-1].isascii()
    monkeypatch.setenv("AGENT_QUESTION_LOCALE", "fr")
    with pytest.raises(ValueError, match="AGENT_QUESTION_LOCALE"):
        configured_locale()


def test_supported_language_preferences():
    assert request_locale("zh-CN, en;q=0.8", "en") == "zh"
    assert request_locale("zh;q=0.1, en-US;q=0.8", "zh") == "en"
    assert request_locale("zh;q=0, fr, *", "en") == "en"


@pytest.mark.parametrize("default", ["en", "zh"])
async def test_language_is_request_local(default):
    transport = httpx.ASGITransport(app=create_mock_app(api_key="", locale=default))
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as client:
        async def check(preference):
            headers = {"Accept-Language": preference} if preference else {}
            language = preference or default
            response = await client.post("/v1/chat", json={"message": questions.q7(locale="zh")}, headers=headers)
            assert response.headers["Content-Language"] == language
            assert response.json()["data"]["items"][0]["meaning"].isascii() == (language == "en")
            error = await client.post("/v1/chat", content=b"x" * 32769, headers=headers)
            assert error.status_code == 413 and error.headers["Content-Language"] == language
            assert error.json()["message"].isascii() == (language == "en")

        await asyncio.gather(check("zh"), check("en"), check(None))


async def test_database_replay_preserves_original_language(client):
    body = {"message": questions.q7(locale="zh"), "request_id": str(uuid4()), "session_id": str(uuid4())}
    first = await client.post("/v1/chat", json=body)
    default = client.app.state.settings.question_locale
    assert first.headers["Content-Language"] == default and first.json()["code"] == "OK"
    assert (first.json()["disclaimer"] == DISCLAIMER_EN) == (default == "en")
    override = "zh" if default == "en" else "en"
    client.headers["Accept-Language"] = override
    replay = await client.post("/v1/chat", json=body)
    assert replay.headers["Content-Language"] == default and replay.json() == first.json()
    another = await client.post("/v1/chat", json={**body, "request_id": str(uuid4())})
    assert another.headers["Content-Language"] == override
    assert another.json()["data"]["items"][0]["meaning"].isascii() == (override == "en")
