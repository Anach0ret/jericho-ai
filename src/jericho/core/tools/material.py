"""Прочитанный материал и метки выдачи: что ручка прочитала для модели и с какими ограничениями это отдавать снова.

Каркас не знает, что такое чат или страница: `kind` — слово для модели, `source` — непрозрачный ключ. Ручка чтения
помечает ответ материалом (`ToolResult.reading`), модуль разговора сохраняет его снимок — следующая фраза («про меня
ничего не было?») отвечается по прочитанному, а не по памяти и не по сводке (задача 113, план §6).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Coverage:
    """Сколько прочитано из скольких: «100 из 111 сообщ.». `total` неизвестен — None. Неполнота — явная: в прочитанных
    100 нет упоминания — ещё не значит, что его нет в чате."""

    taken: int
    unit: str
    total: int | None = None

    @property
    def complete(self) -> bool:
        return self.total is not None and self.taken >= self.total

    def words(self) -> str:
        """«100 из 111 сообщ.» — для карточки и ответа ручки."""
        return f"{self.taken} из {self.total} {self.unit}" if self.total is not None and not self.complete else f"{self.taken} {self.unit}"

    def to_dict(self) -> dict[str, object]:
        return {"taken": self.taken, "unit": self.unit, **({"total": self.total} if self.total is not None else {})}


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
