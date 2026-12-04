"""Подмена долгой работы для пробы АС0: собранный заранее процесс ждёт задание на stdin.

Задание — строка `task <имя> <шагов>`; дальше по stdin приходят уточнения `clarify <текст>`. Каждый шаг — пауза
вместо модели и сайтов. События — JSON-строками в stdout с `time.monotonic()`: на Linux часы общие для процессов.
"""

from __future__ import annotations

import json
import sys
import threading
import time

STEP = 0.05     # секунд на шаг работы


def emit(event: str, **data: object) -> None:
    print(json.dumps({"event": event, "at": time.monotonic(), **data}, ensure_ascii=False), flush=True)


def listen_for_clarifications() -> None:
    """Уточнения доходят посреди работы: их читает отдельный поток, работа не останавливается."""
    for line in sys.stdin:
        command, _, text = line.strip().partition(" ")
        if command == "clarify":
            emit("clarified", text=text)


def main() -> None:
    emit("ready")
    _, name, steps = sys.stdin.readline().split()
    emit("started", task=name)
    threading.Thread(target=listen_for_clarifications, daemon=True).start()
    for _ in range(int(steps)):
        time.sleep(STEP)
    emit("done", task=name)


if __name__ == "__main__":
    main()
