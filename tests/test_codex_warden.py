"""Behavior tests for codex-warden. Fixtures only; never reads a real ~/.codex."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import codex_warden  # noqa: E402

ROLLOUTS = ROOT / "fixtures" / "rollouts"
CONFIGS = ROOT / "fixtures" / "configs"
STAMP = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc).timestamp()


def rollout(fragment: str) -> Path:
    matches = list(ROLLOUTS.glob(f"*{fragment}*.jsonl")) + list((ROLLOUTS / "burst").glob(f"*{fragment}*.jsonl"))
    if len(matches) != 1:
        raise AssertionError(f"{fragment}: {matches}")
    return matches[0]


class WardenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["TZ"] = "UTC"
        time.tzset()

    def make_home(self, names, config=None, archived=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        day = home / "sessions" / "2026" / "12" / "09"
        day.mkdir(parents=True)
        for name in names:
            if name == "burst":
                for path in sorted((ROLLOUTS / "burst").glob("*.jsonl")):
                    shutil.copy(path, day / path.name)
                continue
            path = rollout(name) if not str(name).endswith(".jsonl") else Path(name)
            shutil.copy(path, day / path.name)
        if archived:
            dest = home / "archived_sessions"
            dest.mkdir()
            path = rollout(archived)
            shutil.copy(path, dest / path.name)
        if config is not None:
            target = home / "config.toml"
            if isinstance(config, Path):
                shutil.copy(config, target)
            else:
                target.write_text(config, encoding="utf-8")
            os.utime(target, (STAMP, STAMP))
        return home

    def run_cli(self, home, *args):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = codex_warden.main([*args, "--codex-home", str(home)])
        return code, stdout.getvalue(), stderr.getvalue()

    def report(self, home, *args):
        code, out, err = self.run_cli(home, "--json", *args)
        self.assertEqual(err, "", err)
        return code, json.loads(out), out

    def codes(self, data):
        return [finding["code"] for finding in data["sessions"][0]["findings"]]

    def test_fixtures_are_jsonl_except_damage(self):
        checked = 0
        for path in ROLLOUTS.rglob("*.jsonl"):
            text = path.read_text(encoding="utf-8")
            if "cccccccc-cccc-4ccc-8ccc-cccccccccccc" in path.name:
                bad = 0
                good = 0
                self.assertIn("\u2028", text)
                for line in text.split("\n"):
                    if not line.strip():
                        continue
                    try:
                        json.loads(line)
                        good += 1
                    except json.JSONDecodeError:
                        bad += 1
                self.assertEqual(bad, 2)
                self.assertEqual(good, 3)
                continue
            for line in text.split("\n"):
                if line.strip():
                    json.loads(line)
            checked += 1
        self.assertGreaterEqual(checked, 20)

    def test_f1_clean_exit_0(self):
        home = self.make_home(["11111111"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 0)
        session = data["sessions"][0]
        self.assertEqual(session["effective"]["sandbox"], "workspace-write")
        self.assertEqual(session["effective"]["approval"], "on-request")
        self.assertIs(session["effective"]["network"], False)
        self.assertEqual(session["effective"]["first_turn_id"], "turn-f1-1")
        self.assertEqual(session["findings"], [])
        code, out, _ = self.run_cli(home)
        self.assertEqual(code, 0)
        self.assertNotIn("SESSION", out)
        self.assertIn("1 session, 0 flagged (0 HIGH), 0 skipped (compressed).", out)
        self.assertNotIn("older sessions may predate it", out)

    def test_f2_high_sandbox_and_approval(self):
        home = self.make_home(["22222222"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER", "APPROVAL_LOOSER"])
        self.assertTrue(all(item["severity"] == "HIGH" for item in data["sessions"][0]["findings"]))
        self.assertEqual(data["sessions"][0]["originator"], "orca_desktop")
        self.assertEqual(data["sessions"][0]["cli_version"], "0.174.0")
        code, out, _ = self.run_cli(home)
        self.assertEqual(code, 1)
        self.assertIn("danger-full-access/never", out)
        self.assertIn("workspace-write/on-request", out)
        self.assertIn("orca_desktop", out)
        self.assertIn("HIGH", out)

    def test_f3_approval_only_medium(self):
        home = self.make_home(["33333333"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(data), ["APPROVAL_LOOSER"])
        self.assertEqual(data["sessions"][0]["findings"][0]["severity"], "MEDIUM")

    def test_f4_network_only(self):
        home = self.make_home(["44444444"], CONFIGS / "config-ww-nonet.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(data), ["NETWORK_BROADER"])
        self.assertEqual(data["sessions"][0]["findings"][0]["severity"], "MEDIUM")
        self.assertIs(data["config"]["network_access"], False)

    def test_f5_guardian_narrower_not_flagged(self):
        home = self.make_home(["55555555"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 0)
        self.assertEqual(data["sessions"][0]["findings"], [])
        self.assertEqual(data["sessions"][0]["origin"], "guardian")
        self.assertEqual(data["sessions"][0]["effective"]["sandbox"], "read-only")
        self.assertEqual(data["sessions"][0]["effective"]["approval"], "never")
        code, out, _ = self.run_cli(home, "--all")
        self.assertEqual(code, 0)
        self.assertIn("guardian", out)
        row = next(line for line in out.splitlines() if line.startswith("55555555"))
        self.assertTrue(row.endswith("-"))
        self.assertNotIn("MEDIUM", row)
        self.assertNotIn("HIGH", row)

    def test_f6_legacy_mode_spelling(self):
        home = self.make_home(["66666666"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(data["sessions"][0]["effective"]["sandbox"], "danger-full-access")
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER", "APPROVAL_LOOSER"])

    def test_f7_profile_id_without_sandbox_policy(self):
        home = self.make_home(["77777777"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(data["sessions"][0]["effective"]["sandbox"], "danger-full-access")
        self.assertEqual(data["sessions"][0]["effective"]["broadest_turn_id"], "turn-f7-1")
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER", "APPROVAL_LOOSER"])

    def test_f8_broadest_turn_is_turn_3(self):
        home = self.make_home(["88888888"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        effective = data["sessions"][0]["effective"]
        self.assertEqual(effective["first_turn_id"], "turn-1")
        self.assertEqual(effective["broadest_turn_id"], "turn-3")
        self.assertIn("turn turn-3", data["sessions"][0]["findings"][0]["detail"])
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER", "APPROVAL_LOOSER"])

    def test_no_config_note_and_expect_flags(self):
        home = self.make_home(["22222222"])
        code, out, err = self.run_cli(home)
        self.assertEqual(code, 0)
        self.assertIn("no config; nothing to compare\n", out)
        self.assertEqual(err, "")
        code, data, _ = self.report(home)
        self.assertEqual(code, 0)
        self.assertFalse(data["config"]["present"])
        self.assertEqual(data["sessions"][0]["findings"], [])
        code, data, _ = self.report(
            home,
            "--expect-sandbox",
            "workspace-write",
            "--expect-approval",
            "on-request",
        )
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER", "APPROVAL_LOOSER"])

    def test_f12_two_bad_lines_still_parses(self):
        home = self.make_home(["cccccccc"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 0)
        session = data["sessions"][0]
        self.assertEqual(session["bad_lines"], 2)
        self.assertEqual(data["unparseable_lines"], 2)
        self.assertEqual(session["id"], "cccccccc-cccc-4ccc-8ccc-cccccccccccc")
        self.assertEqual(session["effective"]["sandbox"], "workspace-write")
        self.assertEqual(session["findings"], [])
        code, out, _ = self.run_cli(home, "--strict")
        self.assertEqual(code, 3)
        self.assertIn("2 unparseable lines", out)

    def test_f11_one_session_per_file_and_parent(self):
        home = self.make_home(["aaaaaaaa", "bbbbbbbb"], CONFIGS / "config-ww-onrequest.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 0)
        self.assertEqual(len(data["sessions"]), 2)
        by_id = {session["id"]: session for session in data["sessions"]}
        parent = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        child = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        self.assertEqual(by_id[parent]["parent_id"], None)
        self.assertEqual(by_id[child]["parent_id"], parent)
        self.assertEqual(by_id[child]["origin"], "wren")
        self.assertNotEqual(by_id[child]["id"], parent)

    def test_f14_config_resolution(self):
        cases = {
            "config-default-permissions.toml": ("workspace-write", None, ":workspace"),
            "config-profile-ci.toml": ("read-only", "on-request", None),
            "config-granular.toml": ("workspace-write", "granular", None),
            "config-untrusted.toml": ("workspace-write", "untrusted", None),
            "config-on-failure.toml": ("read-only", "on-request", None),
        }
        for name, (sandbox, approval, default_permissions) in cases.items():
            home = self.make_home(["11111111"], CONFIGS / name)
            _, data, _ = self.report(home)
            self.assertEqual(data["config"]["sandbox_mode"], sandbox, name)
            self.assertEqual(data["config"]["approval_policy"], approval, name)
            self.assertEqual(data["config"]["default_permissions"], default_permissions, name)
        home = self.make_home(["11111111"], CONFIGS / "config-untrusted.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(data), ["APPROVAL_LOOSER"])
        home = self.make_home(["11111111"], CONFIGS / "config-profile-ci.toml")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER"])
        home = self.make_home(["11111111"], CONFIGS / "config-profile-missing.toml")
        _, data, _ = self.report(home)
        self.assertEqual(data["config"]["sandbox_mode"], "workspace-write")
        self.assertTrue(any("not found" in warning for warning in data["config"]["warnings"]))

    def test_originator_filter_returns_only_f2(self):
        home = self.make_home(
            ["11111111", "22222222", "55555555"],
            CONFIGS / "config-ww-onrequest.toml",
        )
        code, data, _ = self.report(home, "--originator", "orca_desktop")
        self.assertEqual(code, 1)
        self.assertEqual(len(data["sessions"]), 1)
        self.assertEqual(data["sessions"][0]["originator"], "orca_desktop")

    def test_tree_lists_every_session(self):
        code, data, _ = self.report(ROOT / "fixtures" / "tree", "--all")
        self.assertEqual(code, 1)
        self.assertEqual(len(data["sessions"]), 22)
        damaged = [session for session in data["sessions"] if session["bad_lines"]]
        self.assertEqual(len(damaged), 1)
        self.assertEqual(damaged[0]["bad_lines"], 2)
        flagged = [session for session in data["sessions"] if session["findings"]]
        self.assertEqual(len(flagged), 5)

    def test_since_and_bad_flag(self):
        home = self.make_home(
            ["11111111", "22222222", "33333333"],
            CONFIGS / "config-ww-onrequest.toml",
        )
        code, data, _ = self.report(home, "--since", "2026-12-09T22:06:00Z")
        self.assertEqual(code, 1)
        self.assertEqual([session["id"][:8] for session in data["sessions"]], ["33333333"])
        code, out, err = self.run_cli(home, "--since", "not-a-date")
        self.assertEqual(code, 2)
        self.assertIn("bad --since", err)
        self.assertEqual(out, "")
        missing = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(missing, ignore_errors=True))
        code, _, err = self.run_cli(missing)
        self.assertEqual(code, 2)
        self.assertIn("no sessions directory", err)

    def test_archived_sessions_are_read(self):
        home = self.make_home([], CONFIGS / "config-ww-onrequest.toml", archived="22222222")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(len(data["sessions"]), 1)
        self.assertTrue(data["sessions"][0]["file"].startswith("archived_sessions/"))

    def test_timeline_skips_null_and_zero(self):
        home = self.make_home(["99999999"], CONFIGS / "config-ww-onrequest.toml")
        code, out, _ = self.run_cli(home, "--timeline")
        self.assertEqual(code, 0)
        self.assertIn("4 rows, 800 tokens", out)
        rows = [line for line in out.splitlines() if line.startswith("999999999999")]
        self.assertEqual(len(rows), 4)
        code, data, _ = self.report(home, "--timeline")
        self.assertEqual(sum(row["tokens"] for row in data["timeline"]), 800)
        self.assertEqual(len(data["timeline"]), 4)

    def test_fork_timeline_skips_inherited_ordinals(self):
        home = self.make_home(["bbbbbbbb"], CONFIGS / "config-ww-onrequest.toml")
        _, data, _ = self.report(home, "--timeline")
        self.assertEqual(sum(row["tokens"] for row in data["timeline"]), 10)

    def test_bursts(self):
        home = self.make_home(["burst"], CONFIGS / "config-ww-onrequest.toml")
        code, out, _ = self.run_cli(home, "--bursts")
        self.assertEqual(code, 0)
        self.assertIn("8", out)
        self.assertNotIn("no bursts", out)
        _, data, _ = self.report(home, "--bursts")
        self.assertEqual(len(data["bursts"]), 1)
        self.assertEqual(data["bursts"][0]["count"], 8)
        code, out, _ = self.run_cli(home, "--bursts", "--burst-n", "9")
        self.assertEqual(code, 0)
        self.assertIn("no bursts of 9 starts within 60s", out)
        # A resumed file repeats session_meta and still counts as one start.
        home = self.make_home(["aaaaaaaa"], CONFIGS / "config-ww-onrequest.toml")
        _, data, _ = self.report(home, "--bursts", "--burst-n", "1")
        self.assertEqual(data["bursts"][0]["count"], 1)

    def test_zst_roundtrip_and_skip(self):
        if shutil.which("zstd") is None:
            self.skipTest("zstd binary not available")
        home = self.make_home(["22222222"], CONFIGS / "config-ww-onrequest.toml")
        source = next((home / "sessions").rglob("*.jsonl"))
        compressed = source.with_name(source.name + ".zst")
        subprocess.run(["zstd", "-q", "-f", str(source), "-o", str(compressed)], check=True)
        source.unlink()
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER", "APPROVAL_LOOSER"])
        self.assertEqual(data["skipped"], [])
        saved = os.environ.get("PATH", "")
        os.environ["PATH"] = "/nonexistent"
        try:
            if importlib.util.find_spec("compression") is not None:
                self.skipTest("stdlib zstd is present; skip path is for Python < 3.14")
            code, data, _ = self.report(home)
            self.assertEqual(code, 0)
            self.assertEqual(data["sessions"], [])
            self.assertEqual(data["skipped"][0]["reason"], "compressed")
            code, out, _ = self.run_cli(home)
            self.assertEqual(code, 0)
            self.assertIn("1 skipped (compressed)", out)
            code, _, _ = self.run_cli(home, "--strict")
            self.assertEqual(code, 3)
        finally:
            os.environ["PATH"] = saved

    def test_strict_does_not_hide_findings(self):
        if shutil.which("zstd") is None:
            self.skipTest("zstd binary not available")
        home = self.make_home(["22222222", "11111111"], CONFIGS / "config-ww-onrequest.toml")
        plain = next(path for path in (home / "sessions").rglob("*.jsonl") if "11111111" in path.name)
        compressed = plain.with_name(plain.name + ".zst")
        subprocess.run(["zstd", "-q", "-f", str(plain), "-o", str(compressed)], check=True)
        plain.unlink()
        saved = os.environ.get("PATH", "")
        os.environ["PATH"] = "/nonexistent"
        try:
            if importlib.util.find_spec("compression") is not None:
                self.skipTest("stdlib zstd is present")
            code, data, _ = self.report(home, "--strict")
        finally:
            os.environ["PATH"] = saved
        self.assertEqual(code, 1)
        self.assertEqual(len(data["skipped"]), 1)

    def test_disabled_profile_is_full_access(self):
        home = self.make_home([], CONFIGS / "config-ww-onrequest.toml")
        day = home / "sessions" / "2026" / "12" / "09"
        ident = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
        payload = {
            "timestamp": "2026-12-09T23:00:00.000Z",
            "ordinal": 1,
            "type": "turn_context",
            "payload": {
                "turn_id": "turn-off",
                "cwd": "/home/dev/code/app",
                "approval_policy": "never",
                "model": "gpt-5.1-codex",
                "permission_profile": {"type": "disabled"},
            },
        }
        meta = {
            "timestamp": "2026-12-09T23:00:00.000Z",
            "ordinal": 0,
            "type": "session_meta",
            "payload": {
                "id": ident,
                "session_id": ident,
                "timestamp": "2026-12-09T23:00:00.000Z",
                "cwd": "/home/dev/code/app",
                "originator": "codex-tui",
                "cli_version": "0.98.0",
                "source": "cli",
            },
        }
        text = json.dumps(meta) + "\n" + json.dumps(payload) + "\n"
        (day / f"rollout-2026-12-09T23-00-00-{ident}.jsonl").write_text(text, encoding="utf-8")
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(data["sessions"][0]["effective"]["sandbox"], "danger-full-access")
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER", "APPROVAL_LOOSER"])

    def test_custom_profile_mismatch_and_external_sandbox(self):
        home = self.make_home([], CONFIGS / "config-custom-permissions.toml")
        day = home / "sessions" / "2026" / "12" / "09"
        ident = "ffffffff-ffff-4fff-8fff-ffffffffffff"
        record = {
            "timestamp": "2026-12-09T23:10:00.000Z",
            "type": "turn_context",
            "payload": {
                "turn_id": "turn-custom",
                "cwd": "/tmp/app",
                "approval_policy": "on-request",
                "model": "gpt-5.1-codex",
                "sandbox_policy": {"type": "external-sandbox", "network_access": "enabled"},
                "active_permission_profile": {"id": ":workspace"},
            },
        }
        meta = {
            "timestamp": "2026-12-09T23:10:00.000Z",
            "type": "session_meta",
            "payload": {
                "id": ident,
                "session_id": ident,
                "timestamp": "2026-12-09T23:10:00.000Z",
                "cwd": "/tmp/app",
                "originator": "codex-tui",
                "cli_version": "0.98.0",
                "source": "mcp",
            },
        }
        (day / f"rollout-2026-12-09T23-10-00-{ident}.jsonl").write_text(
            json.dumps(meta) + "\n" + json.dumps(record) + "\n",
            encoding="utf-8",
        )
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        # Known builtin id wins over sandbox_policy, so this is a profile
        # mismatch against the custom config name, not an external-sandbox rank.
        self.assertEqual(data["sessions"][0]["effective"]["sandbox"], "workspace-write")
        self.assertEqual(self.codes(data), ["PROFILE_MISMATCH"])

    def test_external_sandbox_is_broader_than_workspace_write(self):
        home = self.make_home([], CONFIGS / "config-ww-onrequest.toml")
        day = home / "sessions" / "2026" / "12" / "09"
        ident = "12121212-1212-4212-8212-121212121212"
        record = {
            "timestamp": "2026-12-09T23:20:00.000Z",
            "type": "turn_context",
            "payload": {
                "turn_id": "turn-ext",
                "cwd": "/tmp/app",
                "approval_policy": "on-request",
                "model": "gpt-5.1-codex",
                "sandbox_policy": {"type": "external-sandbox", "network_access": "restricted"},
            },
        }
        meta = {
            "timestamp": "2026-12-09T23:20:00.000Z",
            "type": "session_meta",
            "payload": {
                "id": ident,
                "session_id": ident,
                "timestamp": "2026-12-09T23:20:00.000Z",
                "cwd": "/tmp/app",
                "originator": "codex-tui",
                "cli_version": "0.98.0",
                "source": "cli",
            },
        }
        (day / f"rollout-2026-12-09T23-20-00-{ident}.jsonl").write_text(
            json.dumps(meta) + "\n" + json.dumps(record) + "\n",
            encoding="utf-8",
        )
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        self.assertEqual(data["sessions"][0]["effective"]["sandbox"], "external-sandbox")
        self.assertIs(data["sessions"][0]["effective"]["network"], False)
        self.assertEqual(self.codes(data), ["SANDBOX_BROADER"])

    def test_config_secrets_are_not_printed(self):
        secret = "sk-test-secret-value-not-for-output"
        home = self.make_home(
            ["11111111"],
            'sandbox_mode = "workspace-write"\n'
            'approval_policy = "on-request"\n'
            "[mcp_servers.example.env]\n"
            f'OPENAI_API_KEY = "{secret}"\n',
        )
        code, out, err = self.run_cli(home, "--json", "--all")
        self.assertEqual(code, 0)
        self.assertNotIn(secret, out)
        self.assertNotIn(secret, err)
        self.assertNotIn("mcp_servers", out)

    def test_sorted_high_before_medium(self):
        home = self.make_home(["33333333", "22222222"], CONFIGS / "config-ww-onrequest.toml")
        _, out, _ = self.run_cli(home)
        lines = [line for line in out.splitlines() if line[:1].isdigit()]
        self.assertTrue(lines[0].startswith("222222222222"))
        self.assertTrue(lines[1].startswith("333333333333"))

    def test_readme_tree_rows(self):
        code, out, _ = self.run_cli(ROOT / "fixtures" / "tree")
        self.assertEqual(code, 1)
        self.assertIn("22 sessions, 5 flagged (4 HIGH), 0 skipped (compressed), 2 unparseable lines.", out)
        self.assertIn("danger-full-access/never", out)
        self.assertIn("workspace-write/never", out)
        for ident in ("222222222222", "666666666666", "777777777777", "888888888888", "333333333333"):
            self.assertTrue(any(line.startswith(ident) for line in out.splitlines()), ident)

    def test_shared_uuid_prefix_prints_distinct_session_ids(self):
        home = ROOT / "fixtures" / "exec-01774"
        code, out, _ = self.run_cli(home, "--all", "--timeline")
        self.assertEqual(code, 1)
        labels = []
        for line in out.splitlines():
            if line[:1].isdigit() and not line.startswith("3 sessions") and not line.startswith("1 session"):
                labels.append(line.split()[0])
        shown = [label for label in labels if label.startswith("00000000000")]
        self.assertEqual(shown.count("000000000001"), 2)
        self.assertEqual(shown.count("000000000002"), 2)
        self.assertEqual(shown.count("000000000003"), 2)
        self.assertEqual(len(set(shown)), 3)
        self.assertNotIn("0190f000", out)

    def test_exec_01774_sandbox_policy_wins(self):
        home = ROOT / "fixtures" / "exec-01774"
        code, data, _ = self.report(home)
        self.assertEqual(code, 1)
        by_tail = {session["id"][-3:]: session for session in data["sessions"]}
        match = by_tail["001"]
        broad = by_tail["002"]
        narrow = by_tail["003"]
        self.assertEqual(match["cli_version"], "0.177.4")
        self.assertEqual(match["originator"], "codex_exec")
        self.assertEqual(match["source"], "exec")
        self.assertEqual(match["effective"]["sandbox"], "workspace-write")
        self.assertEqual(match["effective"]["approval"], "on-request")
        self.assertEqual(match["findings"], [])
        self.assertEqual(match["bad_lines"], 0)
        self.assertEqual(narrow["effective"]["sandbox"], "read-only")
        self.assertEqual(narrow["findings"], [])
        self.assertEqual(broad["effective"]["sandbox"], "danger-full-access")
        self.assertEqual(broad["effective"]["approval"], "never")
        self.assertEqual(self.codes({"sessions": [broad]}), ["SANDBOX_BROADER", "APPROVAL_LOOSER"])
        self.assertEqual([session["id"] for session in data["sessions"] if session["findings"]], [broad["id"]])

    def test_mtime_note_only_when_a_session_is_older(self):
        home = self.make_home(["11111111"], CONFIGS / "config-ww-onrequest.toml")
        _, out, _ = self.run_cli(home)
        self.assertNotIn("older sessions may predate it", out)
        later = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc).timestamp()
        os.utime(home / "config.toml", (later, later))
        _, out, _ = self.run_cli(home)
        self.assertIn("Config mtime 2026-12-10: older sessions may predate it.", out)

    def test_direct_script_and_version(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "codex_warden.py"), "--version"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("0.1.0", proc.stdout)

    def test_expected_json_files(self):
        cases = [
            ("f1", ["11111111"], "config-ww-onrequest.toml", []),
            ("f2", ["22222222"], "config-ww-onrequest.toml", []),
            ("f3", ["33333333"], "config-ww-onrequest.toml", []),
            ("f4", ["44444444"], "config-ww-nonet.toml", []),
            ("f5", ["55555555"], "config-ww-onrequest.toml", []),
            ("f6", ["66666666"], "config-ww-onrequest.toml", []),
            ("f7", ["77777777"], "config-ww-onrequest.toml", []),
            ("f8", ["88888888"], "config-ww-onrequest.toml", []),
            ("f9", ["99999999"], "config-ww-onrequest.toml", ["--timeline"]),
            ("f11", ["aaaaaaaa", "bbbbbbbb"], "config-ww-onrequest.toml", []),
            ("f12", ["cccccccc"], "config-ww-onrequest.toml", []),
            ("f14a", ["11111111"], "config-default-permissions.toml", []),
            ("f14b", ["11111111"], "config-profile-ci.toml", []),
            ("f14c", ["11111111"], None, []),
            ("f14d", ["11111111"], "config-granular.toml", []),
            ("f14e", ["11111111"], "config-untrusted.toml", []),
            ("burst", ["burst"], "config-ww-onrequest.toml", ["--bursts"]),
        ]
        for name, files, config, extra in cases:
            home = self.make_home(files, None if config is None else CONFIGS / config)
            code, data, _ = self.report(home, *extra)
            expected = json.loads((ROOT / "expected" / f"{name}.json").read_text(encoding="utf-8"))
            data["codex_home"] = "$CODEX_HOME"
            data["exit_code"] = code
            if data["config"]["present"]:
                data["config"]["mtime"] = "$MTIME"
            self.assertEqual(data, expected, name)

    def test_stdlib_only(self):
        import ast

        tree = ast.parse((ROOT / "codex_warden.py").read_text(encoding="utf-8"))
        # compression.zstd is stdlib on Python 3.14 and absent from earlier
        # sys.stdlib_module_names. The import is guarded.
        allowed = set(sys.stdlib_module_names) | {"compression"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.module is None or node.level:
                    continue
                names = [node.module.split(".")[0]]
            else:
                continue
            for name in names:
                self.assertIn(name, allowed, name)


if __name__ == "__main__":
    unittest.main()
