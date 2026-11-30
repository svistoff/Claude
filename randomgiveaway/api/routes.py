"""API-эндпоинты (§20 ТЗ). Названия/набор соответствуют ТЗ; ТЗ прямо допускает
их изменение при реализации."""
from __future__ import annotations

import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from randomgiveaway.adapters.import_adapter import ImportAdapter
from randomgiveaway.adapters.instagram_adapter import InstagramAdapter
from randomgiveaway.adapters.vk_adapter import VKAdapter
from randomgiveaway.api.schemas import (
    CreateGiveawayRequest,
    DrawResultOut,
    GiveawayOut,
    InstagramConnectedAccountOut,
    ParticipantOut,
    ParticipantsPreviewOut,
    PublicResultOut,
    WinnerOut,
)
from randomgiveaway.config import ENV_PATH, config
from randomgiveaway.database.models import Participant, Winner
from randomgiveaway.env_file import set_env_var
from randomgiveaway.services import giveaways as giveaway_service
from randomgiveaway.services import instagram_accounts
from randomgiveaway.services import instagram_oauth
from randomgiveaway.services import instagram_tags
from randomgiveaway.services import telegram_giveaway
from randomgiveaway.services import vk_oauth

router = APIRouter(prefix="/api")

_LIVE_ADAPTERS = {
    "instagram": lambda: InstagramAdapter(config.instagram_access_token),
    "vk": lambda: VKAdapter(config.vk_access_token),
}


def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    """Простая защита мутирующих ручек без полноценной регистрации
    пользователей (§17, §24 ТЗ). Если ADMIN_TOKEN не задан в .env — проверка
    отключена (удобно для локальной разработки), это осознанный компромисс
    для Этапа 1, а не финальная модель безопасности."""
    if config.admin_token and x_admin_token != config.admin_token:
        raise HTTPException(status_code=401, detail="Неверный или отсутствующий административный токен")


def _to_winner_out(w: Winner, p: Participant) -> WinnerOut:
    return WinnerOut(
        position=w.position,
        source_user_id=p.source_user_id,
        username=p.username,
        display_name=p.display_name,
        comment_count=p.comment_count,
    )


@router.post("/giveaways", response_model=GiveawayOut, dependencies=[Depends(require_admin)])
async def create_giveaway_endpoint(payload: CreateGiveawayRequest) -> GiveawayOut:
    g = await giveaway_service.create_giveaway(
        source=payload.source,
        post_url=payload.post_url,
        title=payload.title,
        settings=payload.settings.to_domain(),
        post_author_user_id=payload.post_author_user_id,
    )
    return GiveawayOut.from_domain(g)


@router.get("/giveaways", response_model=list[GiveawayOut])
async def list_giveaways_endpoint(status: str = "running", limit: int = 50) -> list[GiveawayOut]:
    """Список розыгрышей — для блока «Идущие розыгрыши» на главной странице.

    Нужен, чтобы состояние розыгрыша жило на сервере, а не во вкладке
    браузера: закрыл вкладку / открыл с другого устройства — и продолжил с
    того же места. Как и GET /giveaways/{id}, читающая ручка без ADMIN_TOKEN.
    """
    giveaways = await giveaway_service.list_giveaways(status=status, limit=limit)
    return [GiveawayOut.from_domain(g) for g in giveaways]


@router.get("/giveaways/{giveaway_id}", response_model=GiveawayOut)
async def get_giveaway_endpoint(giveaway_id: int) -> GiveawayOut:
    g = await giveaway_service.get_giveaway(giveaway_id)
    return GiveawayOut.from_domain(g)


