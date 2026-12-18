"""Прочитанный материал и метки выдачи: что ручка прочитала для модели и с какими ограничениями это отдавать снова.

Каркас не знает, что такое чат или страница: `kind` — слово для модели, `source` — непрозрачный ключ. Ручка чтения
помечает ответ материалом (`ToolResult.reading`), модуль разговора сохраняет его снимок — следующая фраза («про меня
ничего не было?») отвечается по прочитанному, а не по памяти и не по сводке (задача 113, план §6).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Coverage:
    """Сколько прочитано из скольких: «100 из 111 сообщ.». `total` неизвестен — None. Неполнота — явная: в прочитанных
    100 нет упоминания — ещё не значит, что его нет в чате.

    В ответе человеку покрытие называется, только когда прочитано не всё. `report_whole` — ручка просит называть и
    полное прочтение: для выборки, где «147 из 147» — подтверждение, а не шум (переписка; страница — нет)."""

    taken: int
    unit: str
    total: int | None = None
    report_whole: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Coverage:
        return cls(data["taken"], data["unit"], data.get("total"), bool(data.get("report_whole", False)))

    @property
    def complete(self) -> bool:
        return self.total is not None and self.taken >= self.total

    def words(self) -> str:
        """«100 из 111 сообщ.» — для карточки и ответа ручки."""
        return f"{self.taken} из {self.total} {self.unit}" if self.total is not None and not self.complete else f"{self.taken} {self.unit}"

    def to_dict(self) -> dict[str, object]:
        return {
            "taken": self.taken, "unit": self.unit,
            **({"total": self.total} if self.total is not None else {}),
            **({"report_whole": True} if self.report_whole else {}),
        }


@dataclass(frozen=True, slots=True)
class Material:
    """Ответ ручки — прочитанный материал. `kind` — вид словом («чат», «страница», «файл», «письмо», «вывод»);
    `source` — ключ источника, каркас его только сравнивает и никому не показывает; `foreign` — источники чужого
    текста в этой выдаче (те же, что ручка отметила `ForeignText.read_from`)."""

    kind: str
    source: str
    coverage: Coverage
    foreign: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResultLabels:
    """Ограничения этой выдачи — у ручки, которая отдаёт сохранённое (`read_context`): переписка, файлы с машины,
    чужой текст. Только усиливают статические `Tool.private` и `Tool.local`; проверяет их диспетчер до того, как ответ
    уйдёт модели (`RiskPolicy.release`)."""

    private: bool = False
    local: bool = False
    foreign: tuple[str, ...] = ()

    @property
    def guarded(self) -> bool:
        """Нужна ли проверка доверия к модели: личное или файлы с машины."""
        return self.private or self.local
