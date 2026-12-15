# codex-warden: spec (draft for Adam's approval)

Written Wed 2026-12-09, PT. Status: spec only. No code, no repo. Sources were public pages only; no real session file or `~/.codex` was read on any machine.

Labels: **[SRC]** read in Codex source at the pinned commit. **[REPORT]** seen in a public issue or third-party notes (reverse-engineered, not OpenAI docs). **[INFERRED]** my guess, untested.

## Problem

Codex records what each session was actually allowed to do (sandbox and approval policy, per turn). The user's `~/.codex/config.toml` records what they asked for. An orchestrator or a CLI flag can override the config, so the two can differ without any warning. Orca #59514 is the case on file: a Claude parent in Full access starts Codex workers whose rollout shows `danger-full-access` + `approval_policy: never`, while `config.toml` says `workspace-write` ([issue](https://github.com/stablyai/orca/issues/59514)). Nothing on the machine lists such sessions after the fact.

Pitch: **audit what your Codex sessions were actually allowed to do.**

## Users

Developers who run many Codex sessions or workers (Orca, scripts, `codex exec`, IDE) and keep approvals on. Works for any launcher; Orca is one example, found through `originator`.

## What it does

1. Reads `$CODEX_HOME/sessions/**/rollout-*.jsonl` (default `~/.codex`), read-only, plus 4 keys of `config.toml`.
2. For each session, takes the effective policy from the broadest `turn_context` (sandbox rank, then approval rank, then network), and flags it when that turn is **broader** than the configured one: sandbox rank `read-only < workspace-write < external-sandbox < danger-full-access`; approval `untrusted < on-request < granular < never` ([INFERRED] single rank for `granular`; `untrusted` is stricter than `on-request` in the pinned `AskForApproval` comments). A **narrower sandbox suppresses** approval and network findings, so a read-only guardian with `approval_policy: never` does not fire. Narrower alone is not flagged.
3. A flag is "differs from config", not "wrong". A user may pass `--sandbox`/`--yolo` on purpose; the config can also have changed since the session. The output says so and prints the config file's mtime.
4. Optional view: per-session token timeline and session-start bursts.

## Pinned sources

Pinned commit: `openai/codex@bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b` (main, 2026-12-09). Links below use it. Short form `proto` = `codex-rs/protocol/src/protocol.rs`.

### Rollout fields (per JSONL line)

