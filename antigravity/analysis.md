# `agy` (Antigravity CLI) — Binary Analysis

Inspected statically on 2026-12-09 from `/usr/bin/agy` and files in `$HOME`.
HTTP request bodies were not intercepted initially (no MITM proxy was used at
this stage) — network conclusions come from binary strings and CLI logs.

## Overview

ELF x86-64, 318,768,104 bytes, stripped, sha256
`f3eb9b40b736feb411c086e41f2bb314af91470c60d4fe1973125482f983e449`.
Built with Go (`.go.buildinfo`, `.go.module` sections) from google3:
`third_party/jetski/language_server/...` (Code Assist LS),
`third_party/jetski/cli/...`, `auth_client/...`. Not Electron or Bun.

Updates/versioning: `GetUpdateStatus`/`ApplyUpdate` via host bridge.

## Network

Logs in `~/.gemini/antigravity-cli/log/cli-*.log` show the actual endpoints:

```
https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist
https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels
https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse
```

Plus gRPC services `exa.language_server_pb.LanguageServerService/*`,
`google.internal.cloud.code.v1internal.CloudCode/*`,
`exa.api_server_pb.ApiServerService/RecordAsyncTelemetry`, etc.

Overrides: `JETSKI_SERVICE_ENDPOINT_URL`, `GOOGLE_GEMINI_BASE_URL`.

What gets sent upstream besides messages and conversation history:

- `DesktopClientInfo` telemetry: `client_id`, `logging_id`, `os`,
  `os_major_version`, `os_full_version`, `application_build`, `country`,
  `pc_id`, `application_identifier`;
- `TrajectorySegmentEventsMetadata`: `trajectory_id`, `execution_id`,
  `event_type`, `records`, `model`, `response_model`, `mendel_experiment_ids`;
- analytics events (`post_onboarding`, `command_prefix`, `voice`,
  `terminal_env`, `model_config_overrides`, etc.);
- config includes a `datacollection_opt_in=false` toggle.

Local safety checks run before actions: `enable-command-antivirus` (command
scanning), PolicyGuardian / "Mango safety policy", URL policy checks, and an
MCP tool classifier (Proctor). Seen in strings such as
`[PolicyGuardian] Policy evaluation call failed`, `destination URL %s is
explicitly blocked by policy`, `Antivirus check failed`.

## OAuth Token Storage

- Primary storage is the **system keyring** via D-Bus Secret Service
  (`zalando/go-keyring`). Confirmed in logs:
  `ChainedAuth: authenticated via keyring (effective: keyring)`.
- `~/.config/antigravity/credential-user-scope` (17 B, `0600`) — scope marker
  selecting the keyring entry; updated on each launch. Does not contain the
  token itself.
- File fallback exists: `compositeTokenStorage` with `forceFileFromEnv`,
  `isKeyringBypassed`, `DefaultKeyringMarkerPath`, `disableKeyringWrites` —
  falls back to a file if the keyring is unavailable.
- ADC is supported: `application_default_credentials.json`, `adcAuth`,
  `gcloud auth application-default login`.

Keyring keys are stored on disk in `~/.local/share/keyrings/login.keyring`
(`0600`); it uses the gnome-keyring binary format, not plain text.

The profile in `~/.config/Antigravity IDE/` (`Cookies`, `Preferences`,
`User/globalStorage/state.vscdb`) belongs to the IDE rather than the CLI;
whether they share account-level auth was not verified from files.

## CLI Config

`~/.gemini/antigravity-cli/`:

- `settings.json` (`0600`) — selected model, permission allowlist,
  `trustedWorkspaces`, `allowNonWorkspaceAccess`;
- `history.jsonl` (`0600`), `conversations/*.db` (sqlite) — conversation history;
- `cache/default_project_id.txt` — `default-cli-project`;
- `cache/projects.json`, `cache/last_conversations.json` — projects and recent chats;
- `jetski_state.pbtxt` — onboarding state, `installation_uuid`;
- `installation_id`, `cli.log`, `log/cli-*.log`.

## Models

CLI flags (`agy --help`):

```
--model           Model to use for the session
--effort          low|medium|high|xhigh|max
--agent           Agent to use for the session
--mode            accept-edits|auto|plan
--add-dir, --continue, --conversation, --new-project,
--dangerously-skip-permissions, --json-schema, --input-format, --output-format
```

The model list is fetched from the server (`fetchAvailableModels`), not
hardcoded in the binary. Strings contain IDs and human-readable labels:

- `gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-argon`
  (with `-low`, `-medium`, `-high`, `-xhigh` suffixes);
- `gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.6-flash`, `gemini-3.5-flash`,
  `gemini-3.1-pro`, `gemini-3.1-ultra`, `gemini-2.5-pro`, `gemini-2.5-flash`;
- `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-sonnet-4-5`, `claude-opus-4-6`,
  `claude-haiku-*`;
- `gpt-oss-120b-maas`, `gpt-oss-20b-maas`;
- specialized: `gemini-3.8-flash-tts`, `gemini-omni-1.2-flash`, `lyria-3-pro-preview`,
  `gemini-2.5-flash-image`, `gemini-3.1-flash-image-preview`.

There is also an alias layer: logs show
`model alias "Claude Opus 4.6 (Thinking)" resolved to "Gemini 4 Neon (High)"`.
Tier and thinking level are separate fields (`MODEL_TIER_FLASH_LITE`,
`THINKING_LEVEL_MEDIUM`, `thinking_budget`).

## Quotas and Limits

Methods in proto `google.internal.cloud.code.v1internal.PredictionService`:

- `POST /v1internal:retrieveUserQuota` — request `RetrieveUserQuotaRequest{project}`,
  response `RetrieveUserQuotaResponse{buckets:[{remainingAmount, remainingFraction,
  resetTime, tokenType, modelId}]}`; `TokenType` = `TOKEN_TYPE_UNSPECIFIED`,
  `REQUESTS`, `WTUS`.
- `POST /v1internal:retrieveUserQuotaSummary` — `QuotaSummary`, including
  banked resets (`resetId`, `displayLabel`, `expireTime`, `claimable`,
  `remainingCount`, `bucketIds`).
- `POST /v1internal:claimBankedQuotaReset` — claim a banked quota reset.
- `POST /v1internal:fetchAvailableModels` — model entries may include `quotaInfo`
  (`remainingFraction`, `resetTime`) from `exa.codeium_common_pb.QuotaInfo`.
- `POST /v1internal:loadCodeAssist` — tier info: `currentTier`, `paidTier`,
  `allowedTiers`, `ineligibleTiers`.

Official CLI command without curl: `agy usage --json` (`--output-format text|json|stream-json`),
backed by `quota_manager.doRefreshQuota`.

## System Prompts

Assembled client-side from Go templates (`template__system_prompts__guidelines`,
`antigravity_identity`); full recovered text is in `antigravity/prompts.md`.
Some instructions and experiments come from the server, so the full final
prompt is not visible from local inspection alone.

## Verification

- `agy --help`, `file`, `sha256sum`, `readelf -S`.
- Binary string scanning (`mmap` + `find`), unpacking embedded JSON templates.
- Reading `settings.json`, `jetski_state.pbtxt`, `cache/*`, and CLI logs
  (any fields matching token/secret/key were redacted).

## Open Gaps

- Exact byte-level payload of `generateContent`/`streamGenerateContent` (later
  verified via local MITM proxy during `openai_proxy` development).
- Exact keyring entry attributes (`service`/`username`) were not present as a
  single explicit constant in binary strings and were established via Secret
  Service lookup.
