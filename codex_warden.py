#!/usr/bin/env python3
"""Audit what your Codex sessions were actually allowed to do.

Reads Codex rollout JSONL and config.toml, and flags sessions whose effective
sandbox or approval was broader than the config. A flag means the session
differs from the config, not that the session was wrong.

Standard library only. Python 3.11+.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "0.1.0"

# Broader (higher rank) is what we flag. read-only reviewers are narrower.
SANDBOX_RANK = {
    "read-only": 0,
    "workspace-write": 1,
    "external-sandbox": 2,
    "danger-full-access": 3,
}
# untrusted is stricter than on-request (Codex UnlessTrusted). granular is one
# step, not a per-flag compare: true auto-allows and false auto-rejects.
APPROVAL_RANK = {
    "untrusted": 0,
    "on-request": 1,
    "granular": 2,
    "never": 3,
}
PROFILE_SANDBOX = {
    ":read-only": "read-only",
    ":workspace": "workspace-write",
    ":danger-full-access": "danger-full-access",
}
USAGE_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)
UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


class CliError(Exception):
    """A problem that stops the run (exit 2)."""


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return 0 if code is None else int(code)
    try:
        report = build_report(args)
    except CliError as exc:
        print(f"codex-warden: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print_human(report, args)
    return exit_code(report, args.strict)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-warden",
        description="Audit what your Codex sessions were actually allowed to do.",
    )
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument("--all", action="store_true", help="include sessions with no findings")
    parser.add_argument("--codex-home", type=Path, default=None, help="default: $CODEX_HOME or ~/.codex")
    parser.add_argument("--since", help="only sessions starting at or after this date, or Nd")
    parser.add_argument("--originator", help="only sessions with this originator")
    parser.add_argument("--expect-sandbox", choices=sorted(SANDBOX_RANK), help="sandbox to compare against")
    parser.add_argument(
        "--expect-approval",
        choices=["untrusted", "on-request", "on-failure", "granular", "never"],
        help="approval to compare against",
    )
    parser.add_argument("--timeline", action="store_true", help="per-minute token totals")
    parser.add_argument("--bursts", action="store_true", help="windows with many session starts")
    parser.add_argument("--burst-n", type=int, default=5, help="starts required in a burst (default 5)")
    parser.add_argument("--burst-window", default="60s", help="burst window, e.g. 60s or 2m")
    parser.add_argument("--strict", action="store_true", help="exit 3 when a file was skipped or unparseable and nothing was flagged")
    return parser


def build_report(args: argparse.Namespace) -> dict:
    if args.burst_n < 1:
        raise CliError("--burst-n must be >= 1")
    window = parse_window(args.burst_window)
    now = datetime.now(timezone.utc)
    since = parse_since(args.since, now) if args.since else None
    home = codex_home(args.codex_home)
    sessions_dir = home / "sessions"
    if not sessions_dir.is_dir():
        raise CliError(f"no sessions directory: {sessions_dir}")
    config = load_config(home / "config.toml")
    apply_expectations(config, args)

    sessions = []
    skipped = []
    for path in rollout_paths(home):
        loaded = load_rollout(home, path)
        if loaded.get("skipped"):
            skipped.append({"file": loaded["file"], "reason": loaded["reason"]})
            continue
        sessions.append(loaded)

    sessions = [
        session
        for session in sessions
        if keep_session(session, since, args.originator)
    ]
    comparable = expectations_set(config)
    for session in sessions:
        annotate(session, config, comparable)

    sessions.sort(key=sort_key)
    report = {
        "tool_version": VERSION,
        "codex_home": str(home),
        "config": config,
        "filters": {
            "since": args.since,
            "originator": args.originator,
        },
        "sessions": sessions,
        "skipped": skipped,
        "unparseable_lines": sum(session["bad_lines"] for session in sessions),
    }
    if args.timeline:
        report["timeline"] = timeline_rows(sessions)
    if args.bursts:
        report["bursts"] = burst_rows(sessions, args.burst_n, window)
        report["burst_window_seconds"] = window
        report["burst_n"] = args.burst_n
    report["sessions"] = [public_session(session) for session in report["sessions"]]
    return report


def codex_home(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit.expanduser().resolve()
    env = os.environ.get("CODEX_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".codex").resolve()


def rollout_paths(home: Path) -> list[Path]:
    roots = [home / "sessions"]
    archived = home / "archived_sessions"
    if archived.is_dir():
        roots.append(archived)
    found = []
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            name = path.name
            if name.startswith("rollout-") and (name.endswith(".jsonl") or name.endswith(".jsonl.zst")):
                found.append(path)
    found.sort()
    return found


def load_config(path: Path) -> dict:
    config = {
        "sandbox_mode": None,
        "approval_policy": None,
        "network_access": None,
        "default_permissions": None,
        "profile": None,
        "mtime": None,
        "present": False,
        "warnings": [],
    }
    if not path.exists():
        config["warnings"].append("no config; nothing to compare")
        return config
    if not path.is_file():
        raise CliError(f"unreadable config: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(f"unreadable config: {path}: {exc}") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise CliError(f"unreadable config: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CliError(f"unreadable config: {path}")
    config["present"] = True
    config["mtime"] = mtime_iso(path)
    sandbox = clean_sandbox(data.get("sandbox_mode"), config["warnings"], "sandbox_mode")
    approval = clean_approval(data.get("approval_policy"), config["warnings"], "approval_policy")
    network = None
    workspace = data.get("sandbox_workspace_write")
    if isinstance(workspace, dict) and "network_access" in workspace:
        network = bool(workspace.get("network_access"))
    default_permissions = data.get("default_permissions")
    if not isinstance(default_permissions, str) or not default_permissions:
        default_permissions = None
    profile_name = data.get("profile")
    if not isinstance(profile_name, str) or not profile_name:
        profile_name = None
    profiles = data.get("profiles") if isinstance(data.get("profiles"), dict) else {}
    if profile_name:
        chosen = profiles.get(profile_name)
        if isinstance(chosen, dict):
            if "sandbox_mode" in chosen:
                sandbox = clean_sandbox(chosen.get("sandbox_mode"), config["warnings"], "profiles sandbox_mode")
            if "approval_policy" in chosen:
                approval = clean_approval(
                    chosen.get("approval_policy"), config["warnings"], "profiles approval_policy"
                )
        else:
            config["warnings"].append(
                f"profile {profile_name!r} is set but not found in [profiles]"
            )
    if default_permissions in PROFILE_SANDBOX:
        mapped = PROFILE_SANDBOX[default_permissions]
        if sandbox and sandbox != mapped:
            config["warnings"].append(
                "sandbox_mode and default_permissions are both set; using default_permissions"
            )
        sandbox = mapped
    config["sandbox_mode"] = sandbox
    config["approval_policy"] = approval
    config["network_access"] = network
    config["default_permissions"] = default_permissions
    config["profile"] = profile_name
    if not expectations_set(config):
        config["warnings"].append(
            "config sets no sandbox, approval, network, or default_permissions; nothing to compare"
        )
    return config


def apply_expectations(config: dict, args: argparse.Namespace) -> None:
    if args.expect_sandbox:
        config["sandbox_mode"] = args.expect_sandbox
        config["warnings"].append("sandbox expectation overridden by --expect-sandbox")
    if args.expect_approval:
        config["approval_policy"] = normalize_approval(args.expect_approval)
        config["warnings"].append("approval expectation overridden by --expect-approval")
    # Flags give us something to compare, so drop the "nothing to compare" notes.
    if args.expect_sandbox or args.expect_approval:
        config["warnings"] = [
            warning
            for warning in config["warnings"]
            if "nothing to compare" not in warning
        ]


def expectations_set(config: dict) -> bool:
    if config["sandbox_mode"] or config["approval_policy"]:
        return True
    if config["network_access"] is not None:
        return True
    if config["default_permissions"]:
        return True
    return False


def clean_sandbox(value, warnings: list[str], label: str):
    if value is None:
        return None
    if not isinstance(value, str):
        warnings.append(f"{label} is not a string; ignoring it")
        return None
    if value not in SANDBOX_RANK:
        warnings.append(f"{label} {value!r} is not a known sandbox; ignoring it")
        return None
    return value


def clean_approval(value, warnings: list[str], label: str):
    if value is None:
        return None
    normalized = normalize_approval(value)
    if normalized is None:
        warnings.append(f"{label} {value!r} is not a known approval; ignoring it")
    return normalized


def normalize_approval(value):
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "on-failure":
            return "on-request"
        if text in APPROVAL_RANK:
            return text
        return None
    if isinstance(value, dict) and (
        "granular" in value or "sandbox_approval" in value or "rules" in value
    ):
        return "granular"
    return None


def mtime_iso(path: Path) -> str:
    stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).replace(microsecond=0)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def load_rollout(home: Path, path: Path) -> dict:
    rel = path.relative_to(home).as_posix()
    if path.name.endswith(".jsonl.zst"):
        text = decompress_zst(path)
        if text is None:
            return {"skipped": True, "file": rel, "reason": "compressed"}
    else:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {"skipped": True, "file": rel, "reason": f"unreadable: {exc}"}
    return parse_rollout(rel, path.name, text)


def decompress_zst(path: Path) -> str | None:
    try:
        from compression import zstd
    except ImportError:
        zstd = None
    if zstd is not None:
        try:
            return zstd.decompress(path.read_bytes()).decode("utf-8", errors="replace")
        except Exception:
            return None
    exe = shutil.which("zstd")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "-dc", "--", str(path)],
            check=False,
            capture_output=True,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


def parse_rollout(rel: str, filename: str, text: str) -> dict:
    meta = None
    turns = []
    bad_lines = 0
    tokens = []
    start_ordinal = None
    for raw in text.split("\n"):
        line = raw[:-1] if raw.endswith("\r") else raw
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad_lines += 1
            continue
        if not isinstance(obj, dict):
            bad_lines += 1
            continue
        ordinal = obj.get("ordinal")
        if not isinstance(ordinal, int):
            ordinal = None
        payload = obj.get("payload")
        kind = obj.get("type")
        if kind == "session_meta" and isinstance(payload, dict) and meta is None:
            meta = payload
            if isinstance(payload.get("subagent_history_start_ordinal"), int):
                start_ordinal = payload["subagent_history_start_ordinal"]
            continue
        if kind == "turn_context" and isinstance(payload, dict):
            turns.append(extract_turn(payload))
            continue
        if kind == "event_msg" and isinstance(payload, dict) and payload.get("type") == "token_count":
            counted = token_total(payload, ordinal, start_ordinal)
            if counted is not None:
                tokens.append({"timestamp": obj.get("timestamp"), "tokens": counted})
    session_id = None
    if meta is not None:
        if isinstance(meta.get("id"), str) and meta["id"]:
            session_id = meta["id"]
        elif isinstance(meta.get("session_id"), str) and meta["session_id"]:
            session_id = meta["session_id"]
    if session_id is None:
        found = UUID_RE.findall(filename)
        session_id = found[0] if found else filename
    broadest = broadest_turn(turns)
    return {
        "id": session_id,
        "file": rel,
        "start": meta.get("timestamp") if meta else None,
        "originator": meta.get("originator") if meta else None,
        "source": meta.get("source") if meta else None,
        "parent_id": parent_id(meta) if meta else None,
        "cwd": meta.get("cwd") if meta else None,
        "cli_version": meta.get("cli_version") if meta else None,
        "origin": origin_label(meta) if meta else "",
        "effective": effective_block(turns, broadest),
        "findings": [],
        "bad_lines": bad_lines,
        "_tokens": tokens,
        "_profile_id": broadest.get("profile_id") if broadest else None,
    }


def extract_turn(payload: dict) -> dict:
    approval = normalize_approval(payload.get("approval_policy"))
    turn_id = payload.get("turn_id") if isinstance(payload.get("turn_id"), str) else None
    profile_id = None
    active = payload.get("active_permission_profile")
    if isinstance(active, dict) and isinstance(active.get("id"), str) and active["id"]:
        profile_id = active["id"]
    sandbox_policy = payload.get("sandbox_policy")
    policy_kind = None
    policy_network = None
    if isinstance(sandbox_policy, dict):
        kind = sandbox_policy.get("type") or sandbox_policy.get("mode")
        if isinstance(kind, str) and kind:
            policy_kind = kind
        if "network_access" in sandbox_policy:
            policy_network = network_value(sandbox_policy.get("network_access"))
    elif isinstance(sandbox_policy, str) and sandbox_policy:
        policy_kind = sandbox_policy
    profile_sandbox, profile_network = sandbox_from_profile(payload.get("permission_profile"))
    # A known builtin id is a label. Otherwise sandbox_policy wins over the
    # profile body: exec 0.177.4 writes type=workspace-write next to a managed
    # profile whose entries are only read, and it omits active_permission_profile.
    sandbox = PROFILE_SANDBOX.get(profile_id) if profile_id else None
    if sandbox is None:
        sandbox = policy_kind or profile_sandbox
    if policy_network is not None:
        network = policy_network
    elif profile_network is not None:
        network = profile_network
    elif sandbox == "danger-full-access":
        network = True
    elif policy_kind in {"read-only", "workspace-write", "external-sandbox"}:
        network = False
    else:
        network = None
    return {
        "turn_id": turn_id,
        "sandbox": sandbox,
        "approval": approval,
        "network": network,
        "profile_id": profile_id,
    }


def sandbox_from_profile(profile):
    if not isinstance(profile, dict):
        return None, None
    kind = profile.get("type")
    network = network_value(profile.get("network")) if "network" in profile else None
    if kind == "disabled":
        return "danger-full-access", True if network is None else network
    if kind == "external":
        return "external-sandbox", False if network is None else network
    if kind == "managed" or (kind is None and ("file_system" in profile or "network" in profile)):
        filesystem = profile.get("file_system") if isinstance(profile.get("file_system"), dict) else {}
        fs_type = filesystem.get("type")
        if fs_type == "unrestricted":
            if network is True:
                return "danger-full-access", True
            if network is False:
                return "external-sandbox", False
            return None, network
        entries = filesystem.get("entries") if isinstance(filesystem.get("entries"), list) else []
        has_write = any(
            isinstance(entry, dict) and str(entry.get("access", "")).lower() == "write"
            for entry in entries
        )
        if fs_type == "restricted" or entries or kind == "managed":
            sandbox = "workspace-write" if has_write else "read-only"
            return sandbox, False if network is None else network
    return None, network


def network_value(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"enabled", "true", "on"}:
            return True
        if text in {"restricted", "disabled", "false", "off"}:
            return False
    if isinstance(value, dict) and "enabled" in value:
        return bool(value.get("enabled"))
    return None


def broadest_turn(turns: list[dict]) -> dict | None:
    chosen = None
    chosen_key = None
    for turn in turns:
        key = (
            SANDBOX_RANK.get(turn["sandbox"], -1),
            APPROVAL_RANK.get(turn["approval"], -1),
            1 if turn["network"] is True else 0,
        )
        if chosen is None or key > chosen_key:
            chosen = turn
            chosen_key = key
    return chosen


def effective_block(turns: list[dict], broadest: dict | None) -> dict:
    first = next((turn["turn_id"] for turn in turns if turn.get("turn_id")), None)
    if broadest is None:
        return {
            "sandbox": None,
            "approval": None,
            "network": None,
            "first_turn_id": first,
            "broadest_turn_id": None,
        }
    return {
        "sandbox": broadest["sandbox"],
        "approval": broadest["approval"],
        "network": broadest["network"],
        "first_turn_id": first,
        "broadest_turn_id": broadest.get("turn_id"),
    }


def parent_id(meta: dict):
    parent = meta.get("parent_thread_id")
    if isinstance(parent, str) and parent:
        return parent
    source = meta.get("source")
    if isinstance(source, dict):
        sub = source.get("subagent")
        if isinstance(sub, dict):
            spawn = sub.get("thread_spawn")
            if isinstance(spawn, dict) and isinstance(spawn.get("parent_thread_id"), str):
                return spawn["parent_thread_id"]
    return None


def origin_label(meta: dict) -> str:
    source = meta.get("source")
    if isinstance(source, dict):
        sub = source.get("subagent")
        if isinstance(sub, dict):
            other = sub.get("other")
            if isinstance(other, str) and other:
                return other
            spawn = sub.get("thread_spawn")
            if isinstance(spawn, dict):
                for key in ("agent_nickname", "agent_role"):
                    value = spawn.get(key)
                    if isinstance(value, str) and value:
                        return value
                return "subagent"
        custom = source.get("custom")
        if isinstance(custom, str) and custom:
            return custom
    if meta.get("thread_source") == "guardian_review":
        return "guardian"
    originator = meta.get("originator")
    if isinstance(originator, str) and originator:
        return originator
    if isinstance(source, str) and source:
        return source
    return ""


def token_total(payload: dict, ordinal, start_ordinal):
    if start_ordinal is not None and isinstance(ordinal, int) and ordinal < start_ordinal:
        return None
    info = payload.get("info")
    if not isinstance(info, dict):
        return None
    last = info.get("last_token_usage")
    if not isinstance(last, dict) or usage_all_zero(last):
        return None
    total = last.get("total_tokens")
    if isinstance(total, bool) or not isinstance(total, (int, float)):
        return None
    return int(total)


def usage_all_zero(usage: dict) -> bool:
    saw = False
    for key in USAGE_FIELDS:
        if key not in usage:
            continue
        saw = True
        value = usage[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != 0:
            return False
    return saw


def annotate(session: dict, config: dict, comparable: bool) -> None:
    findings = []
    if comparable:
        findings = compare_turn(session, config)
    severity = finding_severity(session["effective"], findings)
    for finding in findings:
        finding["severity"] = severity
    session["findings"] = findings


def compare_turn(session: dict, config: dict) -> list[dict]:
    effective = session["effective"]
    turn_id = effective.get("broadest_turn_id")
    where = f" (turn {turn_id})" if turn_id else ""
    sess_sandbox = effective.get("sandbox")
    sess_approval = effective.get("approval")
    sess_network = effective.get("network")
    cfg_sandbox = config.get("sandbox_mode")
    cfg_approval = config.get("approval_policy")
    cfg_network = config.get("network_access")
    findings = []
    sandbox_cmp = None
    if cfg_sandbox in SANDBOX_RANK and sess_sandbox in SANDBOX_RANK:
        sandbox_cmp = SANDBOX_RANK[sess_sandbox] - SANDBOX_RANK[cfg_sandbox]
    narrower = sandbox_cmp is not None and sandbox_cmp < 0
    if sandbox_cmp is not None and sandbox_cmp > 0:
        findings.append(
            {
                "code": "SANDBOX_BROADER",
                "detail": f"sandbox {sess_sandbox} is broader than {cfg_sandbox}{where}",
            }
        )
    if (
        not narrower
        and cfg_approval in APPROVAL_RANK
        and sess_approval in APPROVAL_RANK
        and APPROVAL_RANK[sess_approval] > APPROVAL_RANK[cfg_approval]
    ):
        findings.append(
            {
                "code": "APPROVAL_LOOSER",
                "detail": f"approval {sess_approval} is looser than {cfg_approval}{where}",
            }
        )
    # A broader sandbox already covers implied network. Flag network only when
    # the sandbox rank itself did not widen.
    if (
        not narrower
        and not (sandbox_cmp is not None and sandbox_cmp > 0)
        and cfg_network is False
        and sess_network is True
    ):
        findings.append(
            {
                "code": "NETWORK_BROADER",
                "detail": (
                    "network access is on; config sandbox_workspace_write.network_access is false"
                    + where
                ),
            }
        )
    cfg_profile = config.get("default_permissions")
    sess_profile = session.get("_profile_id")
    if (
        isinstance(cfg_profile, str)
        and isinstance(sess_profile, str)
        and cfg_profile
        and sess_profile
        and cfg_profile != sess_profile
        and not (cfg_profile in PROFILE_SANDBOX and sess_profile in PROFILE_SANDBOX)
    ):
        findings.append(
            {
                "code": "PROFILE_MISMATCH",
                "detail": (
                    f"active profile {sess_profile} differs from default_permissions {cfg_profile}{where}"
                ),
            }
        )
    return findings


def finding_severity(effective: dict, findings: list[dict]) -> str | None:
    if not findings:
        return None
    if effective.get("sandbox") == "danger-full-access" and effective.get("approval") == "never":
        return "HIGH"
    return "MEDIUM"


def keep_session(session: dict, since: datetime | None, originator: str | None) -> bool:
    if originator is not None and session.get("originator") != originator:
        return False
    if since is not None:
        start = parse_time(session.get("start"))
        if start is not None and start < since:
            return False
    return True


def sort_key(session: dict):
    findings = session["findings"]
    if not findings:
        rank = 2
    elif findings[0]["severity"] == "HIGH":
        rank = 0
    else:
        rank = 1
    return (rank, session.get("start") or "", session.get("id") or "")


def timeline_rows(sessions: list[dict]) -> list[dict]:
    buckets: dict[tuple[str, str], int] = {}
    order: list[tuple[str, str]] = []
    for session in sorted(sessions, key=lambda item: (item.get("start") or "", item.get("id") or "")):
        for sample in session.get("_tokens") or []:
            minute = minute_key(sample.get("timestamp"))
            if minute is None:
                continue
            key = (session["id"], minute)
            if key not in buckets:
                buckets[key] = 0
                order.append(key)
            buckets[key] += sample["tokens"]
    return [{"id": ident, "minute": minute, "tokens": buckets[(ident, minute)]} for ident, minute in order]


def minute_key(value) -> str | None:
    parsed = parse_time(value)
    if parsed is None:
        return None
    local = parsed.astimezone().replace(second=0, microsecond=0)
    if local.utcoffset() == timedelta(0):
        return local.strftime("%Y-%m-%dT%H:%M:%SZ")
    return local.isoformat()


def burst_rows(sessions: list[dict], minimum: int, window: int) -> list[dict]:
    starts = []
    for session in sessions:
        parsed = parse_time(session.get("start"))
        if parsed is None:
            continue
        starts.append((parsed, session.get("start"), session["id"]))
    starts.sort(key=lambda item: (item[0], item[2]))
    rows = []
    index = 0
    while index < len(starts):
        end = index
        while end + 1 < len(starts) and (starts[end + 1][0] - starts[index][0]).total_seconds() <= window:
            end += 1
        count = end - index + 1
        if count >= minimum:
            span = int((starts[end][0] - starts[index][0]).total_seconds())
            rows.append(
                {
                    "start": starts[index][1],
                    "count": count,
                    "window_seconds": window,
                    "span_seconds": span,
                }
            )
            index = end + 1
        else:
            index += 1
    return rows


def parse_time(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def parse_since(value: str, now: datetime) -> datetime:
    text = value.strip()
    match = re.fullmatch(r"(\d+)d", text)
    if match:
        return now - timedelta(days=int(match.group(1)))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
    parsed = parse_time(text)
    if parsed is None:
        raise CliError(f"bad --since value: {value}")
    return parsed


def parse_window(value: str) -> int:
    match = re.fullmatch(r"(\d+)(s|m)?", value.strip())
    if not match:
        raise CliError(f"bad --burst-window value: {value}")
    amount = int(match.group(1))
    if amount < 1:
        raise CliError("--burst-window must be >= 1")
    return amount * (60 if match.group(2) == "m" else 1)


def public_session(session: dict) -> dict:
    return {
        key: session[key]
        for key in (
            "id",
            "file",
            "start",
            "originator",
            "source",
            "parent_id",
            "cwd",
            "cli_version",
            "origin",
            "effective",
            "findings",
            "bad_lines",
        )
    }


def exit_code(report: dict, strict: bool) -> int:
    flagged = any(session["findings"] for session in report["sessions"])
    if flagged:
        return 1
    damaged = bool(report["skipped"]) or report["unparseable_lines"] > 0
    if strict and damaged:
        return 3
    return 0


def print_human(report: dict, args: argparse.Namespace) -> None:
    for warning in report["config"]["warnings"]:
        if warning == "no config; nothing to compare":
            print(warning)
        else:
            print(f"warning: {warning}", file=sys.stderr)
    rows = report["sessions"]
    if not args.all:
        rows = [session for session in rows if session["findings"]]
    if rows:
        print(render_table(rows, report["config"]))
    print(render_summary(report))
    if args.timeline:
        print(render_timeline(report.get("timeline") or []))
    if args.bursts:
        print(render_bursts(report.get("bursts") or [], report["burst_n"], report["burst_window_seconds"]))


def render_table(sessions: list[dict], config: dict) -> str:
    headers = ["SESSION", "START (local)", "ORIGIN", "CWD", "EFFECTIVE", "CONFIGURED", "SEV"]
    body = []
    configured = policy_pair(config.get("sandbox_mode"), config.get("approval_policy"))
    for session in sessions:
        effective = session["effective"]
        severity = "-"
        if session["findings"]:
            severity = session["findings"][0]["severity"]
        shown = policy_pair(effective.get("sandbox"), effective.get("approval"))
        if any(finding["code"] == "NETWORK_BROADER" for finding in session["findings"]):
            shown += " +net"
        body.append(
            [
                short_session_id(session.get("id")),
                format_local(session.get("start")),
                session.get("origin") or "",
                display_cwd(session.get("cwd")),
                shown,
                configured,
                severity,
            ]
        )
    widths = [len(header) for header in headers]
    for row in body:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def emit(row: list[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)).rstrip()

    return "\n".join([emit(headers), *[emit(row) for row in body]])


def short_session_id(ident) -> str:
    """Last 12 hex digits. UUIDv7 ids share a time prefix, so the first 8 collide."""
    if not isinstance(ident, str) or not ident:
        return ""
    hex_chars = "".join(ch for ch in ident if ch in "0123456789abcdefABCDEF")
    if len(hex_chars) >= 12:
        return hex_chars[-12:].lower()
    return ident


def policy_pair(sandbox, approval) -> str:
    return f"{sandbox or '-'}/{(approval or '-')}"


def format_local(value) -> str:
    parsed = parse_time(value)
    if parsed is None:
        return ""
    return parsed.astimezone().strftime("%m-%d %H:%M")


def display_cwd(cwd) -> str:
    if not isinstance(cwd, str) or not cwd:
        return ""
    try:
        path = Path(cwd)
        home = Path.home()
        if path == home or home in path.parents:
            return "~" + str(path)[len(str(home)) :]
    except (OSError, RuntimeError, ValueError):
        return cwd
    return cwd


def render_summary(report: dict) -> str:
    count = len(report["sessions"])
    flagged = [session for session in report["sessions"] if session["findings"]]
    high = [session for session in flagged if session["findings"][0]["severity"] == "HIGH"]
    noun = "session" if count == 1 else "sessions"
    text = (
        f"{count} {noun}, {len(flagged)} flagged ({len(high)} HIGH), "
        f"{len(report['skipped'])} skipped (compressed)"
    )
    if report["unparseable_lines"]:
        text += f", {report['unparseable_lines']} unparseable lines"
    text += "."
    filters = []
    if report["filters"]["originator"]:
        filters.append(f"originator={report['filters']['originator']}")
    if report["filters"]["since"]:
        filters.append(f"since={report['filters']['since']}")
    if filters:
        text += " Filter: " + ", ".join(filters) + "."
    mtime = report["config"].get("mtime")
    if report["config"]["present"] and mtime and session_predates_config(report["sessions"], mtime):
        parsed = parse_time(mtime)
        day = parsed.astimezone().strftime("%Y-%m-%d") if parsed else mtime[:10]
        text += f" Config mtime {day}: older sessions may predate it."
    return text


def session_predates_config(sessions: list[dict], mtime: str) -> bool:
    parsed_mtime = parse_time(mtime)
    if parsed_mtime is None:
        return False
    for session in sessions:
        start = parse_time(session.get("start"))
        if start is not None and start < parsed_mtime:
            return True
    return False


def render_timeline(rows: list[dict]) -> str:
    if not rows:
        return "no token usage"
    headers = ["SESSION", "MINUTE (local)", "TOKENS"]
    body = []
    total = 0
    for row in rows:
        total += row["tokens"]
        body.append([short_session_id(row["id"]), format_local(row["minute"]), str(row["tokens"])])
    widths = [len(header) for header in headers]
    for row in body:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def emit(row: list[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)).rstrip()

    lines = [emit(headers), *[emit(row) for row in body]]
    lines.append(f"{len(body)} rows, {total} tokens")
    return "\n".join(lines)


def render_bursts(rows: list[dict], minimum: int, window: int) -> str:
    if not rows:
        return f"no bursts of {minimum} starts within {window}s"
    headers = ["BURST", "START (local)", "COUNT", "SPAN"]
    body = []
    for index, row in enumerate(rows, start=1):
        body.append([str(index), format_local(row["start"]), str(row["count"]), f"{row['span_seconds']}s"])
    widths = [len(header) for header in headers]
    for row in body:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def emit(row: list[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)).rstrip()

    return "\n".join([emit(headers), *[emit(row) for row in body]])


if __name__ == "__main__":
    sys.exit(main())
