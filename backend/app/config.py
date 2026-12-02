"""Загрузка конфигурации: секреты из окружения (.env), остальное — из config.yaml.

Единая точка доступа к настройкам. Секреты (API-ключ, хэш пароля, SECRET_KEY)
приходят ТОЛЬКО из переменных окружения и никогда не попадают в config.yaml,
логи или ответы пользователю.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

# Корень backend/ (эта папка -> app/ -> backend/).
BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Секретные/окруженческие настройки из .env."""

    model_config = SettingsConfigDict(
        env_file=os.getenv("ENV_FILE", str(BACKEND_DIR.parent / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # DeepSeek
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"

    # Доп. LLM-провайдеры (OpenAI-совместимые). Пусто — провайдер выключен.
    openai_api_key: str = ""
    openrouter_api_key: str = ""

    # Генерация изображений (fal.ai).
    fal_key: str = ""

    # Наставник: доставка напоминаний в Telegram (раздел 30 ТЗ).
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # GitHub (Фаза 2) — fine-grained PAT с минимальными правами.
    github_token: str = ""

    # Браузер (Фаза 3): путь к chromium, если не находится автоматически.
    browser_executable_path: str = ""

    # Auth
    admin_user: str = "admin"
    admin_password_hash: str = ""
    secret_key: str = ""
    session_max_age: int = 43200
    cookie_secure: bool = True
    # Адреса, с которых приложению разрешено обращаться к API другого сервера
    # (установлено с VPS — работаем с локальным запуском, и наоборот).
    # Через запятую: CORS_ORIGINS="https://ai.svistoff.ru,http://localhost:8770"
    cors_origins: str = ""

    # Пути
    database_url: str = "sqlite:///./data/agent.db"
    config_path: str = "./config.yaml"
    workspace_tmp: str = "./data/tmp"


class ProjectConfig(BaseModel):
    name: str
    path: str


class LLMConfig(BaseModel):
    provider: str = "deepseek"
    model: str = "deepseek-flash"
    # Модели, доступные для переключения в UI (раздел 43 ТЗ). Legacy — список id DeepSeek.
    available_models: list[str] = ["deepseek-flash", "deepseek-v4-pro"]
    # Каталог моделей с провайдерами (переопределяет встроенный). Пусто — встроенный.
    models: list[dict] = []
    temperature: float = 0.2
    max_tokens: int = 4096
    # request_timeout — таймаут ожидания данных от модели (между чанками), сек.
    # На большом контексте и включённом thinking первый токен может идти долго.
    request_timeout: int = 120
    # connect_timeout — таймаут установки соединения, сек (короткий: мёртвую сеть
    # видно быстро).
    connect_timeout: int = 15
    # Сколько раз повторить запрос при обрыве/таймауте, если модель ещё ничего
    # не ответила (0 — не повторять).
    retries: int = 2
    # Запасная модель на пиковые часы DeepSeek: там цена удваивается, а
    # OpenRouter в это время дешевле. Пусто — переключения нет.
    # Пример: "z-ai/glm-5.3-flash".
    peak_fallback: str = ""
    # Выключатель автопереключения (ручной выбор модели в UI важнее).
    peak_fallback_enabled: bool = True


class ImageConfig(BaseModel):
    provider: str = "fal"
    model: str = "fal-ai/flux/schnell"   # быстрая/дешёвая модель генерации
    base_url: str = "https://fal.run"


class WebConfig(BaseModel):
    """Поиск в интернете и чтение страниц (DeepSeek Search & Fetch API)."""

    enabled: bool = True
    base_url: str = "https://api.deepseek.com"
    # Таймаут одного запроса, сек.
    timeout: int = 40
    # Сколько результатов возвращать, если модель не указала count (1..max_count).
    default_count: int = 8
    max_count: int = 50
    # Максимум символов текста страницы в ответе модели (защита контекста).
    max_content_chars: int = 20000
    # Цена за 1000 успешных запросов, USD (для учёта; см. прайс DeepSeek).
    price_per_1k: float = 0.75


class MentorConfig(BaseModel):
    # Наставник-планировщик: ежедневные советы в Telegram (раздел 30 ТЗ).
    enabled: bool = True
    # Смещение часового пояса пользователя от UTC (часы). Время напоминаний
    # задаётся в этом поясе. МСК = 3, Екатеринбург = 5.
    tz_offset_hours: int = 3
    # Утренний план дня по личным задачам и вечерний итог (локальное время).
    plan_time: str = "08:30"
    evening_time: str = "20:00"


class PricingConfig(BaseModel):
    currency: str = "USD"
    # Тарифы за 1M токенов по моделям (off-peak). Пиковые часы удваиваются.
    models: dict[str, dict[str, float]] = {}
    default: dict[str, float] = {"input": 0.15, "input_cache_hit": 0.003, "output": 0.60}
    peak_multiplier: float = 2.0
    # Пиковые окна в часах UTC (пн–пт).
    peak_windows_utc: list[list[int]] = [[1, 4], [6, 10]]


class AgentConfig(BaseModel):
    max_iterations: int = 50
    terminal_timeout_default: int = 60
    terminal_timeout_max: int = 300
    max_read_bytes: int = 200000
    max_search_results: int = 100
    # Дневной лимит расходов на модель, USD. 0 — без лимита. При превышении
    # агент требует подтверждения на каждый следующий шаг: защита от того,
    # чтобы длинная задача выжгла баланс за ночь.
    daily_spend_limit: float = 0.0


class BrowserConfig(BaseModel):
    # Браузер-агент (Фаза 3). Playwright ставится отдельно на VPS.
    enabled: bool = True
    headless: bool = True
    nav_timeout_ms: int = 30000
    action_timeout_ms: int = 15000
    # Слова, при которых клик/ввод требуют подтверждения пользователя.
    dangerous_keywords: list[str] = [
        "удалить", "удаление", "delete", "оплатить", "оплата", "pay", "checkout",
        "опубликовать", "publish", "отправить", "send", "подтвердить оплату",
        "remove", "deactivate", "деактивировать", "сбросить", "reset",
    ]


class UploadConfig(BaseModel):
    # Загрузка файлов в чат (раздел 17 ТЗ).
    max_file_bytes: int = 5_000_000         # максимум на файл
    max_inline_per_file: int = 50_000       # сколько текста файла отдать модели
    max_inline_total: int = 150_000         # суммарный лимит на сообщение
    max_files: int = 10


class TerminalPolicy(BaseModel):
    blocked: list[str] = []
    confirm: list[str] = []


class AppConfig(BaseModel):
    """Несекретная конфигурация из config.yaml."""

    llm: LLMConfig = LLMConfig()
    pricing: PricingConfig = PricingConfig()
    agent: AgentConfig = AgentConfig()
    uploads: UploadConfig = UploadConfig()
    browser: BrowserConfig = BrowserConfig()
    image: ImageConfig = ImageConfig()
    web: WebConfig = WebConfig()
    mentor: MentorConfig = MentorConfig()
    projects: list[ProjectConfig] = []
    # Родительская папка, внутри которой агент может создавать новые проекты
    # (кнопка «+ Новый проект»). None — создание новых проектов отключено.
    workspace: str | None = None
    # Корневые папки, которые можно просматривать в UI при добавлении проекта
    # («обзор папок»). Пусто — берутся родители существующих проектов + workspace.
    browse_roots: list[str] = []
    secret_patterns: list[str] = []
    terminal_policy: TerminalPolicy = TerminalPolicy()


def _resolve_path(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else (BACKEND_DIR / path)


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_app_config() -> AppConfig:
    settings = get_settings()
    cfg_path = _resolve_path(settings.config_path)
    # Рабочий config.yaml (в git не хранится) имеет приоритет; при его отсутствии
    # используем config.example.yaml (шаблон в репозитории, для dev/тестов).
    if not cfg_path.exists():
        example = _resolve_path("config.example.yaml")
        if example.exists():
            cfg_path = example
    data: dict[str, Any] = {}
    if cfg_path.exists():
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    config = AppConfig(**data)

    # Переменная окружения DEEPSEEK_MODEL переопределяет модель из yaml,
    # чтобы модель не была захардкожена в нескольких местах.
    if settings.deepseek_model:
        config.llm.model = settings.deepseek_model
    return config


def get_project_map() -> dict[str, Path]:
    """name -> абсолютный, нормализованный root проекта."""
    result: dict[str, Path] = {}
    for proj in get_app_config().projects:
        result[proj.name] = Path(proj.path).resolve()
    return result
