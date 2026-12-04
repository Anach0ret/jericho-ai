"""Сквозная проба АС0 (план 103 §17): задуманный путь асинхронного Jericho — на подменах, без модели и сайтов.

Что проверяется на этой машине настоящими механизмами — файловым замком, процессами и локальным сокетом:
- голосовой замок держится только на запись, распознавание и передачу фразы координатору, а не до конца работы;
- координатор — отдельный от голоса процесс-приёмник (здесь — поток), голос стучится к нему по Unix-сокету
  с ключом (`multiprocessing.connection`): как будет у `home voice`, который каждый раз запускается заново;
- долгие работы идут в собранных заранее процессах (Р3), их не больше `WORKERS`;
- управляющие фразы («уточни A», «стоп A») не ждут очереди работ и доходят до A, пока A идёт; B их не замечает.

Адрес задачи в фразе — явный («A», «B»): адресация естественной речи — АС1, здесь проверяется путь, а не она.
Запуск вручную с замерами: `uv run python -m tests.integration.async_probe.probe`.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from pathlib import Path

from jericho.core.services.adapters.file_lock import FileLock
from jericho.core.services.process_tree import ProcessTree

WORKER = Path(__file__).with_name("worker.py")


class Worker:
    """Собранный заранее процесс-исполнитель: его события копятся в `events` по мере прихода."""

    def __init__(self) -> None:
        self._process = subprocess.Popen(
            [sys.executable, "-I", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True
        )
        self.events: list[dict[str, object]] = []
        self.exited_at: float | None = None
        self._changed = threading.Condition()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def start(self, task: str, steps: int) -> None:
        self.wait_for("ready")
        self._send(f"task {task} {steps}")

    def clarify(self, text: str) -> None:
        self._send(f"clarify {text}")

    def stop(self) -> None:
        """«Стоп» гасит только эту работу — дерево её процесса, как `home stop` гасит держателя фразы сейчас."""
        ProcessTree.stop(self._process)

    def wait_for(self, event: str, timeout: float = 10.0) -> dict[str, object]:
        with self._changed:
            if not self._changed.wait_for(lambda: self._find(event) is not None or self.exited_at is not None, timeout):
                raise TimeoutError(f"воркер не прислал «{event}» за {timeout} с")
            found = self._find(event)
        if found is None:
            raise RuntimeError(f"воркер вышел, не прислав «{event}»: {self.events}")
        return found

    def wait_exit(self, timeout: float = 10.0) -> float:
        with self._changed:
            if not self._changed.wait_for(lambda: self.exited_at is not None, timeout):
                raise TimeoutError(f"воркер не вышел за {timeout} с")
        assert self.exited_at is not None
        return self.exited_at

    def close(self) -> None:
        """Процесс остановлен, его вывод дочитан: после пробы не остаётся ни процессов, ни потоков."""
        if self._process.poll() is None:
            ProcessTree.stop(self._process)
        self._reader.join(timeout=5)

    def _send(self, line: str) -> None:
        assert self._process.stdin is not None
        self._process.stdin.write(f"{line}\n")
        self._process.stdin.flush()

    def _find(self, event: str) -> dict[str, object] | None:
        return next((item for item in self.events if item["event"] == event), None)

    def _read(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            with self._changed:
                self.events.append(json.loads(line))
                self._changed.notify_all()
        self._process.wait()
        with self._changed:
            self.exited_at = time.monotonic()
            self._changed.notify_all()


class Coordinator:
    """Принимает фразы по сокету; работу — свободному воркеру, управление — сразу адресату, мимо очереди работ."""

    WORKERS = 2

    def __init__(self, address: Path, key: bytes, steps: dict[str, int]) -> None:
        self._address, self._key = address, key
        self._steps = steps                     # сколько шагов у работы каждой задачи
        self.tasks: dict[str, Worker] = {}
        self.admitted: list[tuple[str, float]] = []
        self._closing = False
        # Всё созданное закрывается и тогда, когда сборка сорвалась посредине: не запустился второй воркер (ревью №4).
        with ExitStack() as made:
            self._listener = Listener(str(address), family="AF_UNIX", authkey=key)
            made.callback(self._listener.close)
            self._ready = [self._spawn(made) for _ in range(self.WORKERS)]
            self._server = threading.Thread(target=self._serve, daemon=True)
            self._server.start()
            made.callback(self._stop_serving)
            self._made = made.pop_all()

    def close(self) -> None:
        """Поток приёма выходит, приёмник закрыт, воркеры — и свободные, и занятые задачами — остановлены."""
        self._made.close()

    @staticmethod
    def _spawn(made: ExitStack) -> Worker:
        worker = Worker()
        made.callback(worker.close)
        return worker

    def _stop_serving(self) -> None:
        """`accept` не просыпается от закрытия сокета в другом потоке — будим его последним подключением.
        Будим только живой поток: иначе подключение ждало бы ответа на проверку ключа вечно (повтор ревью №6)."""
        self._closing = True
        if self._server.is_alive():
            with Client(str(self._address), family="AF_UNIX", authkey=self._key):
                pass
        self._server.join(timeout=5)

    def _serve(self) -> None:
        """Сбой одного подключения — отключился до фразы, не тот ключ — не останавливает приём. Выход — только по
        принятому «будильнику» закрытия: проверка флага до `accept` оставила бы будильник ждать вечно (зависание на
        полном прогоне 22.11.2026 — та же болезнь, что в повторе ревью №6)."""
        while self._receive():
            pass

    def _receive(self) -> bool:
        """Принять одно подключение; False — это был будильник закрытия."""
        try:
            with self._listener.accept() as connection:
                if self._closing:
                    return False
                phrase = connection.recv()
                self.admitted.append((phrase, time.monotonic()))
                connection.send(self._admit(phrase))
        except (EOFError, OSError, AuthenticationError):
            return not self._closing
        return True

    def _admit(self, phrase: str) -> str:
        verb, task, *rest = phrase.split()
        if verb == "начни":
            return self._begin(task)
        worker = self.tasks.get(task)
        if worker is None:
            return f"нет задачи {task}"
        if verb == "уточни":
            worker.clarify(" ".join(rest))
        elif verb == "стоп":
            threading.Thread(target=worker.stop, daemon=True).start()     # приём не ждёт, пока процесс выйдет
        return "принято"

    def _begin(self, task: str) -> str:
        if not self._ready:
            return "занято: все исполнители работают"
        worker = self._ready.pop()
        worker.start(task, self._steps[task])
        self.tasks[task] = worker
        return "принято"


class ScriptedMicrophone:
    """Подмена записи и распознавания: каждая «запись» длится `RECORDING` секунд и даёт следующую фразу."""

    RECORDING = 0.2

    def __init__(self, phrases: Sequence[str]) -> None:
        self._phrases = iter(phrases)

    def listen(self) -> str:
        time.sleep(self.RECORDING)
        return next(self._phrases)


class VoiceAdmission:
    """Одно нажатие «слушай»: под голосовым замком — запись, распознавание и передача, не больше."""

    def __init__(self, lock: FileLock, microphone: ScriptedMicrophone, address: Path, key: bytes) -> None:
        self._lock = lock
        self._microphone = microphone
        self._address = address
        self._key = key

    def press(self) -> Press:
        pressed = time.monotonic()
        if not self._lock.acquire():
            return Press(pressed, accepted=False)
        try:
            phrase = self._microphone.listen()
            with Client(str(self._address), family="AF_UNIX", authkey=self._key) as connection:
                connection.send(phrase)
                answer = connection.recv()
        finally:
            self._lock.release()
        return Press(pressed, accepted=True, phrase=phrase, answer=answer, released=time.monotonic())


@dataclass(frozen=True, slots=True)
class Press:
    pressed: float
    accepted: bool
    phrase: str = ""
    answer: str = ""
    released: float = 0.0


@dataclass(slots=True)
class Result:
    """Итог пробы: нажатия, события воркеров и замеры в секундах."""

    presses: list[Press] = field(default_factory=list)
    a_events: list[dict[str, object]] = field(default_factory=list)
    b_events: list[dict[str, object]] = field(default_factory=list)
    measures: dict[str, float] = field(default_factory=dict)
    facts: dict[str, bool] = field(default_factory=dict)


@contextmanager
def coordinator(folder: Path, steps: dict[str, int]) -> Iterator[tuple[Coordinator, Path, bytes]]:
    address, key = folder / "coordinator.sock", secrets.token_bytes(32)
    running = Coordinator(address, key, steps)
    try:
        yield running, address, key
    finally:
        running.close()


def run(folder: Path, a_steps: int = 80, b_steps: int = 30) -> Result:
    """A — долгая (по умолчанию 4 с), B — короче (1,5 с). Сценарий: начни A → начни B → уточни A → стоп A."""
    phrases = ["начни A", "начни B", "уточни A не 10, а 15 минут", "стоп A"]
    lock = FileLock(folder / "listen.lock")
    result = Result()
    with coordinator(folder, {"A": a_steps, "B": b_steps}) as (hub, address, key):
        voice = VoiceAdmission(lock, ScriptedMicrophone(phrases), address, key)
        result.presses.append(voice.press())
        a_started = hub.tasks["A"].wait_for("started")
        lock_free_during_a = _lock_is_free(folder / "listen.lock")
        result.presses.extend(voice.press() for _ in phrases[1:3])
        a = hub.tasks["A"]
        clarified = a.wait_for("clarified")
        result.presses.append(voice.press())
        a_exit = a.wait_exit()
        b = hub.tasks["B"]
        b_done = b.wait_for("done")
        result.a_events, result.b_events = list(a.events), list(b.events)
        b_started = b.wait_for("started")
        press = result.presses
        result.measures = {
            "голос: нажатие → фраза принята (запись 0,2 с)": press[1].released - press[1].pressed,
            "B: нажатие → работа началась": _at(b_started) - press[1].pressed,
            "A: уточнение принято → дошло до работы": _at(clarified) - _admitted(hub, phrases[2]),
            "A: «стоп» принят → процесс вышел": a_exit - _admitted(hub, phrases[3]),
        }
        result.facts = {
            "голосовой замок свободен во время A": lock_free_during_a,
            "A шла, когда начали B": _at(a_started) < _at(b_started) < a_exit,
            "B закончила после остановки A": _at(b_done) > a_exit,
        }
    return result


def _lock_is_free(path: Path) -> bool:
    """Пока A работает, второй процесс берёт голосовой замок сразу — значит, «слушай» не откажут."""
    other = FileLock(path)
    taken = other.acquire()
    other.release()
    return taken


def _at(event: dict[str, object]) -> float:
    at = event["at"]
    assert isinstance(at, float)
    return at


def _admitted(hub: Coordinator, phrase: str) -> float:
    return next(at for said, at in hub.admitted if said == phrase)


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        outcome = run(Path(folder))
    for press in outcome.presses:
        print(f"«{press.phrase}» → {press.answer}")
    for name, seconds in outcome.measures.items():
        print(f"{name}: {seconds * 1000:.0f} мс")
    for name, holds in outcome.facts.items():
        print(f"{name}: {'да' if holds else 'нет'}")