@router.post(
    "/giveaways/{giveaway_id}/import",
    response_model=ParticipantsPreviewOut,
    dependencies=[Depends(require_admin)],
)
async def import_participants(
    giveaway_id: int,
    file: UploadFile = File(...),
    format: str = Form(...),
) -> ParticipantsPreviewOut:
    """Импорт участников (§19 ТЗ). format: csv | json | list."""
    raw = await file.read()
    parsers = {
        "csv": ImportAdapter.parse_csv,
        "json": ImportAdapter.parse_json,
        "list": ImportAdapter.parse_username_list,
    }
    parser = parsers.get(format)
    if parser is None:
        raise HTTPException(status_code=400, detail=f"Неизвестный формат импорта: {format}")

    comments = parser(raw)
    preview = await giveaway_service.load_comments(giveaway_id, comments)
    return ParticipantsPreviewOut(
        total_comments=preview.total_comments,
        unique_users=preview.unique_users,
        repeated_comments=preview.repeated_comments,
        participants_before_rules=preview.participants_before_rules,
        participants_after_rules=preview.participants_after_rules,
    )


@router.post(
    "/giveaways/{giveaway_id}/load-comments",
    response_model=ParticipantsPreviewOut,
    dependencies=[Depends(require_admin)],
)
async def load_comments_live(giveaway_id: int) -> ParticipantsPreviewOut:
    """Живые источники (Instagram/VK/Telegram) — заготовка под Этап 4, см.
    randomgiveaway/adapters/*. На Этапе 1 отвечает понятным 501, пока не
    реализовано — используйте /import."""
    g = await giveaway_service.get_giveaway(giveaway_id)

    if g.source == "instagram_tags":
        comments = await instagram_tags.compute_tagged_participants(giveaway_id)
    else:
        factory = _LIVE_ADAPTERS.get(g.source)
        if factory is None:
            raise HTTPException(
                status_code=400, detail=f"Источник «{g.source}» не поддерживает загрузку по ссылке"
            )
        adapter = factory()
        comments = await adapter.fetch_comments(g.post_url)

    preview = await giveaway_service.load_comments(giveaway_id, comments)
    return ParticipantsPreviewOut(
        total_comments=preview.total_comments,
        unique_users=preview.unique_users,
        repeated_comments=preview.repeated_comments,
        participants_before_rules=preview.participants_before_rules,
        participants_after_rules=preview.participants_after_rules,
    )


@router.post("/giveaways/{giveaway_id}/participants/process", response_model=ParticipantsPreviewOut)
async def get_participants_preview(giveaway_id: int) -> ParticipantsPreviewOut:
    """Предпросмотр участников перед стартом (§8 ТЗ) — по уже загруженным
    данным, без повторного обращения к источнику."""
    g = await giveaway_service.get_giveaway(giveaway_id)
    active_participants = await giveaway_service.get_active_participants(giveaway_id)
    all_participants_count = await giveaway_service.count_all_participants(giveaway_id)
    return ParticipantsPreviewOut(
        total_comments=g.comments_count,
        participants_before_rules=all_participants_count,
        participants_after_rules=len(active_participants),
    )


@router.get("/giveaways/{giveaway_id}/participants", response_model=list[ParticipantOut])
async def list_participants(giveaway_id: int) -> list[ParticipantOut]:
    """Список участников для фронтенда (§10.2 ТЗ: прокрутка реальных
    usernames в анимации) — выбор победителя тут ни при чём, он уже
    зафиксирован на сервере до/во время вызова /draw."""
    active = await giveaway_service.get_active_participants(giveaway_id)
    return [
        ParticipantOut(
            source_user_id=p.source_user_id,
            username=p.username,
            display_name=p.display_name,
            comment_count=p.comment_count,
        )
        for p in active
    ]


