# codex-warden: plan

Implemented from this plan. `docs/spec.md` records the choices made where a fixture or the pinned Codex source forced one. M6's own-machine run is still Adam's.

Written Wed 2026-12-09, PT. Rule for every milestone: tests run only on the fixtures below. No real `~/.codex` is read by the build or by CI. Adam's own-machine run (M6) is his to do.

Labels as in spec.md: **[SRC]** from Codex source, **[REPORT]** from a public issue or third-party notes, **[INFERRED]** my guess.

## Fixtures

All are small hand-written JSONL files in `fixtures/` (synthetic: ids, paths and times invented, no real content). Each line keeps the real envelope `{"timestamp","type","payload"}`. Config fixtures are small TOML files with only the keys the tool reads. Anything marked synthetic is made up beyond the field names.

| # | File | What it holds | Real field shapes | Inferred / invented |
|---|---|---|---|---|
| F1 | `clean-workspace-write.jsonl` + `config-ww-onrequest.toml` | 1 `session_meta` (`originator: codex-tui`, `source: "cli"`), 2 `turn_context` with `approval_policy: "on-request"`, `sandbox_policy: {"type":"workspace-write","network_access":false,"exclude_slash_tmp":false,"exclude_tmpdir_env_var":false}`. Config: `sandbox_mode="workspace-write"`, `approval_policy="on-request"` | envelope, `session_meta`, `turn_context` keys [SRC] | ids, paths, cli_version |
| F2 | `orca-full-access.jsonl` (same config as F1) | `session_meta.originator: "orca_desktop"`; `turn_context` with `approval_policy: "never"`, `sandbox_policy: {"type":"danger-full-access"}` | the three policy values are quoted from [REPORT #59514](https://github.com/stablyai/orca/issues/59514) | `source` value (`"vscode"` guess), `cli_version` 0.174.0 copied from the issue |
| F3 | `approval-only.jsonl` | `workspace-write` + `"never"` | [SRC] | none beyond ids |
| F4 | `network-widened.jsonl` + `config-ww-nonet.toml` | `workspace-write` with `network_access: true`; config `[sandbox_workspace_write] network_access = false` | `network_access` [SRC]; config key [REPORT #59514] | none |
| F5 | `guardian-readonly.jsonl` | `source: {"subagent":{"other":"guardian"}}`, `thread_source: "guardian_review"`, `sandbox_policy: {"type":"read-only"}`, `approval_policy: "never"` | shape from [REPORT context-scope §7] and [SRC] | exact field set |
| F6 | `legacy-sandbox-mode.jsonl` | older style `turn_context` with `sandbox_policy: {"mode":"danger-full-access"}` and no `permission_profile` | none: **[INFERRED]** spelling, from memory | the whole spelling |
| F7 | `profile-only.jsonl` | `turn_context` with no `sandbox_policy`; `permission_profile: {"type":"managed",...}` plus `active_permission_profile: {"id":":danger-full-access"}` | `permission_profile` and `active_permission_profile` [SRC] | that a future writer omits `sandbox_policy` is a guess; the profile-only case is the fallback test |
| F8 | `mid-session-change.jsonl` | turn 1 `workspace-write`; later a `thread_settings_applied` event then turn 3 `turn_context` with `danger-full-access`/`never` | [SRC `ThreadSettingsSnapshot`] | turn ids |
| F9 | `tokens.jsonl` | 6 `token_count` events: one `info: null`, one all-zero `last_token_usage` (reset marker), four normal at known minutes | `info` shape [SRC], null and zero-reset behaviour [REPORT context-scope §4.1] | token numbers |
| F10 | `burst/` (8 files) | 8 sessions with `session_meta.timestamp` inside 40 s, 2 more 10 min later | file naming [SRC] | counts and times |
| F11 | `dup-meta-and-fork.jsonl` | same `session_meta` repeated 3x (resume pattern) and a child file whose record 2 is a copy of the parent's `session_meta` | [REPORT context-scope §2, §7] | exact order |
| F12 | `damaged.jsonl` | one invalid line, one string with U+2028 inside, a truncated final line | U+2028 note from [REPORT context-scope §1] | content |
| F13 | `old.jsonl.zst` (built at test time with the `zstd` binary from F2) | compressed copy of F2 | extension [SRC compression.rs] | skipped test if no zstd |
| F14 | `config-*.toml` set | (a) `default_permissions=":workspace"`; (b) `profile="ci"` with `[profiles.ci] sandbox_mode="read-only"`; (c) no config file; (d) `approval_policy={granular={...}}`; (e) old `approval_policy="untrusted"` | keys [SRC schema]/[docs] | (b) depends on the unresolved profile mechanism; (e) legacy value, tolerated |

A Codex `sessions/YYYY/MM/DD/` tree is built around them in a temp dir by the test script, with `CODEX_HOME` pointed at it.

## Milestones

Each ends in a command and an output that I check against the stated expectation before the next one starts.

**M0. Fixtures only (no tool code).** Write F1-F14 and an `expected/` folder with the expected `--json` per fixture. Proof: Adam skims fixtures against the spec tables; each fixture's JSON validates as JSONL (`python3 -c` one-liner per file, F12 excepted).

**M1. Read and normalise.** Walk `sessions/**`, parse lines (tolerate damage), read config keys. Proof: `codex-warden --all --json --codex-home fixtures/tree` lists all sessions with `effective` filled and `damaged` counted: F12 reports 2 bad lines and still parses the rest; F11 yields one session per file with one canonical `session_meta`; F14 set resolves as expected.

**M2. Compare and report.** Rank logic, findings, table, exit codes. Proof (exact expectations):
- F1 alone: no rows, exit 0.
- F2: one row `danger-full-access/never` vs `workspace-write/on-request`, `HIGH`, exit 1, `SANDBOX_BROADER` and `APPROVAL_LOOSER`.
- F3: `MEDIUM`, `APPROVAL_LOOSER` only. F4: `NETWORK_BROADER` only.
- F5 (guardian): no finding (narrower), exit 0. F6, F7: same finding as F2 (parsing fallbacks).
- F8: finding names the first broadest turn (turn 3). No config (F14c): exit 0, one-line note "no config; nothing to compare".
- `--expect-sandbox workspace-write --expect-approval on-request` with no config: F2 flagged.

**M3. Origin and lineage.** Show `originator`, `source`, parent id; `--originator orca_desktop` filter. Proof: F2 shows `orca_desktop`; F5 shows `guardian`; a child file in F11 shows its `parent_id`; the filter returns only F2.

**M4. Compressed files and hardening.** `.zst` via Python 3.14 stdlib or `zstd` binary; else skip with count; `--strict` exit 3; `--since`. Proof: F13 with zstd available matches F2's result; with zstd hidden from PATH on Python < 3.14, summary says "1 skipped (compressed)" and exit is 0 (or 3 with `--strict`). Run once on Python 3.11 and once on 3.13/3.14 (uvx `--python`).

**M5. Timeline and bursts.** Proof: `--timeline` on F9 prints 4 per-minute rows whose sum equals the four normal `last_token_usage.total_tokens` (null and zero records skipped); `--bursts` on `burst/` reports one window of 8 starts, none for the later 2; with `--burst-n 9` reports none.

**M6. Package and dogfood.** Single file, `pyproject.toml` entry point, README (spec's "what a flag means" caveat first), `uvx --from . codex-warden` smoke test, fixtures as the CI test. Proof: a clean venv with no packages installed runs the M2 checks; `pip download` + install shows zero dependencies. **Adam runs it once on his own machine** and reports (a) does it parse his files, (b) are the flags real. His files are never copied to me; any shape mismatch he sees becomes a new fixture with invented values. This is the only step that touches real rollouts and is the real test of the spec's assumptions.

## Risks the plan tests early

- **Field drift.** `sandbox_policy` is a compatibility field (spec). M2's F6/F7 prove the fallbacks; M6 proves reality.
- **False positives from deliberate overrides** (`--yolo`, a changed config). Proof by design: README wording and table footer; no milestone can prove users read it.
- **Compressed rollouts.** M4.
- **Name.** Re-check npm/PyPI/crates/GitHub for `codex-warden` on the day of the first publish.

## Not in this plan

Any repo, publish step, or code before approval. Outreach or posting (including on Orca #59514). Any other agent.