| Field | Shape | Status / source |
|---|---|---|
| line envelope | `{"timestamp": "<UTC, ms, Z>", "ordinal"?: int, "type": <tag>, "payload": {...}}` | [SRC recorder.rs `RolloutLineRef`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/rollout/src/recorder.rs#L2095-L2103); tag list [SRC rollout_payload.rs](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/history/src/rollout_payload.rs#L48-L95) |
| `session_meta.payload` | `id`, `session_id`, `timestamp`, `cwd`, `originator`, `cli_version`, `source`, `parent_thread_id?`, `forked_from_id?`, `agent_nickname?`, `agent_role?`, `agent_path?`, `thread_source?` | [SRC `SessionMeta`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/protocol.rs#L3622) |
| `source` | `"cli"`, `"vscode"`, `"exec"`, `"mcp"`, `{"custom":..}`, `{"subagent":{"thread_spawn":{parent_thread_id, depth, ...}}}`, `{"subagent":{"other":"guardian"}}` | [SRC `SessionSource`/`SubAgentSource`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/protocol.rs#L3315-L3414); examples [REPORT context-scope §2, §7](https://github.com/open-mercato/context-scope/blob/main/docs/format-codex.md) |
| `originator` | string. `orca_desktop` is quoted in the Orca issue; `codex-tui`, `Codex Desktop` in context-scope | [REPORT #59514](https://github.com/stablyai/orca/issues/59514), [REPORT context-scope](https://github.com/open-mercato/context-scope/blob/main/docs/format-codex.md) |
| `turn_context.payload.approval_policy` | `"untrusted"`, `"on-request"` (alias `on-failure`), `"never"`, or `{"granular":{sandbox_approval, rules, skill_approval, request_permissions, mcp_elicitations}}` | [SRC `AskForApproval`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/protocol.rs#L1165-L1190); `"never"` seen in [REPORT #59514](https://github.com/stablyai/orca/issues/59514) |
| `turn_context.payload.sandbox_policy` | `{"type":"danger-full-access"}`, `{"type":"read-only","network_access"?}`, `{"type":"external-sandbox","network_access"}`, `{"type":"workspace-write","writable_roots"?,"network_access","exclude_tmpdir_env_var","exclude_slash_tmp"}` | [SRC `SandboxPolicy`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/protocol.rs#L1252-L1297); real value `{"type":"danger-full-access"}` quoted in [REPORT #59514](https://github.com/stablyai/orca/issues/59514) (codex-cli 0.174.0) |
| `turn_context.payload.permission_profile` | `{"type":"managed","file_system":..,"network":..}` \| `{"type":"disabled"}` \| `{"type":"external","network":..}` | [SRC `PermissionProfile`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/models.rs#L424-L442) |
| `turn_context.payload.active_permission_profile` | `{"id": ":workspace" \| ":read-only" \| ":danger-full-access" \| "<custom>", "extends"?}` | [SRC](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/models.rs#L415-L462) |
| `turn_context.payload.{turn_id, cwd, model}` | strings | [SRC `TurnContextItem`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/protocol.rs#L3801-L3841) |
| `event_msg` / `thread_settings_applied` | `payload.thread_settings.{approval_policy, permission_profile, active_permission_profile, cwd, model}` | [SRC `ThreadSettingsSnapshot`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/protocol.rs#L2573-L2614) |
| `event_msg` / `token_count` | `payload.info` (null possible) = `{total_token_usage, last_token_usage, model_context_window}`; each usage = `input_tokens, cached_input_tokens, cache_write_input_tokens?, output_tokens, reasoning_output_tokens, total_tokens`; plus `payload.rate_limits` | [SRC `TokenCountEvent`/`TokenUsageInfo`/`TokenUsage`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/protocol.rs#L2649-L2757); persisted: [SRC policy.rs](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/rollout/src/policy.rs#L148-L156); one per model request [REPORT context-scope §4.1](https://github.com/open-mercato/context-scope/blob/main/docs/format-codex.md) |
| `token_usage_record` | per-response `usage`, `turn_token_usage`, `thread_token_usage`, `model?` | [SRC `TokenUsageRecord`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/protocol/src/protocol.rs#L2672). Not used in v1 (absent from the third-party corpus, so unproven on real files) |
| file name | `rollout-YYYY-MM-DDThh-mm-ss-<thread-uuid>[_<rollout-uuid>].jsonl`, under `sessions/YYYY/MM/DD/` (archived: flat `archived_sessions/`) | [SRC rollout_file_name.rs](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/rollout/src/rollout_file_name.rs#L52-L70), [recorder.rs](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/rollout/src/recorder.rs#L1556-L1557) |
| compression | files cold for 7+ days may become `rollout-*.jsonl.zst`. Fresh `codex exec` 0.177.4 writes plain `.jsonl`, not `.zst` | [SRC compression.rs](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/rollout/src/compression.rs#L26) (`MIN_ROLLOUT_AGE` 7 days at L373); verified on CLI 0.177.4 |

**Which policy field to trust.** At this commit the runtime keeps only `permission_profile`; `sandbox_policy` is written to the wire *for older readers* and the writer derives it from the profile ([SRC rollout_payload.rs `serialize_turn_context`](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/history/src/rollout_payload.rs#L202-L245)). Codex comments say the runtime honors `permission_profile` and that `active_permission_profile` is a display sidecar. v1 still uses this read order, so a profile-only file resolves when `sandbox_policy` is absent: known builtin `active_permission_profile.id` (`:read-only`, `:workspace`, `:danger-full-access`) > `sandbox_policy.type` (or `mode`) > `permission_profile`. `permission_profile.type = "disabled"` is full access (`danger-full-access`); that mapping is confirmed by `PermissionProfile::to_legacy_sandbox_policy` in the pinned `models.rs`, not a guess. A managed unrestricted filesystem with network `enabled` is also full access. Older files may use `sandbox_policy.mode` instead of `type` [INFERRED, from memory]; v1 still accepts both. Real Codex CLI 0.177.4 `codex exec` rollouts use `sandbox_policy.type` and do not write `mode` or `active_permission_profile`. When both `sandbox_policy` and a managed `permission_profile` are present, `sandbox_policy` wins: a workspace-write turn can carry a managed profile whose only entry is `read`. A custom profile id is compared to `default_permissions` as a string (`PROFILE_MISMATCH`) and does not invent a sandbox rank.

### Config fields (`$CODEX_HOME/config.toml`, only these keys are read)

| Key | Values | Status / source |
|---|---|---|
| `sandbox_mode` | `read-only` \| `workspace-write` \| `danger-full-access` | [SRC schema](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/core/config.schema.json), [docs](https://developers.openai.com/codex/config-reference) |
| `approval_policy` | `on-request` \| `never` \| `{granular = {...}}` (`untrusted` unsupported, `on-failure` deprecated per docs; old values may still sit in a user's file) | [docs](https://developers.openai.com/codex/config-reference) |
| `sandbox_workspace_write.network_access` | bool | [REPORT #59514](https://github.com/stablyai/orca/issues/59514) quotes it; [docs](https://developers.openai.com/codex/config-reference) list `sandbox_workspace_write.*` |
| `default_permissions` | `:read-only` \| `:workspace` \| `:danger-full-access` \| custom name with `[permissions.<name>]`. Don't combine with `sandbox_mode` | [docs](https://developers.openai.com/codex/config-reference). Custom names compare by id only |
| `profile` + `[profiles.<name>]` | selected profile may set `approval_policy`, `sandbox_mode` | [SRC schema](https://github.com/openai/codex/blob/bd7e23d85fa559dd5f9d0017dd03bc2a5f639d1b/codex-rs/core/config.schema.json) says a `profiles` map; the live docs page instead describes `$CODEX_HOME/<name>.config.toml` profile files. **Conflict, unresolved**: v1 reads the `profiles` map and warns if `profile` is set but not found |
| project `.codex/config.toml`, managed/MDM requirements | | Not read in v1. A project or admin layer can change the effective setting, so "configured" may be incomplete [SRC-doc: docs say trusted projects load `.codex/config.toml`] |
| unset keys | Codex's own default | Unknown to me. Unset => no expectation, no flag, unless `--expect-sandbox/--expect-approval` is passed |

`config.toml` can hold secrets (e.g. MCP env values). The tool reads the keys above and prints none of the rest. It never opens `auth.json`.

## Name

**`codex-warden`** (command `codex-warden`). `warden` itself is taken on npm, PyPI and crates.io (all returned 200). `codex-warden` returned 404 on all three. One GitHub repo with that name exists (`RPD123-byte/codex-warden`, 0 stars, no description, last push 2026-08-09; purpose unknown). Closest prior art is about disk and token burn, not permissions: `relux-works/codex-rollout-audit`, `LydiaTools/codex-rollout-audit`. Fallback if the name feels risky: `codex-permdrift` (free on all four as of 2026-12-09).

## Language and install

**Python 3.11+, one file, standard library only.** Run with `uvx --from git+https://github.com/adamlocalis/codex-warden codex-warden`, `pipx run --spec git+https://github.com/adamlocalis/codex-warden codex-warden`, or `python3 codex_warden.py`. Not published to PyPI.
- Python is on nearly every dev machine; `uvx` fetches a suitable Python itself, which covers macOS system Python 3.9.
- `tomllib` (3.11+) and `json` are stdlib, so zero dependencies, nothing to audit. A Node version would need a TOML parser; Node has none built in.
- Cost: `.jsonl.zst` needs Python 3.14 (`compression.zstd`) or a `zstd` binary on PATH. Otherwise those files are listed as "skipped (compressed)" and the run says how many.

## Output

Human table (default), one row per flagged session, sorted by severity then time. A `+net` suffix on the effective column means the finding is `NETWORK_BROADER` (the sandbox and approval strings can match):

The SESSION column is the last 12 hex digits of the session id, which is also the tail of the rollout filename. UUIDv7 ids share a time prefix, so the first 8 characters collide. The config-mtime sentence is printed only when a listed session started before that mtime.

```
SESSION       START (local)   ORIGIN            CWD            EFFECTIVE                   CONFIGURED                SEV
f217951a3589  12-09 14:02     orca_desktop      ~/code/app     danger-full-access/never    workspace-write/on-request HIGH
...
42 sessions, 3 flagged (1 HIGH), 1 skipped (compressed). Config mtime 2026-11-02: older sessions may predate it.
```

`--json`: one object, `{"tool_version", "codex_home", "config": {"sandbox_mode", "approval_policy", "network_access", "default_permissions", "profile", "mtime", "present", "warnings"}, "filters", "sessions": [{"id", "file", "start", "originator", "source", "parent_id", "cwd", "cli_version", "origin", "effective": {"sandbox", "approval", "network", "first_turn_id", "broadest_turn_id"}, "findings": [{"code", "severity", "detail"}], "bad_lines"}], "skipped": [...], "unparseable_lines"}`. `origin` is the short label used in the table (subagent `other` / nickname / role, else `originator`). Finding codes: `SANDBOX_BROADER`, `APPROVAL_LOOSER`, `NETWORK_BROADER`, `PROFILE_MISMATCH`. Severity: HIGH = the broadest turn is `danger-full-access` with `never`; MEDIUM = any other widening. `NETWORK_BROADER` is not also emitted when the sandbox rank itself already widened. `--timeline` adds `timeline`; `--bursts` adds `bursts`.
Flags: `--since <date|7d>`, `--originator <str>`, `--all` (show clean rows too), `--codex-home`, `--expect-sandbox`, `--expect-approval`, `--timeline`, `--bursts [--burst-n 5 --burst-window 60s]`, `--strict`.

Optional views:
- `--timeline`: per session, per-minute sum of `last_token_usage.total_tokens` from `token_count` events (skip `info: null` and all-zero reset markers [REPORT context-scope §4.1]). Totals come from summing requests, not from `total_token_usage` deltas, because resume and compaction break those [REPORT]. Forked sub-agent files may repeat parent history; handling is [INFERRED] (skip records before `subagent_history_start_ordinal` when present).
- `--bursts`: start time of each session = first `session_meta.timestamp` of the file; report any window with N+ starts (default 5 in 60 s; the numbers are my guess, Orca #56795 saw 7 to 13 per minute). Resumes are not counted in v1: a resume re-emits `session_meta` in some files [REPORT context-scope §2], which is not a reliable signal.

## Exit codes

`0` ran, no findings. `1` ran, at least one finding. `2` could not run (no sessions dir, bad flag, unreadable config path). With `--strict`, `3` if any file was skipped or unparseable and there were no findings. Unparseable lines never crash the run; they are counted.

## Out of scope

Approval inbox or answering prompts; Claude Code or other agents; GUI; hosted service or upload; blocking or changing permissions; reading prompt text, tool output or `auth.json`; project-level and managed config layers; telling the user which launcher caused the difference (only `originator`/`source` are shown as hints); Windows paths beyond using `pathlib` [INFERRED: untested].

## v1 notes

- `on-failure` is the serde alias of `on-request` at the pinned commit. v1 stores and prints it as `on-request`.
- `granular` stays one rank between `on-request` and `never`. The source treats each granular flag separately (`true` auto-allows that category, `false` auto-rejects it), so a granular policy can be stricter or looser than `on-request` depending on the flags. v1 does not compare those flags.
- Sessions are judged by one broadest `turn_context`, not by mixing the loosest approval from one turn with the widest sandbox from another. `thread_settings_applied` is parsed and ignored for the comparison; the next `turn_context` carries the policy (F8).
- The first `session_meta` in a file is canonical. Later copies (resume, or a parent's meta repeated inside a child file) do not replace it.
- `.jsonl` lines are split on `\n` only, so a U+2028 inside a string does not break the line.
- `archived_sessions/` is scanned in addition to `sessions/`.
- `[profiles.<name>]` is what v1 reads, matching the pinned `config.schema.json`. `$CODEX_HOME/<name>.config.toml` files are not read. A `profile` value missing from the map produces a warning and leaves the top-level keys in place.
- Unset config keys are not an expectation. `--expect-sandbox` and `--expect-approval` override the resolved values.
- Checked against real Codex CLI 0.177.4 `codex exec` sessions (invented fixtures `fixtures/exec-01774` copy the shape, not the files). `sandbox_policy` uses the key `type`, not `mode`. Exec does not write `active_permission_profile`. New sessions are plain `.jsonl`, not `.zst`. With no user config, exec ran `read-only` / `on-request`. With `workspace-write` / `on-request` in config, exec kept `on-request` and did not force `never`; only a session that actually ran `danger-full-access` / `never` was broader.

## Open questions

1. Codex default sandbox/approval when the config sets nothing: `codex exec` 0.177.4 with no user config ran `read-only` / `on-request`. v1 still treats an unset key as "no expectation", so a missing `config.toml` does not flag that default. Other surfaces are unverified.
2. Profile mechanism conflict (`[profiles.x]` map vs `<name>.config.toml` files).
3. Cold rollouts may still become `.jsonl.zst` after 7 days. A fresh `codex exec` 0.177.4 session does not. zstd stays a fallback, not the path for new files.
4. Do third-party launchers other than Orca override the policy per turn in the same way? Only Orca #59514 is on file. `codex exec` 0.177.4 did not.
5. Permission to show session ids/cwd in `--json` output that users might paste into issues: default prints cwd; consider `--redact`.