@router.post("/giveaways/{giveaway_id}/draw", response_model=DrawResultOut, dependencies=[Depends(require_admin)])
async def draw_giveaway(giveaway_id: int) -> DrawResultOut:
    pre_draw = await giveaway_service.get_giveaway(giveaway_id)
    if pre_draw.source == "telegram":
        # Подписка засчитывается на момент розыгрыша, не клика по кнопке
        # (см. README.md, «Подключение Telegram») — исключаем отписавшихся
        # прямо перед тем, как передать участников в random_engine.
        await telegram_giveaway.resync_membership_and_exclude(giveaway_id)
    g, _winners, _backups = await giveaway_service.perform_draw(giveaway_id)
    pairs = await giveaway_service.get_winners_with_participants(giveaway_id)
    winners = [_to_winner_out(w, p) for w, p in pairs if not w.is_backup]
    backups = [_to_winner_out(w, p) for w, p in pairs if w.is_backup]
    return DrawResultOut(giveaway=GiveawayOut.from_domain(g), winners=winners, backups=backups)


@router.get("/giveaways/{giveaway_id}/result", response_model=DrawResultOut)
async def get_result(giveaway_id: int) -> DrawResultOut:
    g = await giveaway_service.get_giveaway(giveaway_id)
    if g.status != "DRAWN":
        raise HTTPException(status_code=404, detail="Розыгрыш ещё не проведён")
    pairs = await giveaway_service.get_winners_with_participants(giveaway_id)
    winners = [_to_winner_out(w, p) for w, p in pairs if not w.is_backup]
    backups = [_to_winner_out(w, p) for w, p in pairs if w.is_backup]
    return DrawResultOut(giveaway=GiveawayOut.from_domain(g), winners=winners, backups=backups)


@router.get("/results/{public_id}", response_model=PublicResultOut)
async def get_public_result(public_id: str) -> PublicResultOut:
    """Публичная страница результата (§12 ТЗ) — без авторизации, без
    внутреннего numeric id, только public_id."""
    g = await giveaway_service.get_giveaway_by_public_id(public_id)
    if g.status != "DRAWN":
        raise HTTPException(status_code=404, detail="Результат ещё не готов")
    pairs = await giveaway_service.get_winners_with_participants(g.id)
    winners = [_to_winner_out(w, p) for w, p in pairs if not w.is_backup]
    backups = [_to_winner_out(w, p) for w, p in pairs if w.is_backup]
    return PublicResultOut(
        public_id=g.public_id,
        title=g.title,
        source=g.source,
        post_url=g.post_url,
        created_at=g.created_at,
        drawn_at=g.drawn_at,
        comments_count=g.comments_count,
        participants_count=g.participants_count,
        winners_count=g.winners_count,
        backup_winners_count=g.backup_winners_count,
        algorithm_version=g.algorithm_version,
        participants_hash=g.participants_hash,
        result_hash=g.result_hash,
        winners=winners,
        backups=backups,
    )


# --- Instagram OAuth: разовая привязка собственного аккаунта ekb_guide ---
# (см. services/instagram_oauth.py и README.md). Это не публичная кнопка
# "Войти через Instagram" для организаторов — вызывается один раз
# администратором, залогиненным как ekb_guide.
#
# /start защищён require_admin (нужен X-Admin-Token) — без этого кто угодно,
# наткнувшись на ссылку, мог бы авторизовать приложение своим Instagram-
# аккаунтом и подменить INSTAGRAM_ACCESS_TOKEN в .env своим токеном.
# state дополнительно защищает сам /callback от CSRF/replay — принимается
# только code, полученный в ответ на state, который мы сами сгенерировали
# в /start (см. README.md, как пройти /start из браузера при включённом
# ADMIN_TOKEN).

INSTAGRAM_SCOPES = "instagram_business_basic,instagram_business_manage_comments"

_pending_oauth_states: set[str] = set()


@router.get("/instagram/oauth/start", dependencies=[Depends(require_admin)])
async def instagram_oauth_start() -> RedirectResponse:
    if not (config.instagram_app_id and config.instagram_oauth_redirect_uri):
        raise HTTPException(
            status_code=400,
            detail="INSTAGRAM_APP_ID / INSTAGRAM_OAUTH_REDIRECT_URI не заданы в .env",
        )
    state = secrets.token_urlsafe(24)
    _pending_oauth_states.add(state)
    url = (
        "https://www.instagram.com/oauth/authorize"
        f"?client_id={config.instagram_app_id}"
        f"&redirect_uri={config.instagram_oauth_redirect_uri}"
        f"&response_type=code&scope={INSTAGRAM_SCOPES}"
        f"&state={state}"
    )
    return RedirectResponse(url)


