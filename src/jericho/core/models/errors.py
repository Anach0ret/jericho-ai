"""Безопасные публичные ошибки отдельного вопроса модели."""


class ModelCallError(Exception):
    """`code` различает настройку, недоступность, срок, сбой и неподходящий ответ."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
