"""Подключение к Yandex Cloud: все виды учётных данных, нормализация ключа,
понятные ошибки, ключ из формы «Модели ИИ» и блоки Яндекса через подключение."""
from __future__ import annotations

import base64
import json
import os
import tempfile

import pytest

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["RPA_DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ["RPA_TOKEN"] = "test-token"
os.environ["RPA_SECRET_KEY"] = "test-secret-key"

import httpx  # noqa: E402

from rpa_engine import Context, llm, run_process  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}
API_KEY = "AQVNxxYyZz0123456789abcdefghijklmnopqrstu"


class FakeYandex:
    """Подменяет httpx.post: имитирует IAM и Foundation Models API."""

    def __init__(self, valid_key: str = API_KEY, folder: str = "b1gfolder") -> None:
        self.valid_key, self.folder, self.calls = valid_key, folder, []

    def __call__(self, url, json=None, headers=None, **kw):
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        req = httpx.Request("POST", url)
        if url == llm.IAM_URL:
            if json.get("yandexPassportOauthToken") == "y0_goodtoken" or "jwt" in json:
                return httpx.Response(200, json={"iamToken": "t1.fromiam"}, request=req)
            return httpx.Response(401, json={"message": "bad"}, request=req)
        auth = headers.get("Authorization", "")
        if auth not in (f"Api-Key {self.valid_key}", "Bearer t1.fromiam", "Bearer t1.direct"):
            return httpx.Response(401, text='{"error":"Unknown api key"}', request=req)
        if not json["modelUri"].startswith(f"gpt://{self.folder}/"):
            return httpx.Response(403, text='{"error":"Permission denied"}', request=req)
        if url.endswith("/completion"):
            return httpx.Response(200, request=req, json={"result": {"alternatives": [
                {"message": {"role": "assistant", "text": "работает"}}]}})
        return httpx.Response(404, request=req)


@pytest.fixture
def fake(monkeypatch):
    f = FakeYandex()
    monkeypatch.setattr(httpx, "post", f)
    llm._IAM_CACHE.clear()
    return f


def conn(key, folder="b1gfolder", model="yandexgpt/latest"):
    return {"provider": "yandexgpt", "api_key": key, "folder_id": folder, "model": model}


def test_api_key_with_garbage_is_cleaned(fake):
    for raw in (API_KEY, f"  {API_KEY}\n", f"Api-Key {API_KEY}", f'"{API_KEY}"', f"{API_KEY[:20]}\n{API_KEY[20:]}"):
        assert llm.chat(conn(raw, folder=" b1gfolder\n"), "привет") == "работает"
    body = fake.calls[-1]["json"]
    assert body["modelUri"] == "gpt://b1gfolder/yandexgpt/latest"
    assert fake.calls[-1]["headers"]["x-folder-id"] == "b1gfolder"


def test_model_without_branch(fake):
    assert llm.chat(conn(API_KEY, model="yandexgpt-lite"), "x") == "работает"
    assert fake.calls[-1]["json"]["modelUri"] == "gpt://b1gfolder/yandexgpt-lite/latest"


def test_iam_and_oauth_tokens(fake):
    assert llm.chat(conn("t1.direct"), "x") == "работает"
    assert llm.chat(conn("y0_goodtoken"), "x") == "работает"
    assert fake.calls[-2]["url"] == llm.IAM_URL
    n = len(fake.calls)
    llm.chat(conn("y0_goodtoken"), "x")  # IAM-токен закэширован
    assert len(fake.calls) == n + 1


def test_authorized_key_json(fake):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    pk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = pk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption()).decode()
    key_json = json.dumps({"id": "ajekey", "service_account_id": "ajesa",
                           "private_key": "PLEASE DO NOT REMOVE THIS LINE!\n" + pem})
    assert llm.chat(conn(key_json), "x") == "работает"
    token = fake.calls[0]["json"]["jwt"]
    header = json.loads(base64.urlsafe_b64decode(token.split(".")[0] + "=="))
    assert header == {"typ": "JWT", "alg": "PS256", "kid": "ajekey"}


def test_clear_errors(fake):
    with pytest.raises(llm.LLMError, match="идентификатор API-ключа"):
        llm.chat(conn("ajeabcdefghij1234567"), "x")
    with pytest.raises(llm.LLMError, match="ключ не принят"):
        llm.chat(conn("AQVNwrongwrongwrong"), "x")
    with pytest.raises(llm.LLMError, match="ai.languageModels.user"):
        llm.chat(conn(API_KEY, folder="b1gother"), "x")
    with pytest.raises(llm.LLMError, match="folder_id"):
        llm.chat(conn(API_KEY, folder=""), "x")
    with pytest.raises(llm.LLMError, match="не указан ключ"):
        llm.chat(conn(""), "x")
    with pytest.raises(llm.LLMError, match="секрет «nope» не найден"):
        llm.chat(dict(conn(""), secret_error="Модель «y»: секрет «nope» не найден"), "x")


def test_yandex_blocks_use_ai_connection(fake):
    ctx = Context(config={"ai": {"claude": {"name": "claude", "provider": "anthropic", "is_default": True},
                                 "ya": dict(conn(API_KEY), name="ya")}})
    proc = {"nodes": [{"id": "s", "type": "core.start", "params": {}},
                      {"id": "g", "type": "yandex.gpt", "params": {"prompt": "Привет", "result": "a"}}],
            "edges": [{"source": "s", "sourceHandle": "out", "target": "g"}]}
    res = run_process(proc, None, ctx)
    assert res.status == "success", res.error
    assert ctx.vars["a"] == "работает"


def test_ai_form_stores_key_as_secret(fake):
    from fastapi.testclient import TestClient

    from orchestrator.main import app

    with TestClient(app) as c:
        # ключ вставлен прямо в поле «имя секрета» — тоже работает
        r = c.post("/api/ai", headers=AUTH, json={"name": "ya", "provider": "yandexgpt", "folder_id": "b1gfolder ",
                                                  "secret_name": API_KEY, "is_default": True})
        assert r.status_code == 201, r.text
        assert r.json()["secret_name"] == "ai_ya" and r.json()["folder_id"] == "b1gfolder"
        assert API_KEY not in r.text
        assert c.post(f"/api/ai/{r.json()['id']}/test", headers=AUTH).json() == {"ok": True, "answer": "работает"}
        # замена ключа через поле «Ключ API»
        upd = dict(r.json(), api_key="t1.direct")
        assert c.put(f"/api/ai/{r.json()['id']}", headers=AUTH, json=upd).status_code == 200
        assert c.post(f"/api/ai/{r.json()['id']}/test", headers=AUTH).json()["ok"]
        # несуществующий секрет — понятная ошибка сразу при сохранении
        bad = c.post("/api/ai", headers=AUTH, json={"name": "ya2", "provider": "yandexgpt", "folder_id": "b1g",
                                                    "secret_name": "no_such"})
        assert bad.status_code == 422 and "Ключ API" in bad.text