@router.get("/instagram/oauth/callback")
async def instagram_oauth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> HTMLResponse:
    if error:
        return HTMLResponse(
            f"<h1>Instagram отказал в авторизации</h1><p>{error}: {error_description}</p>",
            status_code=400,
        )
    if not state or state not in _pending_oauth_states:
        raise HTTPException(
            status_code=400,
            detail="Неизвестный или уже использованный state — начните заново с /api/instagram/oauth/start",
        )
    _pending_oauth_states.discard(state)
    if not code:
        raise HTTPException(status_code=400, detail="Instagram не вернул code")
    if not (config.instagram_app_id and config.instagram_app_secret and config.instagram_oauth_redirect_uri):
        raise HTTPException(
            status_code=500,
            detail="INSTAGRAM_APP_ID / INSTAGRAM_APP_SECRET / INSTAGRAM_OAUTH_REDIRECT_URI не заданы в .env",
        )

    try:
        token, expires_in = await instagram_oauth.exchange_code_for_long_lived_token(
            code,
            config.instagram_app_id,
            config.instagram_app_secret,
            config.instagram_oauth_redirect_uri,
        )
    except instagram_oauth.InstagramOAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    set_env_var(ENV_PATH, "INSTAGRAM_ACCESS_TOKEN", token)
    days = expires_in // 86400
    return HTMLResponse(
        "<h1>Instagram подключён</h1>"
        f"<p>Токен сохранён в .env, действителен ещё ~{days} дней.</p>"
        "<p>Перезапустите сервис, чтобы он подхватил новый токен:<br>"
        "<code>sudo supervisorctl restart random-giveaway-api</code></p>"
        "<p>И настройте автопродление по cron — см. randomgiveaway/README.md "
        "(scripts/refresh_instagram_token.py), иначе токен молча истечёт через ~60 дней.</p>"
    )


# --- Instagram: подключение ЧУЖИХ аккаунтов для розыгрыша по отметкам ---
# (см. services/instagram_tags.py и README.md, «Розыгрыш по отметкам в
# Instagram»). В отличие от /instagram/oauth/start выше (разовая привязка
# СОБСТВЕННОГО ekb_guide, под require_admin) — эта ссылка специально
# публичная: её не администратор проходит сам, а рассылает партнёрам,
# чтобы каждый из них разово разрешил нашему приложению видеть, кто отметил
# ИХ аккаунт. Это не дыра в безопасности — партнёр явно соглашается на
# стандартном экране согласия Meta, разрешение всегда можно отозвать в
# настройках своего Instagram-аккаунта.

_pending_connect_states: set[str] = set()


@router.get("/instagram/connect/start")
async def instagram_connect_start() -> RedirectResponse:
    if not (config.instagram_app_id and config.instagram_connect_redirect_uri):
        raise HTTPException(
            status_code=400,
            detail="INSTAGRAM_APP_ID / INSTAGRAM_CONNECT_REDIRECT_URI не заданы в .env",
        )
    state = secrets.token_urlsafe(24)
    _pending_connect_states.add(state)
    url = (
        "https://www.instagram.com/oauth/authorize"
        f"?client_id={config.instagram_app_id}"
        f"&redirect_uri={config.instagram_connect_redirect_uri}"
        f"&response_type=code&scope={INSTAGRAM_SCOPES}"
        f"&state={state}"
    )
    return RedirectResponse(url)


