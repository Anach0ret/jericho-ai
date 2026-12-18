"""Сборка доступа к модели: штатные настройки и бэкенды, никаких живых моделей."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass

import pytest

from jericho.bootstrap import build_commands
from jericho.core import CoreServices, ModelAccess, ModelCallError, ServiceConfig, Settings
from jericho.core.agent.entities import BackendAnswer
from jericho.core.agent.model_choice import ModelChoiceFile
from jericho.core.assembly.installation import Installation
from jericho.core.assembly.models import ConfiguredModels, build_model_access
from jericho.core.assembly.state import build_state
from jericho.core.backends.config import BackendConfig, BackendLoader, BackendServices
from jericho.core.shared.config import ServiceLoader
from tests.core.test_model_choice import Project


@dataclass
class Decision:
    department: str


class Backend(BackendConfig):
    name = "claude_cli"

    def __init__(self, received: list[BackendServices]) -> None:
        self.received = received

    def ready(self, services: BackendServices) -> None:
        self.received.append(services)

    def backend(self) -> Backend:
        return self

    def ask(self, system_prompt: str, phrase: str) -> BackendAnswer:
        return BackendAnswer({"department": "support"})


def test_profile_is_local_to_the_call_and_every_backend_is_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[BackendServices] = []
    monkeypatch.setattr(BackendLoader, "load", lambda self, package: Backend(received))
    settings = Project()
    models = ModelAccess(ConfiguredModels(settings, default_model="opus"))

    assert models.ask(Decision, instruction="Route", text="text").department == "support"
    models.ask(Decision, instruction="Judge", text="text", model="haiku")
    models.ask(Decision, instruction="Original default", text="text", model="gemini")

    assert [s.settings.claude_cli.model for s in received[:2]] == ["opus", "haiku"]  # pyright: ignore[reportAttributeAccessIssue]
    assert received[2].settings.openai_api.model == "gemini-flash"  # pyright: ignore[reportAttributeAccessIssue]
    assert settings.claude_cli.model == "haiku"     # глобальные настройки не менялись
    assert all(s.plain and not s.tools and not s.launch and not s.child_environment for s in received)
    assert len({id(s.dispatcher) for s in received}) == 3


def test_unknown_profile_is_not_silently_replaced_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(self: BackendLoader, package: str) -> BackendConfig:
        raise AssertionError("must not load a backend")

    monkeypatch.setattr(BackendLoader, "load", unexpected)
    with pytest.raises(ModelCallError) as failed:
        ModelAccess(ConfiguredModels(Project())).ask(Decision, instruction="Route", text="text", model="typo")

    assert failed.value.code == "unknown_model"


def test_no_configured_backend_has_an_actionable_error() -> None:
    with pytest.raises(ModelCallError, match="agent.backend") as failed:
        ModelAccess(ConfiguredModels(Settings())).ask(Decision, instruction="Route", text="text")

    assert failed.value.code == "not_configured"


def test_log_records_resolved_profile_and_backend_but_not_unknown_input(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    from tests.core.test_model_journal import call_event

    caplog.set_level(logging.INFO, logger="jericho.core.models")
    monkeypatch.setattr(BackendLoader, "load", lambda self, package: Backend([]))
    ModelAccess(ConfiguredModels(Project(), default_model="opus")).ask(Decision, instruction="Route", text="text", model="gemini")

    event = call_event(caplog)
    assert event["backend"] == "jericho.backends.openai_api" and event["profile"] == "gemini"
    caplog.clear()

    unknown = "private arbitrary profile"
    with pytest.raises(ModelCallError):
        ModelAccess(ConfiguredModels(Project())).ask(Decision, instruction="Route", text="text", model=unknown)

    event = call_event(caplog)
    assert event["code"] == "unknown_model" and "profile" not in event and unknown not in caplog.text


def test_old_plain_question_has_one_attempt_and_recovers_after_unavailability(monkeypatch: pytest.MonkeyPatch) -> None:
    from jericho.backends.anthropic_api.backend import AnthropicApi
    from jericho.backends.anthropic_api.settings import AnthropicSettings
    from jericho.backends.tool_loop.entities import ModelTurn
    from jericho.backends.tool_loop.key import EnvironmentKey
    from jericho.backends.tool_loop.protocols import ChatModel
    from jericho.backends.tool_loop.tests.test_loop import Model, calls
    from jericho.core.agent.forms import Brief
    from jericho.core.agent.model_question import ModelQuestion
    from jericho.core.agent.protocols import ModelUnavailable
    from jericho.core.assembly.agent import _question
    from jericho.core.conf.settings import AgentSettings
    from jericho.core.tools.dispatcher import ToolDispatcher

    class UnavailableOnce(Model):
        attempts = 0

        def turn(self, timeout: float) -> ModelTurn:
            self.attempts += 1
            if self.attempts == 1:
                raise ModelUnavailable("overloaded")
            return super().turn(timeout)

    model = UnavailableOnce(calls(("reply", {"status": "done", "message": "task chosen"})))
    retries: list[int] = []

    def chat_model(self: AnthropicApi, settings: AnthropicSettings, key: EnvironmentKey, *, max_retries: int = 2) -> ChatModel:
        retries.append(max_retries)
        return model

    monkeypatch.setattr(AnthropicApi, "model", chat_model)
    settings = Settings(agent=AgentSettings(backend="jericho.backends.anthropic_api"))
    services = BackendServices(settings, (), ToolDispatcher(), Brief().schema(), (), {})
    question = _question(BackendLoader(), settings, services, Brief())

    assert isinstance(question, ModelQuestion) and ModelQuestion.SECONDS == 30
    assert question.ask("Choose task", "phrase").status.value == "failed"
    assert model.attempts == 1 and retries == [0] and model.tools == ["reply"]
    assert question.ask("Choose task", "next phrase").status.value == "done"
    assert model.attempts == 2


def test_building_model_access_does_not_start_or_load_a_model(installation: Installation, monkeypatch: pytest.MonkeyPatch) -> None:
    state = build_state(installation.settings(), installation)
    ModelChoiceFile(state.files.model_choice).choose("opus")

    def unexpected(self: BackendLoader, package: str) -> BackendConfig:
        raise AssertionError("assembly must be lazy")

    monkeypatch.setattr(BackendLoader, "load", unexpected)
    assert isinstance(build_model_access(Project(), state), ModelAccess)


def test_service_has_model_access_before_ready(installation: Installation, monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[BackendServices] = []
    results: list[Decision] = []

    class Service(ServiceConfig):
        name = "routing"

        def ready(self, settings: Settings, core: CoreServices) -> None:
            results.append(core.models.ask(Decision, instruction="Route", text="text"))

    monkeypatch.setattr(ServiceLoader, "load", lambda self, installed: (Service(),))
    monkeypatch.setattr(BackendLoader, "load", lambda self, package: Backend(received))

    build_commands(installation)

    assert results == [Decision("support")]
    assert received[0].plain and not received[0].tools


class CliRunner:
    def __init__(self) -> None:
        self.command: Sequence[str] = ()

    def run(self, command: Sequence[str], stdin: str | None = None, *, reads: bool = False, dry_answer: str = "") -> str:
        self.command = command
        return json.dumps({"structured_output": {"department": "support"}})

    def launch(self, command: Sequence[str]) -> None:
        raise AssertionError("no background processes")


def test_real_cli_backend_receives_no_mcp_or_builtin_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    from jericho.backends.claude_cli.settings import ClaudeSettings
    from jericho.core.conf.settings import AgentSettings

    class WithWeb(Project):
        claude_cli: ClaudeSettings = ClaudeSettings(builtin_tools=("WebSearch",))

    runner = CliRunner()
    monkeypatch.setattr("jericho.backends.claude_cli.backend.SubprocessRunner", lambda **kwargs: runner)
    models = ModelAccess(ConfiguredModels(WithWeb()))

    assert models.ask(Decision, instruction="Route", text="text") == Decision("support")
    argv = list(runner.command)
    assert argv[argv.index("--tools") + 1] == ""
    assert json.loads(argv[argv.index("--mcp-config") + 1]) == {"mcpServers": {}}
    assert "--strict-mcp-config" in argv
    assert all("mcp__jericho__" not in arg for arg in argv)

    # Модельный профиль не зависит от того, объявил ли проект раздел бэкенда: работают его штатные умолчания.
    bare = Settings(agent=AgentSettings(backend="jericho.backends.claude_cli"))
    assert ModelAccess(ConfiguredModels(bare)).ask(Decision, instruction="Route", text="text") == Decision("support")


@pytest.mark.parametrize("package", ["anthropic_api", "openai_api"])
def test_api_backend_cannot_execute_an_invented_action(package: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from jericho.backends.anthropic_api.backend import AnthropicApi
    from jericho.backends.openai_api.backend import OpenAiApi
    from jericho.backends.tool_loop.tests.test_loop import Model, calls
    from jericho.core.conf.settings import AgentSettings
    from jericho.core.tools.dispatcher import ToolDispatcher

    model = Model(calls(("send", {"text": "do something"})), calls(("reply", {"department": "support"})))
    backend_type = {"anthropic_api": AnthropicApi, "openai_api": OpenAiApi}[package]
    monkeypatch.setattr(backend_type, "model", lambda self, settings, key, **kwargs: model)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("no action must reach the dispatcher")

    monkeypatch.setattr(ToolDispatcher, "call", forbidden)
    settings = Settings(agent=AgentSettings(backend=f"jericho.backends.{package}"))

    assert ModelAccess(ConfiguredModels(settings)).ask(Decision, instruction="Route", text="text") == Decision("support")
    assert model.tools == ["reply"]     # техническая форма ответа, без действий
    assert model.answers[0][0].content["error"] == "unknown_tool"


def test_codex_backend_uses_plain_question_sandbox_without_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    from jericho.backends.codex_cli.settings import CodexSettings
    from jericho.backends.codex_cli.tests.test_client import FakeRunner, events, message, option
    from jericho.core.conf.settings import AgentSettings

    runner = FakeRunner(events(message(json.dumps({"department": "support"}))))
    monkeypatch.setattr("jericho.backends.codex_cli.backend.SubprocessRunner", lambda **kwargs: runner)
    settings = Settings(agent=AgentSettings(backend="jericho.backends.codex_cli"))

    assert ModelAccess(ConfiguredModels(settings)).ask(Decision, instruction="Route", text="text") == Decision("support")
    argv = runner.command
    assert not any("mcp_servers" in arg for arg in argv)
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert option(argv, "approval_policy") == '"never"' and option(argv, "web_search") == '"disabled"'
    assert set(CodexSettings().disabled_features) <= set(argv)
    assert runner.schema["properties"] == {"department": {"title": "Department", "type": "string"}}


@pytest.mark.parametrize("package", ["anthropic_api", "openai_api"])
@pytest.mark.parametrize("plain", [False, True])
def test_plain_api_disables_hidden_sdk_retries_but_regular_agent_keeps_them(
    package: str, plain: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jericho.backends.anthropic_api.settings import AnthropicSettings
    from jericho.backends.openai_api.settings import OpenAiSettings
    from jericho.core.conf.settings import AgentSettings
    from jericho.core.tools.dispatcher import ToolDispatcher

    class ApiProject(Settings):
        anthropic_api: AnthropicSettings = AnthropicSettings()
        openai_api: OpenAiSettings = OpenAiSettings(model="offline-model")

    options: list[dict[str, object]] = []

    def blocked(**kwargs: object) -> None:
        options.append(kwargs)
        raise RuntimeError("network blocked by test")

    constructor = "anthropic_api.chat.anthropic.Anthropic" if package == "anthropic_api" else "openai_api.chat.openai.OpenAI"
    monkeypatch.setattr(f"jericho.backends.{constructor}", blocked)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "offline-test-key")
    settings = ApiProject(agent=AgentSettings(backend=f"jericho.backends.{package}"))
    backend = BackendLoader().load(settings.agent.backend)
    backend.ready(BackendServices(settings, (), ToolDispatcher(), {}, (), {}, plain=plain))

    with pytest.raises(RuntimeError, match="network blocked"):
        backend.backend().ask("Route", "text")

    assert options[0]["max_retries"] == (0 if plain else 2)
