"""Закреплённый каталог сервера: какие инструменты и с какой схемой человек видел, когда включал их.

Сборка ассистента читает только этот файл — без сети: сервер не замедляет каждую фразу и не может молча подменить
описание или схему. Новый каталог пишет команда `<проект> mcp-client sync <сервер>`, показав, что изменилось.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry

from jericho.core.mcp.connection import McpRemoteTool

PRIVATE_DIR, PRIVATE_FILE = 0o700, 0o600      # как остальное состояние ассистента: проверка E015


class CatalogError(Exception):
    """Файл каталога не читается или схема инструмента в нём негодна."""


def check_tool(tool: McpRemoteTool) -> None:
    """Схема — объект JSON Schema 2020-12: иначе ни модель, ни проверка аргументов ей следовать не смогут."""
    if tool.schema.get("type") != "object":
        raise CatalogError(f"инструмент `{tool.name}`: схема параметров должна быть объектом (\"type\": \"object\")")
    try:
        Draft202012Validator.check_schema(tool.schema)
    except SchemaError as error:
        raise CatalogError(f"инструмент `{tool.name}`: негодная схема параметров — {error.message}") from error
    outside = sorted(ref for ref in _refs(tool.schema) if not ref.startswith("#"))
    if outside:
        raise CatalogError(f"инструмент `{tool.name}`: схема ссылается наружу ({', '.join(outside)}) — такие ссылки не "
                           "загружаются: проверка параметров не ходит в сеть")


def tool_validator(tool: McpRemoteTool) -> Draft202012Validator:
    """Проверка параметров только по самой схеме: пустой реестр без загрузки — внешний `$ref` не скачивается."""
    return Draft202012Validator(tool.schema, registry=Registry())


@dataclass(frozen=True, slots=True)
class CatalogDiff:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.changed)


@dataclass(frozen=True, slots=True)
class Catalog:
    tools: Mapping[str, McpRemoteTool]

    @classmethod
    def of(cls, tools: Sequence[McpRemoteTool]) -> Catalog:
        return cls({tool.name: tool for tool in tools})

    @classmethod
    def load(cls, path: Path) -> Catalog:
        """Нет файла — пустой каталог: сервер ещё не синхронизирован, его инструменты не включаются."""
        if not path.is_file():
            return cls({})
        try:
            items = json.loads(path.read_text(encoding="utf-8"))["tools"]
            return cls.of([McpRemoteTool(item["name"], item["description"], item["schema"]) for item in items])
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise CatalogError(f"{path}: каталог не читается ({error}) — запусти `mcp-client sync --write` заново") from error

    def save(self, path: Path) -> None:
        """Папка и файл закрыты от группы и остальных, как всё состояние ассистента (иначе `check` — E015)."""
        path.parent.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
        path.parent.chmod(PRIVATE_DIR)
        items = [{"name": tool.name, "description": tool.description, "schema": tool.schema, "fingerprint": tool.fingerprint}
                 for tool in sorted(self.tools.values(), key=lambda tool: tool.name)]
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE), "w", encoding="utf-8") as file:
            file.write(json.dumps({"tools": items}, ensure_ascii=False, indent=2) + "\n")
        path.chmod(PRIVATE_FILE)

    def diff(self, newer: Catalog) -> CatalogDiff:
        before, after = set(self.tools), set(newer.tools)
        changed = [name for name in before & after if self.tools[name].fingerprint != newer.tools[name].fingerprint]
        return CatalogDiff(tuple(sorted(after - before)), tuple(sorted(before - after)), tuple(sorted(changed)))


_REF_KEYS = frozenset({"$ref", "$dynamicRef"})


def _refs(node: Any) -> Iterator[str]:
    """Все ссылки схемы — `$ref` и `$dynamicRef` (2020-12), на любой глубине (повтор ревью Codex 25.11, №5)."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key in _REF_KEYS and isinstance(value, str):
                yield value
            else:
                yield from _refs(value)
    elif isinstance(node, list):
        for item in node:
            yield from _refs(item)