@router.get("/instagram/connect/callback")
async def instagram_connect_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> HTMLResponse:
    if error:
        return HTMLResponse(
            f"<h1>Instagram отказал в авторизации</h1><p>{error}: {error_description}</p>",
            status_code=400,
        )
    if not state or state not in _pending_connect_states:
        raise HTTPException(
            status_code=400,
            detail="Неизвестный или уже использованный state — начните заново с /api/instagram/connect/start",
        )
    _pending_connect_states.discard(state)
    if not code:
        raise HTTPException(status_code=400, detail="Instagram не вернул code")
    if not (config.instagram_app_id and config.instagram_app_secret and config.instagram_connect_redirect_uri):
        raise HTTPException(
            status_code=500,
            detail="INSTAGRAM_APP_ID / INSTAGRAM_APP_SECRET / INSTAGRAM_CONNECT_REDIRECT_URI не заданы в .env",
        )

    try:
        token, _expires_in = await instagram_oauth.exchange_code_for_long_lived_token(
            code,
            config.instagram_app_id,
            config.instagram_app_secret,
            config.instagram_connect_redirect_uri,
        )
        profile = await instagram_oauth.fetch_profile(token)
    except instagram_oauth.InstagramOAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    await instagram_accounts.upsert_account(profile["id"], profile.get("username"), token)
    return HTMLResponse(
        f"<h1>Готово!</h1><p>Аккаунт @{profile.get('username', '')} подключён к Random.ЕКБ ГИД. "
        "Можете закрыть эту страницу.</p>"
    )


@router.get(
    "/instagram/connected-accounts",
    response_model=list[InstagramConnectedAccountOut],
    dependencies=[Depends(require_admin)],
)
async def list_instagram_connected_accounts() -> list[InstagramConnectedAccountOut]:
    accounts = await instagram_accounts.list_accounts()
    return [InstagramConnectedAccountOut.from_domain(a) for a in accounts]


# --- VK OAuth: разовая привязка пользовательского токена ---
# (см. services/vk_oauth.py и README.md). wall.getComments не работает с
# токеном сообщества (ошибка 27 "method is unavailable with group auth",
# проверено вживую) — нужен именно пользовательский токен. Это VK ID
# (id.vk.ru), OAuth 2.1 + обязательный PKCE, client_secret не участвует.
#
# /start защищён require_admin по тем же причинам, что и у Instagram —
# без этого кто угодно мог бы авторизовать сервис своим VK-аккаунтом и
# подменить VK_ACCESS_TOKEN в .env. state защищает /callback от CSRF/replay,
# а сам code_verifier (PKCE) хранится привязанным к state до обмена.

VK_SCOPES = "wall"

_vk_pending_oauth: dict[str, str] = {}  # state -> code_verifier


