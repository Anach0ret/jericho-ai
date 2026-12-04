"""Сквозная проба АС0: пока идёт A, голосом принимается B, а уточнение и «стоп» доходят до A (план 103 §17)."""

import socket
import threading
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client
from pathlib import Path

import pytest

from tests.integration.async_probe.probe import coordinator, run

UNIX_ONLY = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="проба АС0 идёт по Unix-сокету, а на этой системе его нет")


# Проба — про путь на этой машине (Linux): голос стучится к координатору по Unix-сокету (ревью АС0 №1).
@UNIX_ONLY
def test_voice_admits_second_task_and_controls_reach_running_one(tmp_path: Path) -> None:
    threads_before = threading.active_count()
    result = run(tmp_path)

    assert [press.answer for press in result.presses] == ["принято"] * 4          # ни одно «слушай» не отказано
    assert result.facts["голосовой замок свободен во время A"]
    assert result.facts["A шла, когда начали B"]
    assert [event["text"] for event in result.a_events if event["event"] == "clarified"] == ["не 10, а 15 минут"]
    assert all(event["event"] != "done" for event in result.a_events)          # «стоп» оборвал A
    assert [event["event"] for event in result.b_events] == ["ready", "started", "done"]   # B не тронута
    assert result.facts["B закончила после остановки A"]
    assert result.measures["A: уточнение принято → дошло до работы"] < 0.5
    assert result.measures["A: «стоп» принят → процесс вышел"] < 1.0
    assert threading.active_count() == threads_before         # ни потока приёма, ни читателей воркеров (ревью №4)


@UNIX_ONLY
def test_broken_connections_do_not_stop_admission_or_hang_closing(tmp_path: Path) -> None:
    """Повтор ревью АС0 №6: клиент отключился до фразы, клиент с чужим ключом — приём живёт, закрытие не зависает."""
    threads_before = threading.active_count()
    with coordinator(tmp_path, {"A": 1}) as (_, address, key):
        Client(str(address), family="AF_UNIX", authkey=key).close()
        with pytest.raises(AuthenticationError):
            Client(str(address), family="AF_UNIX", authkey=b"not the key")
        with Client(str(address), family="AF_UNIX", authkey=key) as connection:
            connection.send("стоп Z")
            assert connection.recv() == "нет задачи Z"

    assert threading.active_count() == threads_before
