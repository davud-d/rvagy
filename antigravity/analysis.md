# `agy` (Antigravity CLI) — разбор бинаря

Проверено 2026-12-09 статически по `/usr/bin/agy` и по файлам в `$HOME`.
Тела HTTP-запросов не перехватывались (MITM не ставился) — сетевые выводы
сделаны по строкам бинаря и по его же логам.

## Что это

ELF x86-64, 318 768 104 Б, stripped, sha256 `f3eb9b40b736feb411c086e41f2bb314af91470c60d4fe1973125482f983e449`.
Внутри — Go (секции `.go.buildinfo`, `.go.module`), код собран из google3:
`third_party/jetski/language_server/...` (Code Assist LS), `third_party/jetski/cli/...`,
`auth_client/...`. Это не Electron и не Bun.

Версия/обновление: `GetUpdateStatus`/`ApplyUpdate` через host bridge.

## Сеть

Лог `~/.gemini/antigravity-cli/log/cli-*.log` показывает реальные вызовы:

```
https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist
https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels
https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse
```

Плюс gRPC-сервисы `exa.language_server_pb.LanguageServerService/*`,
`google.internal.cloud.code.v1internal.CloudCode/*`,
`exa.api_server_pb.ApiServerService/RecordAsyncTelemetry` и др.

Переопределения: `JETSKI_SERVICE_ENDPOINT_URL`, `GOOGLE_GEMINI_BASE_URL`.

Что уходит наверх, кроме сообщений и истории:

- телеметрия `DesktopClientInfo`: `client_id`, `logging_id`, `os`,
  `os_major_version`, `os_full_version`, `application_build`, `country`,
  `pc_id`, `application_identifier`;
- `TrajectorySegmentEventsMetadata`: `trajectory_id`, `execution_id`,
  `event_type`, `records`, `model`, `response_model`, `mendel_experiment_ids`;
- отдельные события аналитики (`post_onboarding`, `command_prefix`, `voice`,
  `terminal_env`, `model_config_overrides` и т.д.);
- есть выключатель `datacollection_opt_in=false` в конфиге.

Перед действиями работает локальная проверка безопасности: `enable-command-antivirus`
(скан команд), PolicyGuardian / «Mango safety policy», проверка URL по политике,
классификатор MCP-инструментов (Proctor). Это видно по строкам
`[PolicyGuardian] Policy evaluation call failed`, `destination URL %s is
explicitly blocked by policy`, `Antivirus check failed`.

## Где лежит OAuth-токен

- Основное хранилище — **системный keyring** через D-Bus Secret Service
  (библиотека `zalando/go-keyring`). Подтверждение из лога:
  `ChainedAuth: authenticated via keyring (effective: keyring)`.
- `~/.config/antigravity/credential-user-scope` (17 Б, 0600) — маркер/scope,
  по которому выбирается запись в keyring; обновлён при последнем запуске.
  Самого токена там нет.
- Есть файловый фолбэк: `compositeTokenStorage` с `forceFileFromEnv`,
  `isKeyringBypassed`, `DefaultKeyringMarkerPath`, `disableKeyringWrites` —
  если keyring недоступен, токен уходит в файл.
- Поддерживается ADC: `application_default_credentials.json`, `adcAuth`,
  `gcloud auth application-default login`.

Ключи keyring физически лежат в `~/.local/share/keyrings/login.keyring`
(0600); читать их как файл смысла нет — это формат gnome-keyring.

Профиль в `~/.config/Antigravity IDE/` (Cookies, Preferences, `User/globalStorage/state.vscdb`)
принадлежит IDE, а не CLI; общая ли у них авторизация на уровне аккаунта —
по файлам не проверяла.

## Конфиг CLI

`~/.gemini/antigravity-cli/`:

- `settings.json` (0600) — выбранная модель, allow-лист разрешений,
  `trustedWorkspaces`, `allowNonWorkspaceAccess`;
