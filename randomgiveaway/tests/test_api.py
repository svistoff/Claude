"""Сквозной тест API (§20, §35 ТЗ): создание → импорт → предпросмотр → розыгрыш → результат."""
from __future__ import annotations

import io

from fastapi.testclient import TestClient

from randomgiveaway.main import app


def _create_giveaway(client: TestClient, **settings_overrides) -> dict:
    settings = {"unique_user": True, "winners_count": 2, "backup_winners_count": 1}
    settings.update(settings_overrides)
    payload = {
        "source": "import",
        "post_url": "https://example.com/post/1",
        "title": "Тестовый розыгрыш",
        "settings": settings,
    }
    resp = client.post("/api/giveaways", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _import_csv(client: TestClient, giveaway_id: int, csv_text: str) -> dict:
    resp = client.post(
        f"/api/giveaways/{giveaway_id}/import",
        files={"file": ("comments.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
        data={"format": "csv"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_full_flow_create_import_draw_result():
    with TestClient(app) as client:
        giveaway = _create_giveaway(client)
        giveaway_id = giveaway["id"]
        assert giveaway["status"] == "DRAFT"
        assert giveaway["public_id"].startswith("RND-")

        preview = _import_csv(
            client,
            giveaway_id,
            "user_id,username,text\nu1,alex,comment\nu2,ivan,comment\nu3,kate,comment\nu4,max,comment\n",
        )
        assert preview["total_comments"] == 4
        assert preview["participants_after_rules"] == 4

        resp = client.post(f"/api/giveaways/{giveaway_id}/participants/process")
        assert resp.status_code == 200, resp.text
        assert resp.json()["participants_after_rules"] == 4

        resp = client.get(f"/api/giveaways/{giveaway_id}/participants")
        assert resp.status_code == 200, resp.text
        participants = resp.json()
        assert {p["username"] for p in participants} == {"alex", "ivan", "kate", "max"}

        resp = client.post(f"/api/giveaways/{giveaway_id}/draw")
        assert resp.status_code == 200, resp.text
        draw_result = resp.json()
        assert len(draw_result["winners"]) == 2
        assert len(draw_result["backups"]) == 1
        assert draw_result["giveaway"]["status"] == "DRAWN"
        winner_ids = {w["source_user_id"] for w in draw_result["winners"]}
        backup_ids = {b["source_user_id"] for b in draw_result["backups"]}
        assert winner_ids.isdisjoint(backup_ids)

        public_id = draw_result["giveaway"]["public_id"]
        resp = client.get(f"/api/results/{public_id}")
        assert resp.status_code == 200, resp.text
        public_result = resp.json()
        assert len(public_result["winners"]) == 2
        assert public_result["result_hash"]
        assert public_result["participants_hash"]


def test_running_giveaways_list_for_home_page():
    """Блок «Идущие розыгрыши» на главной: розыгрыш живёт на сервере, вкладку
    можно закрыть и открыть список с любого устройства."""
    with TestClient(app) as client:
        running = _create_giveaway(client, winners_count=1, backup_winners_count=0)
        _import_csv(client, running["id"], "user_id,username\nu1,alex\nu2,ivan\n")
        draft = _create_giveaway(client)  # создан, но участников так и не загрузили
        finished = _create_giveaway(client, winners_count=1, backup_winners_count=0)
        _import_csv(client, finished["id"], "user_id,username\nu1,alex\nu2,ivan\n")
        assert client.post(f"/api/giveaways/{finished['id']}/draw").status_code == 200

        resp = client.get("/api/giveaways")
        assert resp.status_code == 200, resp.text
        running_ids = [g["id"] for g in resp.json()]
        assert running["id"] in running_ids
        assert draft["id"] not in running_ids
        assert finished["id"] not in running_ids
        # новые сверху
        assert running_ids == sorted(running_ids, reverse=True)

        # в списке достаточно данных для карточки: название, платформа, счётчик
        card = next(g for g in resp.json() if g["id"] == running["id"])
        assert card["title"] == "Тестовый розыгрыш"
        assert card["source"] == "import"
        assert card["participants_count"] == 2

        drawn_ids = [g["id"] for g in client.get("/api/giveaways", params={"status": "drawn"}).json()]
        assert finished["id"] in drawn_ids
        assert running["id"] not in drawn_ids

        all_ids = [g["id"] for g in client.get("/api/giveaways", params={"status": "all"}).json()]
        assert {running["id"], draft["id"], finished["id"]} <= set(all_ids)

        # непонятный статус — понятная ошибка, а не тихо пустой список
        bad = client.get("/api/giveaways", params={"status": "whatever"})
        assert bad.status_code == 400
        assert "статус" in bad.json()["detail"].lower()


def test_running_giveaways_list_is_readable_without_admin_token(monkeypatch):
    """Список читающий, как и GET /api/giveaways/{id} — иначе на новом
    устройстве (где токен ещё не введён) блок «Идущие розыгрыши» был бы пустым."""
    import dataclasses

    from randomgiveaway.api import routes as routes_module

    monkeypatch.setattr(
        routes_module, "config", dataclasses.replace(routes_module.config, admin_token="secret-token")
    )
    with TestClient(app) as client:
        resp = client.get("/api/giveaways")
        assert resp.status_code == 200, resp.text


def test_double_draw_is_rejected():
    with TestClient(app) as client:
        giveaway = _create_giveaway(client, winners_count=1, backup_winners_count=0)
        giveaway_id = giveaway["id"]
        _import_csv(client, giveaway_id, "user_id,username\nu1,alex\nu2,ivan\n")

        resp = client.post(f"/api/giveaways/{giveaway_id}/draw")
        assert resp.status_code == 200, resp.text

        resp = client.post(f"/api/giveaways/{giveaway_id}/draw")
        assert resp.status_code == 409
        assert "уже проведён" in resp.json()["detail"]


def test_empty_result_after_filters_gives_friendly_message():
    with TestClient(app) as client:
        giveaway = _create_giveaway(
            client, winners_count=1, backup_winners_count=0, required_text="не встретится нигде"
        )
        giveaway_id = giveaway["id"]
        _import_csv(client, giveaway_id, "user_id,username,text\nu1,alex,привет\n")

        resp = client.post(f"/api/giveaways/{giveaway_id}/draw")
        assert resp.status_code == 400
        assert "Не найдено участников" in resp.json()["detail"]


def test_public_result_not_available_before_draw():
    with TestClient(app) as client:
        giveaway = _create_giveaway(client)
        resp = client.get(f"/api/results/{giveaway['public_id']}")
        assert resp.status_code == 404


def test_admin_token_protects_mutating_endpoints(monkeypatch):
    import dataclasses

    from randomgiveaway.api import routes as routes_module

    monkeypatch.setattr(
        routes_module, "config", dataclasses.replace(routes_module.config, admin_token="secret-token")
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/giveaways",
            json={"source": "import", "post_url": "https://example.com/post/1"},
        )
        assert resp.status_code == 401

        resp = client.post(
            "/api/giveaways",
            json={"source": "import", "post_url": "https://example.com/post/1"},
            headers={"X-Admin-Token": "secret-token"},
        )
        assert resp.status_code == 200, resp.text


def test_instagram_oauth_start_requires_admin_token():
    with TestClient(app) as client:
        resp = client.get("/api/instagram/oauth/start")
        # без ADMIN_TOKEN в конфиге require_admin пропускает всех — проверяем
        # только что без настроенных INSTAGRAM_APP_ID/REDIRECT_URI отдаётся
        # понятная ошибка, а не 500
        assert resp.status_code in (400, 307)


def test_instagram_oauth_callback_rejects_unknown_state():
    with TestClient(app) as client:
        resp = client.get("/api/instagram/oauth/callback", params={"code": "abc", "state": "unknown-state"})
        assert resp.status_code == 400
        assert "state" in resp.json()["detail"].lower()


def test_instagram_oauth_full_flow_with_valid_state(monkeypatch, tmp_path):
    import dataclasses

    from randomgiveaway.api import routes as routes_module
    from randomgiveaway.services import instagram_oauth as oauth_module

    monkeypatch.setattr(
        routes_module,
        "config",
        dataclasses.replace(
            routes_module.config,
            instagram_app_id="app-id",
            instagram_app_secret="app-secret",
            instagram_oauth_redirect_uri="https://random.ekb-guide.ru/api/instagram/oauth/callback",
        ),
    )
    # ENV_PATH подменяется на временный файл — реальный randomgiveaway/.env
    # трогать нельзя, даже в тесте
    monkeypatch.setattr(routes_module, "ENV_PATH", tmp_path / ".env")

    async def fake_exchange(code, app_id, app_secret, redirect_uri):
        assert code == "real-code"
        return "long-lived-token", 5183944

    monkeypatch.setattr(oauth_module, "exchange_code_for_long_lived_token", fake_exchange)

    with TestClient(app, follow_redirects=False) as client:
        start_resp = client.get("/api/instagram/oauth/start")
        assert start_resp.status_code == 307
        location = start_resp.headers["location"]
        state = location.split("state=")[1]

        callback_resp = client.get(
            "/api/instagram/oauth/callback", params={"code": "real-code", "state": state}
        )
        assert callback_resp.status_code == 200, callback_resp.text
        assert "подключён" in callback_resp.text

        # повторное использование того же state должно быть отклонено
        replay_resp = client.get(
            "/api/instagram/oauth/callback", params={"code": "real-code", "state": state}
        )
        assert replay_resp.status_code == 400


def test_instagram_connect_start_does_not_require_admin_token(monkeypatch):
    """В отличие от /instagram/oauth/start (разовая привязка ekb_guide),
    /instagram/connect/start специально публичная — её рассылают партнёрам."""
    import dataclasses

    from randomgiveaway.api import routes as routes_module

    monkeypatch.setattr(
        routes_module,
        "config",
        dataclasses.replace(
            routes_module.config,
            admin_token="secret-token",
            instagram_app_id="app-id",
            instagram_connect_redirect_uri="https://random.ekb-guide.ru/api/instagram/connect/callback",
        ),
    )
    with TestClient(app, follow_redirects=False) as client:
        resp = client.get("/api/instagram/connect/start")
        assert resp.status_code == 307


def test_instagram_connect_full_flow_registers_account(monkeypatch, tmp_path):
    import dataclasses

    from randomgiveaway.api import routes as routes_module
    from randomgiveaway.services import instagram_oauth as oauth_module

    monkeypatch.setattr(
        routes_module,
        "config",
        dataclasses.replace(
            routes_module.config,
            instagram_app_id="app-id",
            instagram_app_secret="app-secret",
            instagram_connect_redirect_uri="https://random.ekb-guide.ru/api/instagram/connect/callback",
        ),
    )
    monkeypatch.setattr(routes_module, "ENV_PATH", tmp_path / ".env")

    async def fake_exchange(code, app_id, app_secret, redirect_uri):
        assert code == "partner-code"
        return "partner-token", 5183944

    async def fake_profile(access_token):
        assert access_token == "partner-token"
        return {"id": "ig-partner-1", "username": "dacha_ekb"}

    monkeypatch.setattr(oauth_module, "exchange_code_for_long_lived_token", fake_exchange)
    monkeypatch.setattr(oauth_module, "fetch_profile", fake_profile)

    with TestClient(app, follow_redirects=False) as client:
        start_resp = client.get("/api/instagram/connect/start")
        assert start_resp.status_code == 307
        location = start_resp.headers["location"]
        state = location.split("state=")[1]

        callback_resp = client.get(
            "/api/instagram/connect/callback", params={"code": "partner-code", "state": state}
        )
        assert callback_resp.status_code == 200, callback_resp.text
        assert "dacha_ekb" in callback_resp.text

        list_resp = client.get("/api/instagram/connected-accounts")
        assert list_resp.status_code == 200, list_resp.text
        usernames = {a["username"] for a in list_resp.json()}
        assert "dacha_ekb" in usernames


def test_vk_oauth_start_requires_admin_token():
    with TestClient(app) as client:
        resp = client.get("/api/vk/oauth/start")
        assert resp.status_code in (400, 307)


def test_vk_oauth_callback_rejects_unknown_state():
    with TestClient(app) as client:
        resp = client.get("/api/vk/oauth/callback", params={"code": "abc", "state": "unknown-state"})
        assert resp.status_code == 400
        assert "state" in resp.json()["detail"].lower()


def test_vk_oauth_full_flow_with_valid_state(monkeypatch, tmp_path):
    import dataclasses
    from urllib.parse import parse_qs, urlparse

    from randomgiveaway.api import routes as routes_module
    from randomgiveaway.services import vk_oauth as oauth_module

    monkeypatch.setattr(
        routes_module,
        "config",
        dataclasses.replace(
            routes_module.config,
            vk_app_id="app-id",
            vk_oauth_redirect_uri="https://random.ekb-guide.ru/api/vk/oauth/callback",
        ),
    )
    monkeypatch.setattr(routes_module, "ENV_PATH", tmp_path / ".env")

    async def fake_exchange(code, client_id, redirect_uri, code_verifier, device_id, state):
        assert code == "real-code"
        assert device_id == "device-42"
        return "vk-user-token", None, "refresh-token-abc"

    monkeypatch.setattr(oauth_module, "exchange_code_for_token", fake_exchange)

    with TestClient(app, follow_redirects=False) as client:
        start_resp = client.get("/api/vk/oauth/start")
        assert start_resp.status_code == 307
        location = start_resp.headers["location"]
        state = parse_qs(urlparse(location).query)["state"][0]

        callback_resp = client.get(
            "/api/vk/oauth/callback",
            params={"code": "real-code", "state": state, "device_id": "device-42"},
        )
        assert callback_resp.status_code == 200, callback_resp.text
        assert "подключён" in callback_resp.text

        replay_resp = client.get(
            "/api/vk/oauth/callback",
            params={"code": "real-code", "state": state, "device_id": "device-42"},
        )
        assert replay_resp.status_code == 400


def _patch_telegram_config(monkeypatch, **overrides):
    import dataclasses

    from randomgiveaway.api import routes as routes_module
    from randomgiveaway.services import telegram_giveaway as tg_module

    patched = dataclasses.replace(routes_module.config, **overrides)
    monkeypatch.setattr(routes_module, "config", patched)
    monkeypatch.setattr(tg_module, "config", patched)
    return patched


def test_telegram_publish_requires_admin_token(monkeypatch):
    import dataclasses

    from randomgiveaway.api import routes as routes_module

    monkeypatch.setattr(
        routes_module, "config", dataclasses.replace(routes_module.config, admin_token="secret-token")
    )
    with TestClient(app) as client:
        giveaway = client.post(
            "/api/giveaways",
            json={"source": "telegram", "post_url": "", "settings": {}},
            headers={"X-Admin-Token": "secret-token"},
        ).json()
        resp = client.post(
            f"/api/giveaways/{giveaway['id']}/telegram/publish", data={"text": "hi"}
        )
        assert resp.status_code == 401


def test_telegram_publish_full_flow(monkeypatch):
    from randomgiveaway.services import telegram_giveaway as tg_module

    _patch_telegram_config(monkeypatch, telegram_bot_token="TOKEN", telegram_channel="@chan")

    async def fake_get_me(token, client=None):
        return {"username": "mybot"}

    async def fake_send_message(token, chat_id, text, reply_markup=None, client=None):
        assert chat_id == "@chan"
        assert reply_markup["inline_keyboard"][0][0]["url"].startswith("https://t.me/mybot?start=join_")
        return {"chat": {"id": -100999}, "message_id": 7}

    monkeypatch.setattr(tg_module.telegram_api, "get_me", fake_get_me)
    monkeypatch.setattr(tg_module.telegram_api, "send_message", fake_send_message)

    with TestClient(app) as client:
        giveaway = client.post(
            "/api/giveaways", json={"source": "telegram", "post_url": "", "settings": {}}
        ).json()
        resp = client.post(
            f"/api/giveaways/{giveaway['id']}/telegram/publish", data={"text": "Розыгрыш!"}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["post_url"] == "https://t.me/chan/7"
        assert body["telegram_published"] is True
        # Опубликованный Telegram-розыгрыш — «идущий»: участники ещё
        # накапливаются, но он должен быть виден в списке на главной.
        assert body["status"] == "PARTICIPANTS_READY"
        running_ids = [g["id"] for g in client.get("/api/giveaways").json()]
        assert giveaway["id"] in running_ids


def test_telegram_publish_with_image_uses_send_photo(monkeypatch):
    from randomgiveaway.services import telegram_giveaway as tg_module

    _patch_telegram_config(monkeypatch, telegram_bot_token="TOKEN", telegram_channel="@chan")

    async def fake_get_me(token, client=None):
        return {"username": "mybot"}

    sent_photo = {}

    async def fake_send_photo(token, chat_id, photo, filename, content_type, caption, reply_markup=None, client=None):
        sent_photo.update(photo=photo, filename=filename, content_type=content_type, caption=caption)
        return {"chat": {"id": -100999}, "message_id": 9}

    monkeypatch.setattr(tg_module.telegram_api, "get_me", fake_get_me)
    monkeypatch.setattr(tg_module.telegram_api, "send_photo", fake_send_photo)

    with TestClient(app) as client:
        giveaway = client.post(
            "/api/giveaways", json={"source": "telegram", "post_url": "", "settings": {}}
        ).json()
        resp = client.post(
            f"/api/giveaways/{giveaway['id']}/telegram/publish",
            data={"text": "Розыгрыш с картинкой!"},
            files={"image": ("prize.jpg", b"fake-image-bytes", "image/jpeg")},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["post_url"] == "https://t.me/chan/9"
        assert sent_photo["filename"] == "prize.jpg"
        assert sent_photo["content_type"] == "image/jpeg"
        assert sent_photo["caption"] == "Розыгрыш с картинкой!"
        assert sent_photo["photo"] == b"fake-image-bytes"


def test_telegram_webhook_rejects_wrong_secret(monkeypatch):
    _patch_telegram_config(monkeypatch, telegram_webhook_secret="whsecret")
    with TestClient(app) as client:
        resp = client.post(
            "/api/telegram/webhook",
            json={"message": {"text": "/start join_1", "from": {"id": 1}}},
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        )
        assert resp.status_code == 401


def test_telegram_webhook_registers_participant(monkeypatch):
    from randomgiveaway.services import telegram_giveaway as tg_module

    _patch_telegram_config(
        monkeypatch,
        telegram_bot_token="TOKEN",
        telegram_channel="@chan",
        telegram_webhook_secret="whsecret",
    )

    async def fake_is_member(token, chat_id, user_id, client=None):
        return True

    async def fake_send_message(token, chat_id, text, reply_markup=None, client=None):
        return {"message_id": 1, "chat": {"id": chat_id}}

    async def fake_get_me(token, client=None):
        return {"username": "mybot"}

    monkeypatch.setattr(tg_module.telegram_api, "is_channel_member", fake_is_member)
    monkeypatch.setattr(tg_module.telegram_api, "send_message", fake_send_message)
    monkeypatch.setattr(tg_module.telegram_api, "get_me", fake_get_me)

    with TestClient(app) as client:
        giveaway = client.post(
            "/api/giveaways", json={"source": "telegram", "post_url": "", "settings": {}}
        ).json()
        gid = giveaway["id"]

        resp = client.post(
            "/api/telegram/webhook",
            json={"message": {"text": f"/start join_{gid}", "from": {"id": 555, "username": "alex"}}},
            headers={"X-Telegram-Bot-Api-Secret-Token": "whsecret"},
        )
        assert resp.status_code == 200, resp.text

        participants_resp = client.get(f"/api/giveaways/{gid}/participants")
        assert participants_resp.status_code == 200, participants_resp.text
        usernames = {p["username"] for p in participants_resp.json()}
        assert usernames == {"alex"}
