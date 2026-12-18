"""Разговор с моделью: что ей отправляем и что получаем обратно."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum


class ReplyStatus(StrEnum):
    DONE = "done"            # сделано
    CLARIFY = "clarify"      # нужен ответ пользователя
    REFUSED = "refused"      # не будет сделано, с причиной
    IGNORED = "ignored"      # фраза — не команда
    FAILED = "failed"        # сбой самого Jericho: модель недоступна или ответила не по форме
    STOPPED = "stopped"      # остановлено пользователем (`stop`); модель такого статуса не даёт


@dataclass(frozen=True, slots=True)
class AgentReply:
    """Итог поручения: строка, которую видно сразу, и, если форма ответа его предусматривает, подробный текст."""

    status: ReplyStatus
    message: str = ""
    body: str = ""       # подробности — у формы «отчёт»; у короткой формы пусто
    private: bool = False    # в ответе может быть пересказ личной переписки: показать — да, хранить — нет
    options: tuple[str, ...] = ()   # варианты ответа на вопрос (clarify): кнопки в уведомлении и в окне
    coverage: str = ""   # служебное покрытие чтения, задаётся кодом; выводится после окончательного оформления вопроса
    errand: str = ""     # короткое имя поручения, которое предложила модель (с 0.74.0): имя новой задачи модуля `errands`
    switched: str = ""   # служебная строка кода (с 0.83.0): ответила запасная модель — какая, вместо какой и почему


class SwitchReason(StrEnum):
    """Почему модель не дала ответа и ход взяла запасная (с 0.83.0)."""

    LIMIT = "limit"                  # исчерпан лимит (HTTP 429, лимит подписки)
    OVERLOADED = "overloaded"        # перегрузка или сбой на стороне API (5xx, 529)
    UNAVAILABLE = "unavailable"      # недоступна, подробнее бэкенд не знает (лимит или перегрузка у CLI)
    NO_CONNECTION = "no_connection"  # не удалось связаться: сеть, DNS, обрыв соединения
    NO_ANSWER = "no_answer"          # связь есть, но ответа нет дольше своей доли срока (`openai_api.model_wait`)


@dataclass(frozen=True, slots=True)
class ModelSwitch:
    """Ход перешёл от модели (или бэкенда) к запасной. `seconds` — сколько ждали ответа при `NO_ANSWER`."""

    model: str
    next: str
    reason: SwitchReason
    seconds: float = 0.0

    def to_dict(self) -> dict[str, object]:
        """Для журнала: без пустого `seconds`."""
        return {"model": self.model, "next": self.next, "reason": str(self.reason), **({"seconds": round(self.seconds, 1)} if self.seconds else {})}


@dataclass(frozen=True, slots=True)
class BackendAnswer:
    """Что вернул бэкенд модели: разобранный ответ и служебные сведения (время, число ходов, цена)."""

    structured: Mapping[str, object] | None
    meta: Mapping[str, object] = field(default_factory=dict)
    switches: tuple[ModelSwitch, ...] = ()    # переходы к запасным моделям и бэкендам по ходу поручения, по порядку
