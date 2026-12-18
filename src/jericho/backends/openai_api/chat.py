"""Разговор с моделью через Chat Completions API — протокол OpenAI, который понимают многие адреса."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from typing import cast

import openai
from openai.types.chat import ChatCompletion, ChatCompletionFunctionToolParam, ChatCompletionMessageParam

from jericho.backends.tool_loop.entities import CallAnswer, ModelTurn, ToolCall, ToolSpec, Usage
from jericho.backends.tool_loop.key import EnvironmentKey
from jericho.core.agent.entities import ModelSwitch, SwitchReason
from jericho.core.agent.protocols import AgentBackendError, ModelTimeout, ModelUnavailable

logger = logging.getLogger(__name__)


def parse_arguments(raw: str | None) -> tuple[Mapping[str, object], str]:
    """Параметры приходят строкой JSON. Не JSON-объект — не «пустые параметры», а ошибка: `{}` для `confirm()`
    и для ручки без обязательных полей — законный вызов, и сломанный протокол выполнил бы действие (ревью R09)."""
    if raw is None or not raw.strip():
        return {}, ""          # параметров нет вовсе — так модель вызывает ручку без параметров
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}, "arguments are not valid JSON"
    if not isinstance(parsed, dict):
        return {}, "arguments must be a JSON object"
    return parsed, ""


class OpenAiChat:
    """История сообщений в формате Chat Completions. Модель не дала ответа — разговор продолжает следующая из списка.

    «Не дала ответа» — лимит (429), перегрузка (5xx), нет связи или молчание дольше `wait` секунд. Модель, у
    которой есть запасная, ждём не дольше `wait` и без повторов SDK: повтор — это следующая модель. Последняя
    получает весь остаток срока и повторы SDK, как единственная (18.12.2026: Gemini Flash три дня молчала без
    ошибки и съедала весь срок фразы — до работавшей Flash Lite очередь не доходила).
    """

    # Порядок важен: таймаут — подкласс ошибки соединения.
    _REASONS: tuple[tuple[type[openai.OpenAIError], SwitchReason], ...] = (
        (openai.RateLimitError, SwitchReason.LIMIT),
        (openai.InternalServerError, SwitchReason.OVERLOADED),
        (openai.APITimeoutError, SwitchReason.NO_ANSWER),
        (openai.APIConnectionError, SwitchReason.NO_CONNECTION),
    )

    def __init__(
        self, client: openai.OpenAI, models: Sequence[str], max_tokens: int, system_prompt: str, phrase: str, tools: Sequence[ToolSpec],
        wait: float = 30.0,
    ) -> None:
        self._client = client
        self._models = list(models)      # первая — та, что отвечает сейчас
        self._max_tokens = max_tokens
        self._wait = wait
        self._tools: list[ChatCompletionFunctionToolParam] = [
            {"type": "function", "function": {"name": spec.name, "description": spec.description, "parameters": dict(spec.schema)}}
            for spec in tools
        ]
        self._messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": phrase},
        ]

    def turn(self, timeout: float) -> ModelTurn:
        response, switches = self._create(timeout)
        if not response.choices:
            raise AgentBackendError("OpenAI-compatible API: answer without choices")
        message = response.choices[0].message
        self._messages.append(cast(ChatCompletionMessageParam, message.model_dump(exclude_none=True)))
        calls = tuple(
            ToolCall(call.id, call.function.name, *parse_arguments(call.function.arguments))
            for call in message.tool_calls or ()
            if call.type == "function"
        )
        usage = response.usage
        cached = (usage.prompt_tokens_details.cached_tokens or 0) if usage and usage.prompt_tokens_details else 0
        counted = Usage(usage.prompt_tokens, usage.completion_tokens, cached) if usage else Usage()
        return ModelTurn(calls, message.content or "", counted, switches)

    def _create(self, timeout: float) -> tuple[ChatCompletion, tuple[ModelSwitch, ...]]:
        """Следующая модель получает то, что осталось от `timeout`, а не весь заново (ревью 02.11.2026, сводка №9)."""
        until = time.monotonic() + timeout
        switches: list[ModelSwitch] = []
        while True:
            left = until - time.monotonic()
            if left <= 0:
                raise ModelTimeout(f"OpenAI-compatible API: no time left to ask {self._models[0]}")
            try:
                return self._request(left), tuple(switches)
            except ModelUnavailable as failure:
                if len(self._models) == 1:
                    raise
                switches.append(self._switch(failure))

    def _request(self, left: float) -> ChatCompletion:
        """Один запрос к текущей модели. Сбой — исключением с причиной: `ModelUnavailable` можно отдать запасной."""
        spare = len(self._models) > 1
        wait = min(left, self._wait) if spare else left
        client = self._client.with_options(max_retries=0) if spare else self._client
        try:
            return client.chat.completions.create(
                model=self._models[0],
                max_tokens=self._max_tokens,
                messages=self._messages,
                tools=self._tools,
                tool_choice="required",                # ход — всегда вызов ручки; итог — вызов reply
                timeout=wait,
            )
        except openai.OpenAIError as error:
            raise self._failure(error, wait, last=not spare) from error

    def _failure(self, error: openai.OpenAIError, wait: float, last: bool) -> AgentBackendError:
        """Лимит, перегрузка, связь, молчание — у другой модели того же адреса свои лимит и нагрузка. Прочее
        (неверный запрос, ключ) повторилось бы и у неё: это сбой, а не повод переключаться."""
        model = self._models[0]
        reason = next((reason for kind, reason in self._REASONS if isinstance(error, kind)), None)
        if reason is None:
            return AgentBackendError(f"OpenAI-compatible API: {error}")
        if reason is SwitchReason.NO_ANSWER and last:      # последняя ждала весь остаток: вышел срок фразы
            return ModelTimeout(f"OpenAI-compatible API: {model} did not answer in the {wait:.0f} s left")
        seconds = wait if reason is SwitchReason.NO_ANSWER else 0.0
        return ModelUnavailable(f"OpenAI-compatible API: {reason} of {model}: {error}", reason, seconds)

    def _switch(self, failure: ModelUnavailable) -> ModelSwitch:
        switch = ModelSwitch(self._models[0], self._models[1], failure.reason, failure.seconds)
        logger.warning("model_switched", extra={"data": {**switch.to_dict(), "error": str(failure)[:300]}})
        self._models.pop(0)
        return switch

    def answer(self, answers: Sequence[CallAnswer]) -> None:
        for answer in answers:
            # В ответе на вызов по протоколу OpenAI картинок нет — модель узнаёт, что их не видела, и не выдумывает.
            content = {**answer.content, "images_not_shown": len(answer.images)} if answer.images else answer.content
            self._messages.append({"role": "tool", "tool_call_id": answer.call_id, "content": json.dumps(content, ensure_ascii=False)})

    def remind(self, text: str) -> None:
        self._messages.append({"role": "user", "content": text})


class OpenAiModel:
    """Модель по адресу с протоколом OpenAI. Клиент создаётся при первом поручении."""

    NO_KEY = "not-needed"     # SDK требует ключ всегда; адресу без ключа (Ollama) всё равно, что в нём

    def __init__(
        self, base_url: str, model: str, max_tokens: int, key: EnvironmentKey,
        client: Callable[[str], openai.OpenAI] | None = None, fallback: Sequence[str] = (),
        *, max_retries: int = 2, wait: float = 30.0,
    ) -> None:
        self._base_url = base_url
        self._model = model
        self._fallback = tuple(fallback)
        self._wait = wait
        self._max_tokens = max_tokens
        self._key = key
        self._make_client = client or (lambda api_key: openai.OpenAI(base_url=self._base_url, api_key=api_key, max_retries=max_retries))
        self._client: openai.OpenAI | None = None

    @property
    def name(self) -> str:
        return self._model

    def chat(self, system_prompt: str, phrase: str, tools: Sequence[ToolSpec]) -> OpenAiChat:
        if not self._model:
            raise AgentBackendError("openai_api.model is not set: name the model in the settings")
        if self._client is None:
            self._client = self._make_client(self._key.value() or self.NO_KEY)
        return OpenAiChat(self._client, (self._model, *self._fallback), self._max_tokens, system_prompt, phrase, tools, self._wait)
