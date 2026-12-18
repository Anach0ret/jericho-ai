# Что публично и как меняются версии

Каркас — версия 0.x: он молод и ещё меняется. Этот документ говорит, на что проект ассистента может опираться
(**публичное** — меняется только с пометкой в `CHANGELOG.md`), а что может переложиться в любой версии
(**внутреннее**). Совпадение списков ниже с кодом проверяет `tests/core/test_public_api.py`.

## Публичное

### Имена `jericho.core`

Всё, что навык и служба берут у ядра, — только отсюда (проверки E002 и E009 держат это для проектов).

| Группа | Имена |
|---|---|
| Навык и служба | `SkillConfig`, `SkillSettings`, `ServiceConfig`, `ServiceError`, `SharedServices`, `CoreServices`, `PromptContext`, `Command` |
| Ручка | `Tool`, `ToolRequest`, `ToolResult`, `ToolRefusal`, `ToolDescription`, `ToolImage`, `ToolCall`, `CallHandler`, `Risk`, `Approval`, `NEEDS_CONFIRM`, `require_consent`, `ConfirmationGate`; прочитанный материал и метки выдачи — `Material`, `Coverage`, `ResultLabels` (`ToolResult.reading`, `ToolResult.labelled`, с 0.69.0) |
| Белый список команд | `Allowlist`, `AllowlistTool`, `CommandRule`, `CommandConsole`, `RunnerConsole` |
| Службы ядра | `CommandRunner`, `CommandError`, `ForeignText`, `Clock`, `Paths`, `SecretStore`, `MemorySecretStore`, `SecretError`, `PortError`, `RunFacts` (данные события для уведомления, с 0.65.0), `SentLog` (журнал отправленного, с 0.65.0), `Trail` (след поручения для уведомления, с 0.65.0) |
| Вопрос модели по схеме | `ModelAccess`, `ModelCallError` (с 0.80.0): служба `CoreServices.models`, отдельные вопросы без инструментов Jericho; договор — `docs/models.md` |
| Клиент MCP-серверов | `McpServer`, `McpToolRule`, `GoogleLogin` (с 0.78.0), `McpAccess` (с 0.79.0: общий Google-вход и продление для кода проектов), `mcp_connection`, `McpConnection`, `McpReply`, `McpRemoteTool`, `McpUnavailable`, `McpRejected` (с 0.81.0: сервер отказал, ничего не сделано; подкласс `McpUnavailable`), `McpOutcomeUnknown` — службе проекта сервер нужен без ручек модели (с 0.77.0; SDK — extra `mcp-client`) |
| Ответ и вывод | `AgentReply`, `ReplyStatus`, `Output`, `output_for` |
| Настройки | `Settings`, `SettingsSection`, `AgentSettings`, `OutputSettings`, `CommandLine`, `ExpandedPath` |

Новые поля публичных классов-данных (как `CoreServices`) добавляются **в конец**: позиционный вызов
прежней версии не меняет смысла (ревью 07.11.2026).

### Отдельные вопросы модели

`CoreServices.models.ask` принимает класс формы и возвращает проверенный экземпляр. У `ModelCallError` с 0.80.1
коды: `not_configured`, `unknown_model`, `timeout`, `unavailable`, `backend_failed`, `invalid_answer`;
`unavailable` означает отказ из-за недоступности или лимита, автоматического повтора нет. Безопасное событие
`model_call` содержит исход и доступные служебные счётчики, без исходных текстов. Полный договор — `docs/models.md`.

### Имена `jericho.core.testing`

Подмены и помощники для тестов проекта: `execute`, `builder`, `FakeBackend`, `Confirmations`, `Source`, `say_yes`,
`NOON`; проверка навыка как в `check` — `Project`, `InstalledSkills`, `DEFAULT_CHECKS`; службы ядра для сборки навыка
в тесте — `fake_core`; фоновые работы для теста модуля (`ModuleServices.jobs`, ручки с полем then) — `fake_jobs` (с 0.68.0).

### Сборка проекта

То, что использует тест `tests/test_project.py` нового проекта: `jericho.bootstrap.build_commands`,
`jericho.core.assembly.installation.Installation`.

### Настройки

- Поля `Settings`, которые проект задаёт в `settings/base.py`: `INSTALLED_SERVICES`, `INSTALLED_MODULES`,
  `INSTALLED_SKILLS`, `PRELOADED_SKILLS`, `TASK_MIDDLEWARE`, `TOOL_MIDDLEWARE`, `PROMPT_SECTIONS`, `agent`,
  `user_risk`, `default_user_risk`, `unattended_effects`, `timezone`, `dry_run`, `state_name`, `output`,
  `tool_timeout`, `secret_store`, `confirmation_minutes`, `language`.
- Имена модулей и бэкендов строками (`"jericho.modules.tasks"`, `"jericho.backends.openai_api"`) и классы их
  разделов настроек: `jericho.modules.<модуль>.settings`, `jericho.backends.<бэкенд>.settings`.
- Файлы машины: `~/.config/<проект>/local.toml` и `secrets.toml`; переменные `JERICHO_CONFIGURATION`, `JERICHO_USER`.

### Договор ручки

