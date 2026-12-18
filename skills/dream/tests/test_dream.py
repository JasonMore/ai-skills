"""Synthetic-only tests for the dream ledger. They never read the real session store."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

MODULE_PATH = Path(__file__).resolve().parent.parent / "scripts" / "dream.py"
SPEC = importlib.util.spec_from_file_location("dream", MODULE_PATH)
assert SPEC and SPEC.loader
dream = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = dream
SPEC.loader.exec_module(dream)

STORE_SCHEMA = """
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, cwd TEXT, repository TEXT, branch TEXT, summary TEXT,
    created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')),
    host_type TEXT
);
CREATE TABLE turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    turn_index INTEGER NOT NULL,
    user_message TEXT,
    assistant_response TEXT,
    timestamp TEXT DEFAULT (datetime('now')),
    UNIQUE(session_id, turn_index)
);
"""

CORRECTION = "no, I said do not use tabs. Use spaces instead."
NEW_RULE = {
    "key": "spaces",
    "title": "Use spaces, not tabs",
    "wrong_behavior": "Indents code with tabs",
    "right_behavior": "Indents code with spaces",
    "rule_text": "Indent code with spaces. Never use tab characters.",
    "scope": "user",
}


INSTRUCTIONS = """# Instructions

Keep this line.

## Learned corrections (managed by dream)
<!-- dream:start -->
<!-- dream:end -->