- `history.jsonl` (0600), `conversations/*.db` (sqlite) — история диалогов;
- `cache/default_project_id.txt` — `default-cli-project`;
- `cache/projects.json`, `cache/last_conversations.json` — проекты и последние диалоги;
- `jetski_state.pbtxt` — онбординг, `installation_uuid`;
- `installation_id`, `cli.log`, `log/cli-*.log`.

## Модели

Флаги CLI (`agy --help`):

```
--model           Модель для сессии
--effort          low|medium|high|xhigh|max
--agent           Агент для сессии
--mode            accept-edits|auto|plan
--add-dir, --continue, --conversation, --new-project,
--dangerously-skip-permissions, --json-schema, --input-format, --output-format
```

Список моделей тянется с сервера (`fetchAvailableModels`), поэтому он не
фиксирован в бинаре. В строках есть id и человекочитаемые подписи:

- `gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-argon`
  (с суффиксами `-low`, `-medium`, `-high`, `-xhigh`);
- `gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.6-flash`, `gemini-3.5-flash`,
  `gemini-3.1-pro`, `gemini-3.1-ultra`, `gemini-2.5-pro`, `gemini-2.5-flash`;
- `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-sonnet-4-5`, `claude-opus-4-6`,
  `claude-haiku-*`;
- `gpt-oss-120b-maas`, `gpt-oss-20b-maas`;
- спец: `gemini-3.8-flash-tts`, `gemini-omni-1.2-flash`, `lyria-3-pro-preview`,
  `gemini-2.5-flash-image`, `gemini-3.1-flash-image-preview`.

Есть слой алиасов: в логе
`model alias "Claude Opus 4.6 (Thinking)" resolved to "Gemini 4 Neon (High)"`.
Тир и «thinking level» — отдельные поля (`MODEL_TIER_FLASH_LITE`,
`THINKING_LEVEL_MEDIUM`, `thinking_budget`).

## Квоты и лимиты

Методы в proto `google.internal.cloud.code.v1internal.PredictionService`:

- `POST /v1internal:retrieveUserQuota` — запрос `RetrieveUserQuotaRequest{project}`,
  ответ `RetrieveUserQuotaResponse{buckets:[{remainingAmount, remainingFraction,
  resetTime, tokenType, modelId}]}`; `TokenType` = `TOKEN_TYPE_UNSPECIFIED`,
  `REQUESTS`, `WTUS`.
- `POST /v1internal:retrieveUserQuotaSummary` — сводка `QuotaSummary`, включая
  банковские сбросы (`resetId`, `displayLabel`, `expireTime`, `claimable`,
  `remainingCount`, `bucketIds`).
- `POST /v1internal:claimBankedQuotaReset` — забрать банковский сброс.
- `POST /v1internal:fetchAvailableModels` — у записей моделей бывает `quotaInfo`
  (`remainingFraction`, `resetTime`) из `exa.codeium_common_pb.QuotaInfo`.
- `POST /v1internal:loadCodeAssist` — тир: `currentTier`, `paidTier`,
  `allowedTiers`, `ineligibleTiers`.

Штатный путь без curl: `agy usage --json` (`--output-format text|json|stream-json`),
внутри — `quota_manager.doRefreshQuota`. Живьём ответы квоты не запрашивались.

## Системные инструкции

Собраны клиентом из Go-шаблонов (`template__system_prompts__guidelines`,
`antigravity_identity`); полный текст — в `antigravity/prompts.md`.
Часть инструкций и экспериментов приходит с сервера, поэтому локально виден
не весь финальный промпт.

## Как проверялось

- `agy --help`, `file`, `sha256sum`, `readelf -S`.
- Поиск подстрок по бинарю (mmap + find), распаковка вложенного JSON с шаблонами.
- Чтение `settings.json`, `jetski_state.pbtxt`, `cache/*`, логов CLI (значения
  с «token/secret/key» при выводе редактировались).

## Что осталось непроверенным

- Точный байтовый состав тела `generateContent`/`streamGenerateContent`
  (нужен MITM-прокси с подменой CA).
- Имя записи в keyring (service/username) — в строках явной константы не нашла,
  запросы к D-Bus не делались.