Атрибуты `Tool` (`name`, `description`, `request_type`, `risk`, `approval`, `service`, `private`, `outbound`,
`local`, `proves`, `relays` — с 0.62.0, `journal_safe` — с 0.69.0, `realm` — с 0.81.0), метод `private_in(result)` (с 0.59.0), скрытые поля запроса
`ToolRequest.masked` (с 0.68.0) и что за ними обещано — `docs/tools.md`. Отказы каркаса и их коды: `invalid_parameters`,
`needs_confirm`, `nobody_to_ask`, `not_allowed_for_user`, `private_needs_trusted_model`, `skill_not_loaded`,
`tool_timeout`, `tool_failed`, `phrase_deadline_passed` (с 0.64.0).

Договор фоновой ручки (`docs/tools.md` «Фоновая ручка», с 0.68.0): из `jericho.core.jobs` — запрос
`BackgroundRequest` с полем `then`, запуск `ModuleServices.jobs.launcher.start(...)` → `JobStart`, работа
`ModuleServices.jobs.journal(...)` → `JobJournal.run(ticket, work, lead=)`, `JobTicket`, `JobOutcome`, `JobStatus` и его
значения, аргументы команды `add_job_argument`, `job_id`, `continuation_id`; отказы `not_started`, `then_unavailable`,
`then_after_private`, `then_after_local`, `chain_too_deep`, `chain_too_long`. Остальное в `jericho.core.jobs` — внутреннее.

### Командная строка, проверки, обмен

- Команды: `jericho startproject`; у проекта — `ask`, `stop`, `prompt`, `log`, `check`, `eval`, `status`,
  `startskill`, `starttool`, `startservice` и команды модулей (`task`, `timers`, `inbox`, `due` …).
- Коды проверок `jericho.E001`–`jericho.E017`: смысл кода не меняется, новые правила получают новые коды.
- Формат сообщений папки обмена с транспортом — `docs/inbox.md`.

## Внутреннее

Всё остальное: модули внутри `jericho.core.*` (кроме названных выше), ручки, адаптеры и внутренности модулей
и бэкендов, формат журнала (читать — командой `log` и ручкой `read_journal`), файлы состояния и их расположение,
тексты разделов промпта. Это перекладывается без пометки.

## Платформы

Публичное выше работает на Linux, macOS и Windows — для разработки и проверки ассистента. Гарантии безопасности
(срок ручки, остановка дерева программ, закрытые файлы) полностью обещаны для Linux; на macOS и Windows — с
ограничениями из [security.md](security.md) «Платформы». Модули `voice`, `tasks`, вывод `notify` и extra `desktop` —
батарейки под Linux: на другой ОС их не включают.

## Как меняются версии

| Версия | Что может меняться |
|---|---|
| `0.x.Y` | исправления; публичное и обещанное поведение — не меняются |
| `0.X.0` | новое; публичное может измениться — тогда строка в `CHANGELOG.md` начинается с **«Ломает:»** и говорит, что поправить в проекте. Где можно, старое имя живёт ещё одну версию с `DeprecationWarning` |
| `0.X.0`, безопасность | правило может стать **строже** без переходного периода (как в 0.42: вынос наружу после файлов и чужого текста — с «да»); строка начинается с **«Строже:»** |
| `1.0` | когда публичное не менялось несколько версий подряд и на каркасе работает хотя бы один чужой проект |

Проект берёт каркас по метке версии (`jericho-ai @ git+…@vX.Y.Z`) и обновляется сам, когда готов: перед этим —
`CHANGELOG.md` от своей версии до новой, затем `uv run pytest -q` и `uv run <проект> check`.


С 0.69.0 договор `ToolResult` включает необязательные `material` и `labels` (в конце полей, в `to_dict` не входят),
методы `reading(Material)` и `labelled(ResultLabels)`. Проверка меток результата в диспетчере обязательна;
динамические метки могут только усиливать ограничения. Договор и настройки `dialogue` — `docs/tools.md`,
раздел «Прочитанный материал и повторная выдача»; `read_context(id, start)` — ручка модуля.

### Покрытие в ответе

С 0.70.0 в конце AgentReply добавлено необязательное поле `coverage: str = ""`. Его заполняет код,
а не форма ответа модели. HandlePhrase выводит его после окончательного оформления подтверждения:
у clarify сначала вопрос, затем покрытие, у остальных ответов — покрытие перед сообщением.
С 0.82.0 полностью прочитанный материал в поле не попадает, если его ручка не просила подтверждения
(`Coverage.report_whole`, необязательное поле в конце, по умолчанию `False`); неполное попадает всегда.

### Строка о запасной модели

С 0.83.0 в конце `AgentReply` добавлено необязательное поле `switched: str = ""`. Его заполняет код, а не модель:
ответила запасная модель или бэкенд — какая, вместо какой и почему (`Wording.switched`, `Wording.switch_reasons`).
HandlePhrase выводит её последней строкой сообщения. `ModelUnavailable` получил необязательные `reason` и
`seconds`; в разделе `openai_api` — настройка `model_wait` (с, по умолчанию 30). Правило переключения —
`docs/backends.md` «Запасные модели и бэкенды: одно правило».

### Имя поручения в ответе

С 0.74.0 в конце `AgentReply` добавлено необязательное поле `errand: str = ""` — короткое имя поручения, которое
предложила модель. Его заполняет только форма ответа попытки задачи (модуль `errands`); у ответов вне задачи оно пустое,
форма ответа и разделы о формате проектов не меняются.