@router.get("/vk/oauth/start", dependencies=[Depends(require_admin)])
async def vk_oauth_start() -> RedirectResponse:
    if not (config.vk_app_id and config.vk_oauth_redirect_uri):
        raise HTTPException(
            status_code=400,
            detail="VK_APP_ID / VK_OAUTH_REDIRECT_URI не заданы в .env",
        )
    state = secrets.token_urlsafe(24)
    code_verifier, code_challenge = vk_oauth.generate_pkce_pair()
    _vk_pending_oauth[state] = code_verifier
    # Параметры обязательно url-кодируем: redirect_uri содержит "://" и "/",
    # без кодирования VK может не так распарсить строку запроса при
    # внутреннем сопоставлении redirect_uri с «Доверенным Redirect URL».
    params = urlencode(
        {
            "client_id": config.vk_app_id,
            "redirect_uri": config.vk_oauth_redirect_uri,
            "scope": VK_SCOPES,
            "response_type": "code",
            # Без этого VK может переиспользовать старое, более узкое
            # согласие пользователя (форма разрешения доступов показывается
            # только "если пользователь зашёл в сервис впервые" — см. доки
            # VK ID) и не включить в токен права, которые VK одобрил для
            # приложения только что. consent заставляет форму показаться
            # заново при каждом проходе /start.
            "prompt": "consent",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    return RedirectResponse(f"{vk_oauth.AUTHORIZE_URL}?{params}")


@router.get("/vk/oauth/callback")
async def vk_oauth_callback(
    code: str | None = None,
    state: str | None = None,
    device_id: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> HTMLResponse:
    if error:
        return HTMLResponse(
            f"<h1>VK отказал в авторизации</h1><p>{error}: {error_description}</p>",
            status_code=400,
        )
    if not state or state not in _vk_pending_oauth:
        raise HTTPException(
            status_code=400,
            detail="Неизвестный или уже использованный state — начните заново с /api/vk/oauth/start",
        )
    code_verifier = _vk_pending_oauth.pop(state)
    if not code:
        raise HTTPException(status_code=400, detail="VK не вернул code")
    if not device_id:
        raise HTTPException(status_code=400, detail="VK не вернул device_id")
    if not (config.vk_app_id and config.vk_oauth_redirect_uri):
        raise HTTPException(
            status_code=500,
            detail="VK_APP_ID / VK_OAUTH_REDIRECT_URI не заданы в .env",
        )

    try:
        token, expires_in, refresh_token = await vk_oauth.exchange_code_for_token(
            code, config.vk_app_id, config.vk_oauth_redirect_uri, code_verifier, device_id, state
        )
    except vk_oauth.VKOAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    set_env_var(ENV_PATH, "VK_ACCESS_TOKEN", token)
    set_env_var(ENV_PATH, "VK_DEVICE_ID", device_id)
    if refresh_token:
        set_env_var(ENV_PATH, "VK_REFRESH_TOKEN", refresh_token)
    lifetime_note = (
        f"действителен ещё ~{expires_in // 60} минут." if expires_in else "срок действия не указан VK."
    )
    return HTMLResponse(
        "<h1>VK подключён</h1>"
        f"<p>Токен сохранён в .env. {lifetime_note}</p>"
        "<p>Перезапустите сервис, чтобы он подхватил новый токен:<br>"
        "<code>sudo supervisorctl restart random-giveaway-api</code></p>"
        "<p>И настройте автопродление по cron — см. randomgiveaway/README.md "
        "(scripts/refresh_vk_token.py), иначе токен истечёт.</p>"
    )


# --- Telegram: публикация поста-розыгрыша + приём вебхука бота ---
# (см. services/telegram_giveaway.py и README.md, «Подключение Telegram»).
# Механика — кнопка "Участвую" + реферальные ссылки, не чтение истории
# комментариев (Bot API не даёт боту доступа к ней, только к новым
# апдейтам). /publish защищён require_admin по тем же причинам, что и
# OAuth-ручки выше. /webhook защищён секретом в заголовке
# X-Telegram-Bot-Api-Secret-Token (его Telegram присылает сам — задаётся
# один раз через services.telegram_api.set_webhook), а не require_admin,
# т.к. вызывающая сторона — сервер Telegram, а не браузер администратора.


@router.post(
    "/giveaways/{giveaway_id}/telegram/publish",
    response_model=GiveawayOut,
    dependencies=[Depends(require_admin)],
)
async def publish_telegram_giveaway(
    giveaway_id: int,
    text: str = Form(...),
    image: UploadFile | None = File(default=None),
) -> GiveawayOut:
    image_tuple = None
    if image is not None and image.filename:
        image_tuple = (await image.read(), image.filename, image.content_type or "application/octet-stream")
    g = await telegram_giveaway.publish_giveaway_post(giveaway_id, text, image_tuple)
    return GiveawayOut.from_domain(g)


@router.post("/telegram/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, bool]:
    if config.telegram_webhook_secret and x_telegram_bot_api_secret_token != config.telegram_webhook_secret:
        raise HTTPException(status_code=401, detail="Неверный секрет вебхука")
    update = await request.json()
    await telegram_giveaway.handle_update(update)
    return {"ok": True}
