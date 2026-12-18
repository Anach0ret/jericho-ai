"""Настройки бэкенда «совместимый с OpenAI» — раздел `openai_api`."""

from __future__ import annotations

from pydantic import Field

from jericho.backends.tool_loop.settings import ApiModelSettings


class OpenAiSettings(ApiModelSettings):
    """Любой адрес с протоколом OpenAI: сам OpenAI, OpenRouter, Ollama на этой машине.

    Проект объявляет раздел у себя: `openai_api: OpenAiSettings = OpenAiSettings(base_url=..., model=...)`.
    Пустая модель — поручение отвечает сбоем; пустое имя переменной с ключом — ключ не нужен (Ollama).
    """

    base_url: str = "http://localhost:11434/v1"      # по умолчанию — Ollama на этой машине
    # Запасные модели того же адреса: основная не дала ответа — «лимит исчерпан» (HTTP 429), «перегружена» (HTTP 5xx),
    # нет связи или молчит дольше `model_wait` — ход повторяется на следующей, пользователь видит строку об этом.
    # Нужны бесплатным уровням (Gemini, OpenRouter): одна фраза — это несколько запросов, по одному на ход.
    fallback_models: tuple[str, ...] = ()
    # Секунд ждать ход модели, у которой есть запасная (с 0.83.0). Обычный ход Gemini Flash — 5–20 с (журнал сервера,
    # 679 ходов: 90-й процентиль 13 с). Последняя модель списка ждёт весь остаток срока фразы.
    model_wait: float = Field(default=30.0, gt=0)