## Tail
Keep this too.
"""


class DreamTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.store_file = self.tmp / "session-store.db"
        self.home = self.tmp / "dream"
        conn = sqlite3.connect(self.store_file)
        conn.executescript(STORE_SCHEMA)
        conn.commit()
        conn.close()
        self.instructions = self.tmp / "copilot-instructions.md"
        self.instructions.write_text(INSTRUCTIONS)
        env = patch.dict(os.environ, {"DREAM_HOME": str(self.home), "DREAM_SESSION_STORE": str(self.store_file)})
        env.start()
        self.addCleanup(env.stop)

    def add_session(self, session_id, created, turns, repository="owner/repo"):
        """turns: list of (user, assistant, timestamp). Returns the turn row ids."""
        conn = sqlite3.connect(self.store_file)
        conn.execute(
            "INSERT INTO sessions (id, repository, summary, created_at) VALUES (?, ?, ?, ?)",
            (session_id, repository, "Test session", created),
        )
        ids = []
        for index, (user, assistant, stamp) in enumerate(turns):
            cursor = conn.execute(
                "INSERT INTO turns (session_id, turn_index, user_message, assistant_response, timestamp) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, index, user, assistant, stamp),
            )
            ids.append(cursor.lastrowid)
        conn.commit()
        conn.close()
        return ids

    def add_turn(self, session_id, turn_index, user, assistant, stamp):
        conn = sqlite3.connect(self.store_file)
        cursor = conn.execute(
            "INSERT INTO turns (session_id, turn_index, user_message, assistant_response, timestamp) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, turn_index, user, assistant, stamp),
        )
        conn.commit()
        conn.close()
        return cursor.lastrowid

    def add_rule(self, number, scope="user"):
        """Record one correction that creates a rule. Returns the rule id."""
        day = "2026-12-%02d" % (number + 1)
        ids = self.add_correction_session("rule%d" % number, day + " 09:00:00", day + "T10:00:00Z", day + "T10:05:00Z")
        summary = self.record([{
            "turn_id": ids[1],
            "is_correction": True,
            "new_rule": dict(NEW_RULE, key=None, title="Rule %d" % number, rule_text="Follow rule %d." % number, scope=scope),
        }])
        return summary["new_rules"][0]

    def go_live(self, now, ref="abc123"):
        self.cli("--now", now, "render-instructions", "--target", str(self.instructions))
        _, lines, _ = self.cli("--now", now, "activate", "--ref", ref)
        return lines[0]

    def add_correction_session(self, session_id, created, ask_ts, fix_ts):
        return self.add_session(
            session_id,
            created,
            [("write the parser", "Done. I indented with tabs.", ask_ts), (CORRECTION, "Fixed.", fix_ts)],
        )

    def cli(self, *args, stdin=None, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(stdin or "")), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dream.main(list(args))
        if ok:
            self.assertEqual(code, 0, err.getvalue())
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        return code, lines, err.getvalue()

    def scan(self, *args):
        _, lines, _ = self.cli("scan", *args)
        pairs = [line for line in lines if line["type"] == "pair"]
        return pairs, lines[-1]

    def record(self, judgments):
        _, lines, _ = self.cli("record", stdin=json.dumps({"judgments": judgments}))
        return lines[0]

    def rule(self, rule_id=1):
        conn = sqlite3.connect(self.home / "ledger.db")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        conn.close()
        return row

    def events(self, kind):
        conn = sqlite3.connect(self.home / "ledger.db")
        count = conn.execute("SELECT COUNT(*) FROM events WHERE kind = ?", (kind,)).fetchone()[0]
        conn.close()
        return count


class ScanTest(DreamTestCase):
    def test_pair_holds_the_previous_assistant_response(self):
        ids = self.add_correction_session("s1", "2026-12-01 10:00:00", "2026-12-01T10:00:00.000Z", "2026-12-01T10:05:00.000Z")
        self.cli("init")
        pairs, batch = self.scan()
        self.assertEqual([p["turn_id"] for p in pairs], [ids[1]])
        pair = pairs[0]
        self.assertEqual(pair["prev_user_message"], "write the parser")
        self.assertIn("indented with tabs", pair["prev_assistant_response"])
        self.assertEqual(pair["repository"], "owner/repo")
        self.assertEqual(pair["timestamp"], "2026-12-01T10:05:00Z")
        self.assertEqual(batch["watermark_to"], ids[1])
        self.assertFalse(batch["remaining"])

    def test_previous_turn_is_the_nearest_lower_turn_index(self):
        conn = sqlite3.connect(self.store_file)
        conn.execute("INSERT INTO sessions (id) VALUES ('gap')")
        for index, user, assistant in [(0, "one", "first"), (4, "two", "fifth"), (9, CORRECTION, "x")]:
            conn.execute(
                "INSERT INTO turns (session_id, turn_index, user_message, assistant_response, timestamp) "
                "VALUES ('gap', ?, ?, ?, '2026-12-01 10:00:00')",
                (index, user, assistant),
            )
        conn.commit()
        conn.close()
        self.cli("init")
        pairs, _ = self.scan()
        self.assertEqual(pairs[0]["prev_assistant_response"], "fifth")

    def test_correction_with_no_keywords_is_emitted_by_the_nightly_scan(self):
        words = "all my work content is included and not private. my laptop and data are protected."
        ids = self.add_session(
            "s1",
            "2026-12-01 10:00:00",
            [("start with idea 2", "Note: keep this local and out of your repos because it may be private.", "2026-12-01T10:00:00Z"),
             (words, "ok", "2026-12-01T10:01:00Z")],
        )
        self.cli("init")
        pairs, batch = self.scan()
        self.assertEqual([p["turn_id"] for p in pairs], [ids[1]])
        self.assertEqual((pairs[0]["score"], pairs[0]["signals"]), (0, []))
        self.assertIn("may be private", pairs[0]["prev_assistant_response"])
        self.assertEqual(batch["skipped"]["first_turn"], 1)
        pairs, batch = self.scan("--min-score", "1")
        self.assertEqual((pairs, batch["skipped"]["low_score"]), ([], 1))

    def test_pairs_come_out_best_score_first_and_quiet_pairs_stay_short(self):
        quiet = self.add_session("quiet", "2026-12-01 10:00:00", [("a", "b", "2026-12-01T10:00:00Z"), ("x" * 3000, "c" * 3000, "2026-12-01T10:01:00Z")])
        loud = self.add_correction_session("loud", "2026-12-02 10:00:00", "2026-12-02T10:00:00Z", "2026-12-02T10:05:00Z")
        self.cli("init")
        pairs, batch = self.scan()
        self.assertEqual([p["turn_id"] for p in pairs], [loud[1], quiet[1]])
        self.assertGreater(pairs[0]["score"], pairs[1]["score"])
        self.assertLess(len(pairs[1]["user_message"]) + len(pairs[1]["prev_assistant_response"]), 1700)
        self.assertEqual(batch["watermark_to"], loud[1])

    def test_first_messages_need_a_flag_and_long_messages_score_lower(self):
        long_report = "Do not stop. " + "The report says all checks passed. " * 30
        self.add_session("s1", "2026-12-01 10:00:00", [(CORRECTION, "ok", "2026-12-01T10:00:00Z"), (long_report, "ok", "2026-12-01T10:01:00Z")])
        self.cli("init")
        pairs, batch = self.scan("--min-score", "1")
        self.assertEqual((pairs, batch["skipped"]["first_turn"], batch["skipped"]["low_score"]), ([], 1, 1))
        pairs, _ = self.scan("--first-turns", "--min-score", "1")
        self.assertEqual([p["prev_assistant_response"] for p in pairs], [None])

    def test_dream_run_sessions_are_excluded(self):
        self.add_session(
            "nightly",
            "2026-12-01 03:00:00",
            [("Run the dream skill. [dream-run]", "ok", "2026-12-01T03:00:00Z"), (CORRECTION, "ok", "2026-12-01T03:05:00Z")],
        )
        self.add_correction_session("real", "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        self.cli("init")
        pairs, batch = self.scan()
        self.assertEqual([p["session_id"] for p in pairs], ["real"])
        self.assertEqual(batch["skipped"]["dream_run"], 2)

    def test_automated_and_relayed_messages_are_skipped(self):
        self.add_session(
            "s1",
            "2026-12-01 10:00:00",
            [
                ("do the work", "done", "2026-12-01T10:00:00Z"),
                ("<system_notification>\nnever do this again, stop\n</system_notification>", "ok", "2026-12-01T10:01:00Z"),
                ("Forwarded user message:\n\n> no, that is wrong\n\nCoordinator instructions:\n\nDo not stop.", "ok", "2026-12-01T10:02:00Z"),
                ('<canvas-context>\n- name="terminal"\n</canvas-context>', "ok", "2026-12-01T10:03:00Z"),
                ('Session "Build it" is waiting for you to decide whether to trust its repository.', "ok", "2026-12-01T10:04:00Z"),
            ],
        )
        self.cli("init")
        pairs, batch = self.scan()
        self.assertEqual(pairs, [])
        self.assertEqual(batch["skipped"]["automated"], 3)
        self.assertEqual(batch["skipped"]["relayed"], 1)

    def test_init_since_days_handles_both_timestamp_formats(self):
        self.add_session("old", "2026-11-01 10:00:00", [("a", "b", "2026-11-01 10:00:00"), ("c", "d", "2026-11-01T10:01:00.000Z")])
        ids = self.add_session("new", "2026-12-10 10:00:00", [("e", "f", "2026-12-10 10:00:00"), ("g", "h", "2026-12-10T10:01:00.000Z")])
        _, lines, _ = self.cli("--now", "2026-12-12T00:00:00Z", "init", "--since-days", "7")
        self.assertEqual(lines[0]["watermark"], ids[0] - 1)
        _, _, error = self.cli("init", ok=False)
        self.assertIn("already initialized", error)

    def test_session_store_is_never_written(self):
        self.add_correction_session("s1", "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        before = hashlib.sha256(self.store_file.read_bytes()).hexdigest()
        self.cli("init")
        pairs, batch = self.scan()
        self.record([{"turn_id": pairs[0]["turn_id"], "is_correction": True, "new_rule": NEW_RULE}])
        self.cli("commit-watermark", "--id", str(batch["watermark_to"]))
        self.assertEqual(hashlib.sha256(self.store_file.read_bytes()).hexdigest(), before)
        with dream.open_store(self.store_file) as store:
            with self.assertRaises(sqlite3.OperationalError):
                store.execute("CREATE TABLE x (a)")


class RecordTest(DreamTestCase):
    def test_rerun_is_idempotent_and_failed_commit_loses_nothing(self):
        self.add_correction_session("s1", "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        self.cli("init")
        pairs, batch = self.scan()
        judgments = [{"turn_id": pairs[0]["turn_id"], "is_correction": True, "new_rule": NEW_RULE}]
        self.assertEqual(self.record(judgments)["corrections"], 1)
        # The run stops before commit-watermark. The next scan sees the old watermark
        # but skips the judged turn, so nothing is judged twice.
        pairs, batch = self.scan()
        self.assertEqual(pairs, [])
        self.assertEqual(batch["skipped"]["already_judged"], 1)
        summary = self.record(judgments)
        self.assertEqual((summary["corrections"], summary["skipped_existing"]), (0, 1))
        self.assertEqual(self.rule()["repeat_count"], 1)
        _, lines, _ = self.cli("commit-watermark", "--id", str(batch["watermark_to"]))
        self.assertTrue(lines[0]["advanced"])
        pairs, batch = self.scan()
        self.assertEqual((pairs, batch["scanned_turns"]), ([], 0))

    def test_watermark_never_moves_back_or_past_the_store(self):
        ids = self.add_correction_session("s1", "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        self.cli("init")
        self.cli("commit-watermark", "--id", str(ids[1]))
        _, lines, _ = self.cli("commit-watermark", "--id", str(ids[0]))
        self.assertFalse(lines[0]["advanced"])
        self.assertEqual(lines[0]["watermark"], ids[1])
        code, _, error = self.cli("commit-watermark", "--id", "999", ok=False)
        self.assertEqual(code, 2)
        self.assertIn("outside", error)

    def test_rewind_judges_only_turns_with_no_judgment(self):
        a = self.add_correction_session("s1", "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        b = self.add_session("s2", "2026-12-02 10:00:00", [("one", "two", "2026-12-02T10:00:00Z"), ("fine, thanks", "ok", "2026-12-02T10:05:00Z")])
        self.cli("init")
        pairs, batch = self.scan("--min-score", "1")
        self.assertEqual([p["turn_id"] for p in pairs], [a[1]])
        self.record([{"turn_id": a[1], "is_correction": True, "new_rule": NEW_RULE}])
        self.cli("commit-watermark", "--id", str(batch["watermark_to"]))
        self.assertEqual(self.scan()[1]["scanned_turns"], 0)
        # Without --rewind a lower id changes nothing.
        _, lines, _ = self.cli("commit-watermark", "--id", "0")
        self.assertFalse(lines[0]["advanced"])
        self.assertEqual(self.scan()[1]["scanned_turns"], 0)
        # With --rewind the old turns come back. Judged turns stay skipped.
        _, lines, _ = self.cli("commit-watermark", "--id", "0", "--rewind")
        self.assertEqual((lines[0]["rewound"], lines[0]["watermark"]), (True, 0))
        _, status, _ = self.cli("status")
        self.assertIsNone(status[0]["scanned_through"])
        pairs, batch = self.scan()
        self.assertEqual([p["turn_id"] for p in pairs], [b[1]])
        self.assertEqual(batch["skipped"]["already_judged"], 1)
        self.assertEqual(self.events("rewind"), 1)
        self.record([{"turn_id": b[1], "is_correction": False, "reason": "thanks"}])
        self.cli("commit-watermark", "--id", str(batch["watermark_to"]))
        self.assertEqual(self.scan()[1]["scanned_turns"], 0)
        _, status, _ = self.cli("status")
        self.assertEqual(status[0]["scanned_through"], "2026-12-02T10:05:00Z")
        self.assertEqual(self.rule()["repeat_count"], 1)

    def test_limit_splits_a_run_into_batches(self):
        for n in range(3):
            self.add_correction_session("s%d" % n, "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        self.cli("init")
        seen = []
        for _ in range(5):
            pairs, batch = self.scan("--limit", "2")
            seen += [p["turn_id"] for p in pairs]
            self.cli("commit-watermark", "--id", str(batch["watermark_to"]))
            if not batch["remaining"]:
                break
        self.assertEqual(len(seen), 3)
        self.assertEqual(len(set(seen)), 3)

    def test_duplicates_merge_into_one_rule_with_counts(self):
        a = self.add_correction_session("s1", "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        b = self.add_correction_session("s2", "2026-12-02 10:00:00", "2026-12-02T10:00:00Z", "2026-12-02T10:05:00Z")
        c = self.add_session("s2b", "2026-12-03 10:00:00", [("x", "y", "2026-12-03T10:00:00Z"), (CORRECTION, "z", "2026-12-03T10:05:00Z")])
        self.cli("init")
        summary = self.record([
            {"turn_id": a[1], "is_correction": True, "new_rule": NEW_RULE},
            {"turn_id": b[1], "is_correction": True, "rule_key": "spaces"},
            {"turn_id": c[1], "is_correction": True, "new_rule": dict(NEW_RULE, key="again", title="use SPACES not tabs!")},
            {"turn_id": a[0], "is_correction": False, "reason": "new request"},
        ])
        self.assertEqual((summary["corrections"], summary["non_corrections"], summary["new_rules"]), (3, 1, [1]))
        rule = self.rule()
        self.assertEqual((rule["repeat_count"], rule["session_count"]), (3, 3))
        self.assertEqual((rule["first_seen"], rule["last_seen"]), ("2026-12-01T10:05:00Z", "2026-12-03T10:05:00Z"))

    def test_merge_command_moves_corrections_and_follows_the_chain(self):
        a = self.add_correction_session("s1", "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        b = self.add_correction_session("s2", "2026-12-02 10:00:00", "2026-12-02T10:00:00Z", "2026-12-02T10:05:00Z")
        self.cli("init")
        self.record([
            {"turn_id": a[1], "is_correction": True, "new_rule": NEW_RULE},
            {"turn_id": b[1], "is_correction": True, "new_rule": dict(NEW_RULE, title="Indent with spaces only")},
        ])
        self.assertEqual(self.rule(2)["repeat_count"], 1)
        self.cli("merge", "--from-id", "2", "--into-id", "1")
        self.assertEqual((self.rule(1)["repeat_count"], self.rule(1)["session_count"]), (2, 2))
        self.assertEqual((self.rule(2)["status"], self.rule(2)["merged_into"]), ("merged", 1))
        _, lines, _ = self.cli("rules", "--compact")
        self.assertEqual([r["id"] for r in lines], [1])

    def test_a_bad_item_rolls_back_the_whole_batch(self):
        ids = self.add_correction_session("s1", "2026-12-01 10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        self.cli("init")
        bad = dict(NEW_RULE, rule_text="x" * 300)
        code, _, error = self.cli(
            "record",
            stdin=json.dumps([
                {"turn_id": ids[0], "is_correction": False},
                {"turn_id": ids[1], "is_correction": True, "new_rule": bad},
            ]),
            ok=False,
        )
        self.assertEqual(code, 2)
        self.assertIn("rule_text", error)
        _, lines, _ = self.cli("status")
        self.assertEqual((lines[0]["judged_turns"], lines[0]["corrections"]), (0, 0))


class StatusFlowTest(DreamTestCase):
    def seed_ready_rule(self):
        ids = []
        for n, day in enumerate(("01", "02", "03")):
            ids.append(self.add_correction_session("seed%d" % n, "2026-12-%s 09:00:00" % day, "2026-12-%sT10:00:00Z" % day, "2026-12-%sT10:05:00Z" % day))
        self.cli("init")
        self.record(
            [{"turn_id": ids[0][1], "is_correction": True, "new_rule": NEW_RULE}]
            + [{"turn_id": i[1], "is_correction": True, "rule_key": "spaces"} for i in ids[1:]]
        )
        self.cli("--now", "2026-12-04T00:00:00Z", "score")

    def recur(self, session_id, created, fix_ts):
        ids = self.add_session(session_id, created, [("again", "tabs", fix_ts), (CORRECTION, "ok", fix_ts)])
        self.record([{"turn_id": ids[1], "is_correction": True, "rule_id": 1}])
        self.cli("commit-watermark", "--id", str(ids[1]))

    def test_candidate_becomes_ready_after_two_corrections_in_two_sessions(self):
        a = self.add_correction_session("s1", "2026-12-01 09:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        b = self.add_correction_session("s2", "2026-12-02 09:00:00", "2026-12-02T10:00:00Z", "2026-12-02T10:05:00Z")
        self.cli("init")
        self.record([{"turn_id": a[1], "is_correction": True, "new_rule": NEW_RULE}])
        _, lines, _ = self.cli("score")
        self.assertEqual(lines[0]["changes"], [])
        self.assertEqual(self.rule()["status"], "candidate")
        self.record([{"turn_id": b[1], "is_correction": True, "rule_id": 1}])
        _, lines, _ = self.cli("--now", "2026-12-04T00:00:00Z", "score")
        self.assertEqual([(c["from"], c["to"]) for c in lines[0]["changes"]], [("candidate", "ready")])
        _, lines, _ = self.cli("score")
        self.assertEqual(lines[0]["changes"], [])
        self.assertEqual(self.events("ready"), 1)

    def test_two_corrections_in_one_session_stay_candidate(self):
        rule_id = self.add_rule(1)
        second = self.add_turn("rule1", 2, CORRECTION, "Fixed.", "2026-12-02T11:00:00Z")
        self.record([{"turn_id": second, "is_correction": True, "rule_id": rule_id}])
        self.cli("score")
        self.assertEqual(self.rule(rule_id)["status"], "candidate")

    def test_full_cycle_ready_active_weak_strengthened_healed_and_regressed(self):
        self.seed_ready_rule()
        self.assertEqual(self.rule()["status"], "ready")
        _, lines, _ = self.cli("--now", "2026-12-04T12:00:00Z", "promote", "--rule-id", "1", "--via", "instructions")
        self.assertEqual((lines[0]["status"], lines[0]["active_since"]), ("queued", None))
        self.assertEqual(self.go_live("2026-12-05T00:00:00Z")["activated"], [1])
        self.assertEqual((self.rule()["status"], self.rule()["active_since"]), ("active", "2026-12-05T00:00:00Z"))

        # A long session that started before activation never saw the rule.
        self.add_session("old-long", "2026-12-04 08:00:00", [("a", "b", "2026-12-06T10:00:00Z"), (CORRECTION, "c", "2026-12-06T10:05:00Z")])
        conn = sqlite3.connect(self.store_file)
        old_turn = conn.execute("SELECT MAX(id) FROM turns").fetchone()[0]
        conn.close()
        self.record([{"turn_id": old_turn, "is_correction": True, "rule_id": 1}])
        self.cli("commit-watermark", "--id", str(old_turn))
        _, lines, _ = self.cli("--now", "2026-12-07T00:00:00Z", "score")
        self.assertEqual(lines[0]["changes"], [])
        self.assertEqual((self.rule()["status"], self.rule()["recurrences"], self.rule()["repeat_count"]), ("active", 0, 4))

        # A session that started after activation did see the rule. This is a recurrence.
        self.recur("new1", "2026-12-07 09:00:00", "2026-12-08T10:00:00Z")
        _, lines, _ = self.cli("--now", "2026-12-09T00:00:00Z", "score")
        self.assertEqual([(c["from"], c["to"]) for c in lines[0]["changes"]], [("active", "weak")])
        self.assertEqual((self.rule()["status"], self.rule()["recurrences"], self.rule()["weak_count"]), ("weak", 1, 1))

        # A stronger rewrite resets the baseline.
        _, lines, _ = self.cli(
            "--now", "2026-12-09T12:00:00Z", "strengthen", "--rule-id", "1",
            "--rule-text", "Always indent with spaces. Never write a tab character, even in Makefiles.", "--via", "instructions",
        )
        self.assertEqual((lines[0]["status"], lines[0]["revision"], lines[0]["active_since"]), ("queued", 2, None))
        self.cli("--now", "2026-12-09T13:00:00Z", "score")
        self.assertEqual(self.rule()["status"], "queued")
        self.go_live("2026-12-10T00:00:00Z", ref="def456")
        self.cli("--now", "2026-12-10T00:00:00Z", "score")
        self.assertEqual((self.rule()["status"], self.rule()["recurrences"]), ("active", 0))

        # No recurrence for 14 days, and the scan covers the whole window.
        conn = sqlite3.connect(self.store_file)
        conn.execute("INSERT INTO sessions (id, created_at) VALUES ('quiet', '2026-12-24 09:00:00')")
        conn.commit()
        conn.close()
        quiet = self.add_turn("quiet", 0, "add a test", "ok", "2026-12-24T10:00:00Z")
        self.cli("commit-watermark", "--id", str(quiet))
        _, lines, _ = self.cli("--now", "2026-12-24T11:00:00Z", "score")
        self.assertEqual([(c["from"], c["to"]) for c in lines[0]["changes"]], [("active", "healed")])
        self.assertIsNotNone(self.rule()["healed_at"])

        # The same correction returns after the rule healed. The rule is weak again.
        self.recur("late", "2026-12-25 09:00:00", "2026-12-26T10:00:00Z")
        _, lines, _ = self.cli("--now", "2026-12-27T00:00:00Z", "score")
        self.assertEqual([(c["from"], c["to"]) for c in lines[0]["changes"]], [("healed", "weak")])
        self.assertEqual((self.events("weak"), self.events("healed"), self.events("strengthened")), (2, 1, 1))
        stats = self.cli("dashboard")[1][0]["healing"]
        self.assertEqual((stats["weak"], stats["healed"], stats["rate"], stats["active"]), (2, 1, 33, 0))
        dashboard = self.cli("dashboard")[1][0]
        self.assertIn({"id": 1, "title": "Use spaces, not tabs", "scope": "user", "status": "weak",
                       "weak_count": 2, "reason": "repeated_weak"}, dashboard["attention"])

    def test_rule_does_not_heal_before_the_scan_covers_the_window(self):
        self.seed_ready_rule()
        self.cli("--now", "2026-12-04T12:00:00Z", "promote", "--rule-id", "1", "--via", "instructions")
        self.go_live("2026-12-05T00:00:00Z")
        self.cli("--now", "2026-12-30T00:00:00Z", "score")
        self.assertEqual(self.rule()["status"], "active")
        _, lines, _ = self.cli("--now", "2026-12-30T00:00:00Z", "score", "--heal-days", "1")
        self.assertEqual(lines[0]["changes"], [])

    def test_proposals_are_not_measured_until_applied(self):
        self.seed_ready_rule()
        conn = sqlite3.connect(self.home / "ledger.db")
        conn.execute("UPDATE rules SET scope = 'owner/repo' WHERE id = 1")
        conn.commit()
        conn.close()
        code, _, error = self.cli("promote", "--rule-id", "1", "--via", "instructions", ok=False)
        self.assertEqual(code, 2)
        self.assertIn("user scope", error)
        _, lines, _ = self.cli("--now", "2026-12-05T00:00:00Z", "promote", "--rule-id", "1", "--via", "proposal", "--ref", "AGENTS.md")
        self.assertEqual((lines[0]["status"], lines[0]["active_since"]), ("proposed", None))
        self.recur("new1", "2026-12-07 09:00:00", "2026-12-08T10:00:00Z")
        self.cli("--now", "2026-12-09T00:00:00Z", "score")
        self.assertEqual(self.rule()["status"], "proposed")
        _, lines, _ = self.cli("--now", "2026-12-10T00:00:00Z", "promote", "--rule-id", "1", "--via", "manual", "--ref", "merged PR")
        self.assertEqual((lines[0]["status"], lines[0]["active_since"]), ("active", "2026-12-10T00:00:00Z"))

    def test_candidates_need_force_to_promote(self):
        a = self.add_correction_session("s1", "2026-12-01 09:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        self.cli("init")
        self.record([{"turn_id": a[1], "is_correction": True, "new_rule": NEW_RULE}])
        code, _, error = self.cli("promote", "--rule-id", "1", "--via", "instructions", ok=False)
        self.assertEqual(code, 2)
        self.assertIn("--force", error)
        self.cli("promote", "--rule-id", "1", "--via", "instructions", "--force")
        self.assertEqual(self.rule()["status"], "queued")


class DashboardTest(DreamTestCase):
    def test_existing_ledger_schema_gains_actor_and_merge_undo_columns(self):
        self.home.mkdir(parents=True)
        old_schema = dream.SCHEMA.replace(
            "    detail TEXT,\n    actor TEXT NOT NULL DEFAULT 'nightly'\n",
            "    detail TEXT\n",
        ).replace("    redirected_ids TEXT NOT NULL DEFAULT '[]',\n", "")
        conn = sqlite3.connect(self.home / "ledger.db")
        conn.executescript(old_schema)
        conn.close()
        migrated = dream.open_ledger()
        event_columns = {row["name"] for row in migrated.execute("PRAGMA table_info(events)")}
        merge_columns = {row["name"] for row in migrated.execute("PRAGMA table_info(merge_snapshots)")}
        migrated.close()
        self.assertIn("actor", event_columns)
        self.assertIn("redirected_ids", merge_columns)

    def test_read_does_not_create_a_missing_ledger(self):
        code, _, error = self.cli("dashboard", ok=False)
        self.assertEqual(code, 2)
        self.assertIn("Dream ledger not found", error)
        self.assertFalse((self.home / "ledger.db").exists())

    def test_review_shows_source_words_and_keeps_retired_history(self):
        self.add_rule(1, scope="owner/repo")
        self.add_rule(2)
        self.cli("retire", "--rule-id", "1", "--if-current", "candidate:1")
        self.cli("promote", "--rule-id", "2", "--via", "instructions", "--force", "--if-current", "candidate:1")
        self.go_live("2026-12-05T09:00:00Z")
        before = (self.home / "ledger.db").read_bytes()
        data = self.cli("dashboard")[1][0]
        self.assertEqual(before, (self.home / "ledger.db").read_bytes())
        self.assertEqual((data["healing"]["active"], data["healing"]["rate"]), (1, None))
        first, second = data["rules"]
        self.assertEqual((first["scope"], first["status"], second["status"]), ("owner/repo", "retired", "active"))
        correction = first["corrections"][0]
        self.assertEqual(correction, {
            "rule_id": 1, "turn_id": 2, "ts": "2026-12-02T10:05:00Z", "session_id": "rule1",
            "user_text": CORRECTION, "repository": "owner/repo",
            "wrong_behavior": NEW_RULE["wrong_behavior"], "right_behavior": NEW_RULE["right_behavior"],
        })
        event = next(e for e in data["events"] if e["kind"] == "correction" and e["rule_id"] == 1)
        self.assertEqual(event["turn_id"], correction["turn_id"])
        push = next(e for e in data["events"] if e["kind"] == "pushed")
        self.assertEqual(push["data"], {"ref": "abc123", "activated": [2]})
        self.assertEqual(second["corrections"][0]["session_id"], "rule2")

    def test_turn_detail_reads_only_the_judged_exchange(self):
        self.add_rule(1)
        turn = self.cli("dashboard", "--turn-id", "2")[1][0]
        self.assertEqual((turn["assistant"], turn["user_text"]), ("Done. I indented with tabs.", CORRECTION))
        self.assertIn("did not judge", self.cli("dashboard", "--turn-id", "1", ok=False)[2])
        with sqlite3.connect(self.store_file) as store:
            store.execute("UPDATE turns SET session_id = 'other' WHERE id = 2")
        self.assertIn("no longer matches", self.cli("dashboard", "--turn-id", "2", ok=False)[2])

    def test_run_detail_respects_report_boundaries_and_actor(self):
        self.add_rule(1)
        self.cli("--now", "2026-12-04T00:00:00Z", "report")
        first_id = self.cli("dashboard")[1][0]["last_run"]["id"]
        self.cli("retire", "--rule-id", "1", "--actor", "dashboard")
        self.cli("--now", "2026-12-05T00:00:00Z", "record", stdin=json.dumps([
            {"turn_id": 1, "is_correction": False, "reason": "New request"},
        ]))
        self.cli("--now", "2026-12-06T00:00:00Z", "report")
        last_id = self.cli("dashboard")[1][0]["last_run"]["id"]
        first = self.cli("dashboard", "--run-id", str(first_id))[1][0]
        last = self.cli("dashboard", "--run-id", str(last_id))[1][0]
        self.assertEqual([e["kind"] for e in first["events"]], ["correction", "created"])
        self.assertEqual(last["events"], [])
        self.assertEqual(last["pairs"], [{"turn_id": 1, "is_correction": 0, "reason": "New request"}])

    def test_unchanged_text_does_not_restart_an_active_check(self):
        self.add_rule(1)
        self.cli("promote", "--rule-id", "1", "--via", "instructions", "--force")
        self.go_live("2026-12-05T09:00:00Z")
        code, _, _ = self.cli("strengthen", "--rule-id", "1", "--via", "instructions",
                              "--rule-text", " Follow  rule 1. ", "--if-current", "active:1", ok=False)
        self.assertEqual(code, 2)
        self.assertEqual((self.rule()["status"], self.rule()["revision"], self.events("strengthened")), ("active", 1, 0))

    def test_edit_does_not_promote_and_stale_actions_cannot_overwrite_a_change(self):
        self.add_rule(1)
        args = ("--rule-id", "1", "--if-current", "candidate:1")
        self.cli("strengthen", *args, "--via", "instructions", "--rule-text", "Use spaces.")
        self.assertEqual((self.rule()["status"], self.rule()["revision"], self.events("edited")), ("candidate", 2, 1))
        for action in [("retire",), ("promote", "--via", "instructions", "--force"),
                       ("strengthen", "--via", "instructions", "--rule-text", "Old edit.")]:
            code, _, error = self.cli(*action, *args, ok=False)
            self.assertEqual(code, 2)
            self.assertIn("Refresh", error)
        self.cli("promote", "--rule-id", "1", "--if-current", "candidate:2", "--via", "instructions", "--force")
        self.assertEqual(self.cli("retire", "--rule-id", "1", "--if-current", "candidate:2", ok=False)[0], 2)
        self.assertEqual((self.rule()["rule_text"], self.rule()["status"]), ("Use spaces.", "queued"))
        self.assertEqual(self.events("retired"), 0)

    def test_a_merge_does_not_redirect_a_stale_rejection(self):
        self.add_rule(1)
        self.add_rule(2)
        self.cli("merge", "--from-id", "1", "--into-id", "2")
        code, _, _ = self.cli("retire", "--rule-id", "1", "--if-current", "candidate:1", ok=False)
        self.assertEqual(code, 2)
        self.assertEqual(self.rule(2)["status"], "candidate")
        self.assertEqual(len(self.cli("dashboard")[1][0]["rules"]), 1)

    def test_rejection_survives_another_correction_with_the_same_title_and_scope(self):
        self.add_rule(1)
        self.cli("retire", "--rule-id", "1")
        turn = self.add_turn("rule1", 2, CORRECTION, "ok", "2026-12-03T00:00:00Z")
        result = self.record([{"turn_id": turn, "is_correction": True, "new_rule": dict(NEW_RULE, title="Rule 1")}])
        self.assertEqual(result["new_rules"], [])
        self.cli("score", "--ready-repeats", "1", "--ready-sessions", "1")
        self.assertEqual((self.rule()["status"], self.rule()["repeat_count"]), ("retired", 2))

    def test_dashboard_returns_run_metrics_pending_push_and_attention(self):
        rule_id = self.add_rule(1)
        self.cli("promote", "--rule-id", str(rule_id), "--via", "instructions", "--force")
        self.cli("render-instructions", "--target", str(self.instructions), "--cap", "0")
        dashboard = self.cli("--now", "2026-12-16T00:00:00Z", "dashboard")[1][0]
        self.assertTrue(dashboard["pending_push"])
        self.assertEqual(dashboard["pending_render"]["rules"], {})
        self.assertEqual([item["id"] for item in dashboard["render_overflow"]], [rule_id])
        self.assertEqual(dashboard["corrections_per_day"], {"count": 1, "days": 14, "rate": 0.1})
        self.assertEqual(dashboard["attention"][0]["reason"], "overflow")

    def test_dashboard_events_keep_actor_and_rewrite_before_and_after(self):
        self.add_rule(1)
        self.cli(
            "strengthen", "--rule-id", "1", "--if-current", "candidate:1", "--via", "instructions",
            "--rule-text", "Use spaces for every indentation.", "--actor", "dashboard",
        )
        dashboard = self.cli("dashboard")[1][0]
        edited = next(event for event in dashboard["events"] if event["kind"] == "edited")
        self.assertEqual(edited["actor"], "dashboard")
        self.assertEqual(edited["data"]["before"], "Follow rule 1.")
        self.assertEqual(edited["data"]["after"], "Use spaces for every indentation.")

    def test_merge_history_can_be_undone_without_losing_corrections(self):
        source_id = self.add_rule(1)
        target_id = self.add_rule(2)
        self.cli("merge", "--from-id", str(source_id), "--into-id", str(target_id))
        dashboard = self.cli("dashboard")[1][0]
        merge = dashboard["merges"][0]
        self.assertEqual(dashboard["merged_rules"][0]["merged_into"], target_id)
        self.assertEqual({c["turn_id"] for c in dashboard["rules"][0]["corrections"]}, {2, 4})
        self.assertEqual((merge["source_id"], merge["target_id"]), (source_id, target_id))
        self.assertEqual(merge["correction_count"], 1)
        self.assertEqual(
            (self.rule(source_id)["status"], self.rule(source_id)["merged_into"]),
            ("merged", target_id),
        )

        self.cli(
            "unmerge", "--merge-id", str(merge["id"]),
            "--if-current", "merged:1,candidate:1", "--actor", "dashboard",
        )
        self.assertEqual(
            (self.rule(source_id)["status"], self.rule(source_id)["merged_into"]),
            ("candidate", None),
        )
        conn = sqlite3.connect(self.home / "ledger.db")
        owners = conn.execute(
            "SELECT rule_id, COUNT(*) FROM corrections GROUP BY rule_id ORDER BY rule_id"
        ).fetchall()
        conn.close()
        self.assertEqual(owners, [(source_id, 1), (target_id, 1)])
        dashboard = self.cli("dashboard")[1][0]
        self.assertIsNotNone(dashboard["merges"][0]["undone_at"])
        undone = next(event for event in dashboard["events"] if event["kind"] == "unmerged")
        self.assertEqual(undone["actor"], "dashboard")

    def test_unmerge_rejects_stale_target_revision(self):
        source_id = self.add_rule(1)
        target_id = self.add_rule(2)
        self.cli("merge", "--from-id", str(source_id), "--into-id", str(target_id))
        merge_id = self.cli("dashboard")[1][0]["merges"][0]["id"]
        self.cli(
            "strengthen", "--rule-id", str(target_id), "--via", "instructions",
            "--rule-text", "Update the target rule.",
        )
        code, _, error = self.cli(
            "unmerge", "--merge-id", str(merge_id), "--if-current", "merged:1,candidate:1", ok=False,
        )
        self.assertEqual(code, 2)
        self.assertIn("changed", error)
        self.assertEqual(self.rule(source_id)["status"], "merged")


class RenderTest(DreamTestCase):
    def render(self, *extra, ok=True):
        return self.cli("--now", "2026-12-16T12:00:00Z", "render-instructions", "--target", str(self.instructions), *extra, ok=ok)

    def queue(self, rule_id):
        self.cli("promote", "--rule-id", str(rule_id), "--via", "instructions", "--force")

    def test_render_rewrites_only_the_block_and_is_stable(self):
        before = self.instructions.read_text()
        self.assertEqual(self.render()[1][0]["changed"], True)  # the empty block gets its intro line
        empty = self.instructions.read_text()
        self.assertIn("No learned rules yet.", empty)
        self.assertEqual(self.render()[1][0]["changed"], False)
        rule_id = self.add_rule(1)
        self.queue(rule_id)
        result = self.render()[1][0]
        text = self.instructions.read_text()
        head, tail = before.split(dream.BLOCK_START)[0], before.split(dream.BLOCK_END)[1]
        self.assertTrue(text.startswith(head + dream.BLOCK_START))
        self.assertTrue(text.endswith(dream.BLOCK_END + tail))
        self.assertIn("- Follow rule 1.", text)
        self.assertNotIn("No learned rules yet.", text)
        self.assertEqual(result["rendered"], [rule_id])
        self.assertTrue(result["commit_message"].startswith("dream: update learned corrections (2026-12-16)\n"))
        self.assertIn("- add #1 Rule 1: Follow rule 1.", result["commit_message"])
        self.assertEqual(self.render()[1][0]["changed"], False)

    def test_bad_markers_fail_and_leave_the_file_alone(self):
        cases = {
            "missing": "# Title\nno markers\n",
            "duplicated": INSTRUCTIONS + dream.BLOCK_START + "\n" + dream.BLOCK_END + "\n",
            "reversed": dream.BLOCK_END + "\n" + dream.BLOCK_START + "\n",
            "only start": dream.BLOCK_START + "\n",
        }
        for name, content in cases.items():
            with self.subTest(name):
                self.instructions.write_text(content)
                code, _, error = self.render(ok=False)
                self.assertEqual(code, 2)
                self.assertIn("marker", error)
                self.assertEqual(self.instructions.read_text(), content)

    def test_only_user_scope_rules_are_rendered(self):
        repo_rule = self.add_rule(1, scope="owner/repo")
        code, _, error = self.cli("promote", "--rule-id", str(repo_rule), "--via", "instructions", "--force", ok=False)
        self.assertEqual(code, 2)
        self.cli("promote", "--rule-id", str(repo_rule), "--via", "proposal", "--force")
        self.assertEqual(self.render()[1][0]["rendered"], [])
        self.assertNotIn("Follow rule 1.", self.instructions.read_text())

    def test_cap_keeps_extra_rules_out_of_the_file_and_the_clock(self):
        ids = [self.add_rule(n) for n in (1, 2, 3)]
        for rule_id in ids:
            self.queue(rule_id)
        result = self.render("--cap", "2")[1][0]
        self.assertEqual(result["rendered"], ids[:2])
        self.assertEqual([r["id"] for r in result["overflow"]], [ids[2]])
        self.assertNotIn("Follow rule 3.", self.instructions.read_text())
        _, lines, _ = self.cli("--now", "2026-12-16T13:00:00Z", "activate", "--ref", "abc123")
        self.assertEqual(lines[0]["activated"], ids[:2])
        self.assertEqual(self.rule(ids[2])["status"], "queued")
        _, lines, _ = self.cli("--now", "2026-12-16T14:00:00Z", "report")
        self.assertIn("Over the instructions cap", Path(lines[0]["report"]).read_text())

    def test_dry_run_changes_neither_file_nor_ledger(self):
        rule_id = self.add_rule(1)
        self.queue(rule_id)
        before = self.instructions.read_text()
        result = self.render("--dry-run")[1][0]
        self.assertEqual((result["changed"], result["rendered"]), (True, [rule_id]))
        self.assertEqual(self.instructions.read_text(), before)
        code, _, error = self.cli("activate", "--ref", "abc123", ok=False)
        self.assertEqual(code, 2)
        self.assertIn("Nothing is pending", error)

    def test_retired_rule_leaves_the_block(self):
        rule_id = self.add_rule(1)
        self.queue(rule_id)
        self.render()
        self.go_live("2026-12-16T13:00:00Z")
        self.cli("retire", "--rule-id", str(rule_id), "--reason", "wrong")
        result = self.render()[1][0]
        self.assertEqual([item["rule_id"] for item in result["removed"]], [rule_id])
        self.assertIn("- remove #1 Rule 1: Follow rule 1.", result["commit_message"])
        self.assertNotIn("Follow rule 1.", self.instructions.read_text())

    def test_activate_skips_a_rule_reworded_after_the_render(self):
        rule_id = self.add_rule(1)
        self.queue(rule_id)
        self.render()
        self.cli("strengthen", "--rule-id", str(rule_id), "--rule-text", "Follow rule 1 always.", "--via", "instructions")
        _, lines, _ = self.cli("activate", "--ref", "abc123")
        self.assertEqual(lines[0]["activated"], [])
        self.assertEqual(self.rule(rule_id)["status"], "queued")


class ReportTest(DreamTestCase):
    def test_report_lists_pending_weak_and_heal_rate(self):
        ids = []
        for n, day in enumerate(("01", "02", "03")):
            ids.append(self.add_correction_session("r%d" % n, "2026-12-%s 09:00:00" % day, "2026-12-%sT10:00:00Z" % day, "2026-12-%sT10:05:00Z" % day))
        self.cli("init")
        self.record(
            [{"turn_id": ids[0][1], "is_correction": True, "new_rule": NEW_RULE}]
            + [{"turn_id": i[1], "is_correction": True, "rule_key": "spaces"} for i in ids[1:]]
        )
        self.cli("--now", "2026-12-04T00:00:00Z", "score")
        _, lines, _ = self.cli("--now", "2026-12-04T01:00:00Z", "report", "--note", "store_memory was not available.")
        report = Path(lines[0]["report"]).read_text()
        rules = Path(lines[0]["rules"]).read_text()
        self.assertIn("Ready. User rules wait for your Promote action.", report)
        self.assertIn("store_memory was not available.", report)
        self.assertIn("Heal rate: not known yet", report)
        self.assertIn("## Pending promotion", rules)
        self.assertIn("Indent code with spaces. Never use tab characters.", rules)
        self.assertTrue(report.startswith("# 1 decision waits\n"))
        self.assertIn("- Pairs judged: 3", report)
        self.assertIn("- Corrections: 3", report)
        self.assertIn("- Healed: 0", report)
        dashboard = self.cli("dashboard")[1][0]
        self.assertEqual(
            (dashboard["last_run"]["pairs_judged"], dashboard["last_run"]["corrections"],
             dashboard["last_run"]["new_rules"]),
            (3, 3, 1),
        )


if __name__ == "__main__":
    unittest.main()
