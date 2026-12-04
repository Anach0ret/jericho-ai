"""`<проект> errands` — задачи пользователя: имя, состояние, цель (минимум 107: карточки)."""

from __future__ import annotations

import argparse

from jericho.modules.errands.protocols import ErrandStore


class ErrandsCommand:
    name = "errands"
    help = "задачи: что идёт, что ждёт ответа, что на паузе и что недавно закончилось"

    def __init__(self, store: ErrandStore, user: str) -> None:
        self._store = store
        self._user = user

    def configure(self, parser: argparse.ArgumentParser) -> None:
        pass

    def run(self, args: argparse.Namespace) -> None:
        errands = [*self._store.active(self._user), *self._store.recent_done(self._user)]
        if not errands:
            print("Задач нет.")
        for errand in errands:
            print(f"{errand.name} · {errand.state.value} · ред. {errand.revision} · {errand.goal}")
