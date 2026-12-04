"""Хранилище задач в SQLite (решение Р5): переход задачи и отзыв её вопросов — одна транзакция, версия — CAS."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from jericho.modules.errands.entities import ACTIVE, DONE, Errand, Incoming, Question, QuestionKind, QuestionStatus, State
from jericho.modules.errands.protocols import VersionConflict

SCHEMA = """
CREATE TABLE IF NOT EXISTS errands (
    user TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, goal TEXT NOT NULL, revision INTEGER NOT NULL,
    state TEXT NOT NULL, version INTEGER NOT NULL, created TEXT NOT NULL, touched TEXT NOT NULL, expires TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '', PRIMARY KEY (user, id)
);
CREATE TABLE IF NOT EXISTS questions (
    user TEXT NOT NULL, id TEXT NOT NULL, conversation TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
    asked TEXT NOT NULL, errand TEXT NOT NULL, candidates TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY (user, id)
);
CREATE TABLE IF NOT EXISTS messages (user TEXT NOT NULL, id TEXT NOT NULL, received TEXT NOT NULL, PRIMARY KEY (user, id));
CREATE TABLE IF NOT EXISTS focus (user TEXT NOT NULL, conversation TEXT NOT NULL, errand TEXT NOT NULL, PRIMARY KEY (user, conversation));
CREATE TABLE IF NOT EXISTS notices (user TEXT NOT NULL, notice TEXT NOT NULL, errand TEXT NOT NULL, PRIMARY KEY (user, notice));
"""


class SqliteErrandStore:
    """Файл — в папке состояния: карточка задачи переживает перезагрузку, её разговор — нет (решение владельца 22.11.2026)."""

    PRIVATE_FILE = 0o600
    TIMEOUT = 5.0       # секунд ждать, пока другой процесс допишет свою транзакцию

    def __init__(self, path: Path) -> None:
        self._path = path

    def add(self, errand: Errand) -> None:
        with self._transaction() as db:
            db.execute("INSERT INTO errands VALUES (?,?,?,?,?,?,?,?,?,?,?)", self._errand_row(errand))

    def get(self, user: str, errand: str) -> Errand | None:
        with self._transaction() as db:
            row = db.execute("SELECT * FROM errands WHERE user = ? AND id = ?", (user, errand)).fetchone()
        return self._errand(row) if row else None

    def active(self, user: str) -> Sequence[Errand]:
        return self._in(user, ACTIVE)

    def recent_done(self, user: str) -> Sequence[Errand]:
        return self._in(user, DONE)

    def _in(self, user: str, states: frozenset[State]) -> list[Errand]:
        names = tuple(sorted(state.value for state in states))
        marks = ",".join("?" * len(names))
        with self._transaction() as db:
            rows = db.execute(f"SELECT * FROM errands WHERE user = ? AND state IN ({marks}) ORDER BY created, rowid", (user, *names)).fetchall()
        return [self._errand(row) for row in rows]

    def remove(self, user: str, errand: str) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM errands WHERE user = ? AND id = ?", (user, errand))
            db.execute("DELETE FROM questions WHERE user = ? AND errand = ?", (user, errand))
            db.execute("DELETE FROM focus WHERE user = ? AND errand = ?", (user, errand))

    def save(self, errand: Errand, expected_version: int, revoke_questions: bool = False) -> None:
        with self._transaction() as db:
            changed = db.execute(
                "UPDATE errands SET name=?, goal=?, revision=?, state=?, version=?, touched=?, expires=?, reason=? "
                "WHERE user = ? AND id = ? AND version = ?",
                (errand.name, errand.goal, errand.revision, errand.state.value, errand.version, errand.touched.isoformat(),
                 errand.expires.isoformat(), errand.reason, errand.user, errand.id, expected_version),
            ).rowcount
            if changed != 1:
                raise VersionConflict(f"errand {errand.id} changed since version {expected_version}: read it again")
            if revoke_questions:
                db.execute(
                    "UPDATE questions SET status = ? WHERE user = ? AND errand = ? AND status = ?",
                    (QuestionStatus.REVOKED.value, errand.user, errand.id, QuestionStatus.OPEN.value),
                )

    def ask(self, question: Question) -> None:
        with self._transaction() as db:
            db.execute("INSERT INTO questions VALUES (?,?,?,?,?,?,?,?,?,?)", (
                question.user, question.id, question.conversation, question.kind.value, question.text, question.asked.isoformat(),
                question.errand, "\n".join(question.candidates), question.message, question.status.value,
            ))

    def open_questions(self, user: str, conversation: str) -> Sequence[Question]:
        """Вопросы выбора — только этого разговора; вопросы задач — любые открытые у пользователя: задача одна на всех
        его разговорах."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT * FROM questions WHERE user = ? AND status = ? AND (kind != ? OR conversation = ?) ORDER BY asked, rowid",
                (user, QuestionStatus.OPEN.value, QuestionKind.ROUTE.value, conversation),
            ).fetchall()
        return [self._question(row) for row in rows]

    def close_question(self, user: str, question: str, status: QuestionStatus) -> None:
        with self._transaction() as db:
            db.execute("UPDATE questions SET status = ? WHERE user = ? AND id = ? AND status = ?",
                       (status.value, user, question, QuestionStatus.OPEN.value))

    def remember(self, message: Incoming) -> bool:
        with self._transaction() as db:
            added = db.execute("INSERT OR IGNORE INTO messages VALUES (?,?,?)", (message.user, message.id, message.received.isoformat()))
            return added.rowcount == 1

    def focus(self, user: str, conversation: str) -> str:
        with self._transaction() as db:
            row = db.execute("SELECT errand FROM focus WHERE user = ? AND conversation = ?", (user, conversation)).fetchone()
        return row["errand"] if row else ""

    def set_focus(self, user: str, conversation: str, errand: str) -> None:
        with self._transaction() as db:
            db.execute("INSERT OR REPLACE INTO focus VALUES (?,?,?)", (user, conversation, errand))

    def link_notice(self, user: str, notice: str, errand: str) -> None:
        with self._transaction() as db:
            db.execute("INSERT OR REPLACE INTO notices VALUES (?,?,?)", (user, notice, errand))

    def errand_of_notice(self, user: str, notice: str) -> str:
        with self._transaction() as db:
            row = db.execute("SELECT errand FROM notices WHERE user = ? AND notice = ?", (user, notice)).fetchone()
        return row["errand"] if row else ""

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Своё подключение на каждую операцию: хранилище делят процессы приёма и попыток. `with db` — commit или откат."""
        fresh = not self._path.exists()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path, timeout=self.TIMEOUT)) as db:
            if fresh:
                self._path.chmod(self.PRIVATE_FILE)      # в карточках — цели поручений: файл только владельцу
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
            with db:
                yield db

    @staticmethod
    def _errand_row(errand: Errand) -> tuple[object, ...]:
        return (errand.user, errand.id, errand.name, errand.goal, errand.revision, errand.state.value, errand.version,
                errand.created.isoformat(), errand.touched.isoformat(), errand.expires.isoformat(), errand.reason)

    @staticmethod
    def _errand(row: sqlite3.Row) -> Errand:
        return Errand(
            id=row["id"], user=row["user"], name=row["name"], goal=row["goal"], revision=row["revision"], state=State(row["state"]),
            version=row["version"], created=datetime.fromisoformat(row["created"]), touched=datetime.fromisoformat(row["touched"]),
            expires=datetime.fromisoformat(row["expires"]), reason=row["reason"],
        )

    @staticmethod
    def _question(row: sqlite3.Row) -> Question:
        return Question(
            id=row["id"], user=row["user"], conversation=row["conversation"], kind=QuestionKind(row["kind"]), text=row["text"],
            asked=datetime.fromisoformat(row["asked"]), errand=row["errand"],
            candidates=tuple(filter(None, row["candidates"].split("\n"))), message=row["message"], status=QuestionStatus(row["status"]),
        )
