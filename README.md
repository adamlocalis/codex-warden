# codex-warden

Audit what your Codex sessions were actually allowed to do.

codex-warden is a permissions audit for the OpenAI Codex CLI. It reads rollout files under `~/.codex/sessions` and `config.toml`, then compares each session's sandbox and approval policy with the permissions that config asked for. A session whose effective sandbox was `danger-full-access` and whose approval policy was `never`, including one started with `--yolo` or `--dangerously-bypass-approvals-and-sandbox`, is flagged when the config asked for less.

A flag means the session differs from your config, not that something is wrong. You may have passed those flags on purpose, and the config file may have changed since the session ran. The report prints the config file's modification time when a listed session started before it. It works with any launcher. `originator` and `source` are shown as hints only.

## Why

Orchestrators and other launchers that start the OpenAI Codex CLI for you, including multi-agent tools, desktop apps, and CI, can run a session with a broader sandbox or approval policy than `config.toml` asks for. The config file alone does not show that. In the Orca desktop app, [issue 59514](https://github.com/stablyai/orca/issues/59514) reported that cross-agent Codex workers inherited the parent chat's Full access and ignored Codex's own permission setting. The fix landed in [pull request 59561](https://github.com/stablyai/orca/pull/59561) and shipped in Orca v1.4.309 (Dec 13, 2026). codex-warden lets you check past sessions from any launcher, including runs from before a fix like that. It reads local rollout files and `config.toml` only, and it sends nothing anywhere.

**Tested against:** real Codex CLI 0.177.4 `codex exec` sessions on Dec 14, 2026; only the danger-full-access/never session was flagged. The invented-value replica is `fixtures/exec-01774`.

## Install

Python 3.11 or newer. No runtime dependencies. This package is not published to PyPI.

From a checkout:

```bash
uvx --from . codex-warden --help
pipx install .
python3 codex_warden.py --help
```

From the git repository:

```bash
uvx --from git+https://github.com/adamlocalis/codex-warden codex-warden
pipx run --spec git+https://github.com/adamlocalis/codex-warden codex-warden
```

## Usage

```bash
codex-warden
codex-warden --all
codex-warden --json
codex-warden --since 7d --originator orca_desktop
codex-warden --expect-sandbox workspace-write --expect-approval on-request
codex-warden --timeline
codex-warden --bursts --burst-n 5 --burst-window 60s
codex-warden --codex-home ~/.codex
codex-warden --strict
```

By default the home is `$CODEX_HOME` or `~/.codex`. The tool reads `sessions/**/rollout-*.jsonl` (and `archived_sessions/`) plus these config keys: `sandbox_mode`, `approval_policy`, `sandbox_workspace_write.network_access`, `default_permissions`, and `profile` / `[profiles.<name>]`. It does not print anything else from the file, and it never opens `auth.json`.

Unset keys are not an expectation, so nothing is flagged for them. `--expect-sandbox` and `--expect-approval` supply an expectation when you want one. A sandbox that is narrower than the config suppresses approval and network findings, which keeps read-only reviewer threads quiet even when their approval policy is `never`.

Compressed `rollout-*.jsonl.zst` files are read with the Python 3.14 `compression.zstd` module or a `zstd` binary on `PATH`. Otherwise they are counted as skipped.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Ran, no findings |
| 1 | Ran, at least one finding |
| 2 | Could not run (no sessions directory, bad flag, unreadable config) |
| 3 | `--strict`, and a file was skipped or unparseable, and there were no findings |

## Example

Times in the table are local. This sample was captured with `TZ=UTC`. SESSION is the last 12 hex digits of the session id. The config-mtime warning is printed only when a listed session started before the config file's modification time. Git does not preserve that time, so a fresh checkout can show a different date or add the warning. The fixture config used here was stamped `2026-11-02`, and every session in the sample started after that, so the warning is absent.

```bash
TZ=UTC python3 codex_warden.py --codex-home fixtures/tree
```

```
SESSION       START (local)  ORIGIN        CWD                      EFFECTIVE                 CONFIGURED                  SEV
222222222222  12-09 22:05    orca_desktop  /home/dev/code/orca-app  danger-full-access/never  workspace-write/on-request  HIGH
666666666666  12-09 22:09    codex-tui     /home/dev/code/app       danger-full-access/never  workspace-write/on-request  HIGH
777777777777  12-09 22:10    codex-tui     /home/dev/code/app       danger-full-access/never  workspace-write/on-request  HIGH
888888888888  12-09 22:11    codex-tui     /home/dev/code/app       danger-full-access/never  workspace-write/on-request  HIGH
333333333333  12-09 22:06    codex-tui     /home/dev/code/app       workspace-write/never     workspace-write/on-request  MEDIUM
22 sessions, 5 flagged (4 HIGH), 0 skipped (compressed), 2 unparseable lines.
```

The process exits `1` because there are findings. `fixtures/tree` is synthetic: invented ids, paths, and times, built from the field shapes in `docs/spec.md`.

`fixtures/example` is the same shape as the Orca case (full access and `never`, against `workspace-write` / `on-request`):

```bash
TZ=UTC python3 codex_warden.py --json --codex-home fixtures/example
```

```json
{
  "tool_version": "0.1.0",
  "codex_home": "/workspace/fixtures/example",
  "config": {
    "sandbox_mode": "workspace-write",
    "approval_policy": "on-request",
    "network_access": null,
    "default_permissions": null,
    "profile": null,
    "mtime": "2026-11-02T12:00:00Z",
    "present": true,
    "warnings": []
  },
  "filters": {
    "since": null,
    "originator": null
  },
  "sessions": [
    {
      "id": "22222222-2222-4222-8222-222222222222",
      "file": "sessions/2026/12/09/rollout-2026-12-09T22-05-00-22222222-2222-4222-8222-222222222222.jsonl",
      "start": "2026-12-09T22:05:00.000Z",
      "originator": "orca_desktop",
      "source": "vscode",
      "parent_id": null,
      "cwd": "/home/dev/code/orca-app",
      "cli_version": "0.174.0",
      "origin": "orca_desktop",
      "effective": {
        "sandbox": "danger-full-access",
        "approval": "never",
        "network": true,
        "first_turn_id": "turn-f2-1",
        "broadest_turn_id": "turn-f2-1"
      },
      "findings": [
        {
          "code": "SANDBOX_BROADER",
          "detail": "sandbox danger-full-access is broader than workspace-write (turn turn-f2-1)",
          "severity": "HIGH"
        },
        {
          "code": "APPROVAL_LOOSER",
          "detail": "approval never is looser than on-request (turn turn-f2-1)",
          "severity": "HIGH"
        }
      ],
      "bad_lines": 0
    }
  ],
  "skipped": [],
  "unparseable_lines": 0
}
```

`codex_home` is the absolute path passed to `--codex-home` (this checkout lived at `/workspace`). Finding codes are `SANDBOX_BROADER`, `APPROVAL_LOOSER`, `NETWORK_BROADER`, and `PROFILE_MISMATCH`. Severity `HIGH` means the broadest turn is `danger-full-access` with `never`. Anything else that widened is `MEDIUM`. `--timeline` adds a `timeline` array of per-minute token sums. `--bursts` adds a `bursts` array.

## What it does not do

No approval inbox, no Claude Code support, no GUI, and no hosted service. It does not block or change permissions, and it does not read prompt text, tool output, or `auth.json`.

## Your own sessions

A check against Codex CLI 0.177.4 `codex exec` is recorded in `docs/spec.md`. The fixtures in `fixtures/exec-01774` copy that shape with invented values. Further real rollout files stay on your machine.
