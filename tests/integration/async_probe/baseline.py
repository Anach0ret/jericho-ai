"""Исходные замеры АС0 (план 103 §3.3): как сегодняшний Jericho принимает, отвечает и останавливается.

Ассистент — настоящий: проект из `jericho startproject`, свой процесс на поручение, замок фразы, `stop`. Вместо
модели — бэкенд «сценарий», вместо долгой работы — ручка-пауза `work`. Голоса нет: второе «слушай» сегодня отказывает
до записи (§3.1), мерить там нечего.
Запуск: `uv run python -m tests.integration.async_probe.baseline` — проект собирается во временной папке.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from jericho.core.assembly.installation import Installation

LONG = 6.0      # секунд у долгой работы A
OVERLAP = 1.5   # через сколько после начала A приходит второе поручение или «стоп»

WORK_TOOL = '''
import time

from jericho.core import Risk, Tool, ToolDescription, ToolRequest, ToolResult


class WorkRequest(ToolRequest):
    seconds: float


class Work(Tool[WorkRequest]):
    name = "work"
    request_type = WorkRequest
    risk = Risk.READ
    description = ToolDescription(when="долгая работа в пробе.", does="ждёт, ничего не меняет.", returns='{"ok": true}', refusals="нет.")

    def _run(self, request: WorkRequest) -> ToolResult:
        time.sleep(request.seconds)
        return ToolResult.success()
'''

SCRIPT = f'''
- when: долго
  calls:
    - tool: load_skill
      arguments: {{names: [slow]}}
    - tool: work
      arguments: {{seconds: {LONG}}}
  reply: {{status: done, message: "Поработал"}}
- reply: {{status: done, message: "Готово"}}
'''


class Assistant:
    """Проект-подмена: собран во временной папке, запускается питоном каркаса без своего окружения."""

    def __init__(self, folder: Path) -> None:
        package = folder / "probe" / "src" / "probe"
        subprocess.run([sys.executable, "-m", "jericho", "startproject", "probe"], env=self._without_jericho(), cwd=folder, check=True, capture_output=True)
        self._environment = {
            **self._without_jericho(), "PYTHONPATH": str(package.parent),
            Installation.SETTINGS_VARIABLE: "probe.settings", Installation.CONFIGURATION_VARIABLE: "Live",
            Installation.CONFIG_VARIABLE: str(folder / "config" / "probe"),
            **{name: str(folder / part) for name, part in (("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run"), ("XDG_CONFIG_HOME", "config"))},
        }
        self._build_slow_skill(package)

    @staticmethod
    def _without_jericho() -> dict[str, str]:
        """Переменные Jericho из окружения запуска (скажем, из `home`) не наследуются: иначе команды и замеры ушли бы
        в чужой проект с его настройками (ревью АС0 №5). Свой проект и папки задаются явно."""
        return {name: value for name, value in os.environ.items() if not name.startswith("JERICHO_")}

    def _build_slow_skill(self, package: Path) -> None:
        """Навык и ручка — командами самого проекта, как их делает автор; потом ручка-пауза и сценарий поверх."""
        for command in (("startskill", "slow"), ("starttool", "slow", "work")):
            subprocess.run([sys.executable, "-m", "probe", *command], env=self._environment, cwd=package.parent.parent, check=True, capture_output=True)
        skill = package / "skills" / "slow"
        (skill / "tools" / "work.py").write_text(WORK_TOOL, encoding="utf-8")
        self._replace(skill / "skill.py", "        return ()", "        from probe.skills.slow.tools.work import Work\n\n        return (Work(),)")
        self._replace(package / "settings" / "base.py", "INSTALLED_SKILLS: tuple[str, ...] = ()", 'INSTALLED_SKILLS: tuple[str, ...] = ("probe.skills.slow",)')
        (package / "settings" / "script.yaml").write_text(SCRIPT, encoding="utf-8")

    @staticmethod
    def _replace(path: Path, old: str, new: str) -> None:
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise RuntimeError(f"в {path.name} нет «{old.strip()}»: образец каркаса изменился — поправь baseline.py")
        path.write_text(text.replace(old, new), encoding="utf-8")

    def start(self, *arguments: str) -> tuple[float, subprocess.Popen[str]]:
        process = subprocess.Popen([sys.executable, "-m", "probe", *arguments], env=self._environment,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        return time.monotonic(), process

    @staticmethod
    def finish(started: float, process: subprocess.Popen[str]) -> tuple[float, str]:
        """Сколько секунд от запуска до выхода и последняя строка ответа."""
        lines = process.communicate()[0].strip().splitlines()
        return time.monotonic() - started, lines[-1] if lines else ""


def measure(assistant: Assistant) -> list[str]:
    report = []
    for attempt in range(1, 4):
        seconds, said = assistant.finish(*assistant.start("ask", "привет"))
        report.append(f"короткое поручение, процесс целиком (прогон {attempt}): {seconds * 1000:.0f} мс — {said}")
    a = assistant.start("ask", "долго")
    time.sleep(OVERLAP)
    seconds, said = assistant.finish(*assistant.start("ask", "привет"))
    a_seconds, a_said = assistant.finish(*a)
    report.append(f"второе поручение во время A: {seconds * 1000:.0f} мс — {said}; A — {a_seconds:.1f} с, {a_said}")
    a = assistant.start("ask", "долго")
    time.sleep(OVERLAP)
    pressed = time.monotonic()
    seconds, said = assistant.finish(*assistant.start("stop"))
    a[1].wait()
    a_exit = time.monotonic() - pressed
    report.append(f"«стоп» во время A: команда {seconds * 1000:.0f} мс, A вышла через {a_exit * 1000:.0f} мс — {assistant.finish(*a)[1]}")
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        print("\n".join(measure(Assistant(Path(folder)))))
