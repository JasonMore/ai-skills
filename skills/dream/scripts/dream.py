#!/usr/bin/env python3
"""Dream: a correction ledger for Copilot sessions.

Reads the local Copilot session store read-only. Keeps a ledger of the times
the user corrected the agent, and the rules learned from them. The ledger
measures whether a rule works: an active rule with no recurrence is healed, and
an active rule that recurs is weak. Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

MARKER = "[dream-run]"
READY_MIN_REPEATS = 2
READY_MIN_SESSIONS = 2
HEAL_DAYS = 14
MAX_TITLE = 80
MAX_RULE_TEXT = 199
UTC = dt.timezone.utc
SCOPE_RE = re.compile(r"^(user|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$")
IN_EFFECT = ("active", "weak", "healed")
LIVE = ("candidate", "ready", "queued", "proposed", "active", "weak", "healed")
BLOCK_START = "<!-- dream:start -->"
BLOCK_END = "<!-- dream:end -->"
BLOCK_INTRO = "Dream rewrites this block each night from corrections that repeat. Do not edit it by hand."
DEFAULT_CAP = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    title_key TEXT NOT NULL,
    wrong_behavior TEXT NOT NULL,
    right_behavior TEXT NOT NULL,
    rule_text TEXT NOT NULL,
    scope TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'candidate',
    repeat_count INTEGER NOT NULL DEFAULT 0,
    session_count INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT,
    last_seen TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    active_since TEXT,
    recurrences INTEGER NOT NULL DEFAULT 0,
    weak_count INTEGER NOT NULL DEFAULT 0,
    weak_at TEXT,
    healed_at TEXT,
    promoted_via TEXT,
    promoted_ref TEXT,
    promoted_at TEXT,
    merged_into INTEGER REFERENCES rules(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rules_status ON rules(status);
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER NOT NULL REFERENCES rules(id),
    turn_id INTEGER NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    ts TEXT NOT NULL,
    session_started TEXT,
    repository TEXT,
    wrong_behavior TEXT,
    right_behavior TEXT,
    user_text TEXT,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_corrections_rule ON corrections(rule_id);
CREATE TABLE IF NOT EXISTS judgments (
    turn_id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    is_correction INTEGER NOT NULL,
    reason TEXT,
    judged_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    rule_id INTEGER,
    kind TEXT NOT NULL,
    detail TEXT,
    actor TEXT NOT NULL DEFAULT 'nightly'
);
CREATE TABLE IF NOT EXISTS merge_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_rule_id INTEGER NOT NULL REFERENCES rules(id),
    target_rule_id INTEGER NOT NULL REFERENCES rules(id),
    source_before TEXT NOT NULL,
    target_before TEXT NOT NULL,
    correction_ids TEXT NOT NULL,
    redirected_ids TEXT NOT NULL DEFAULT '[]',
    merged_event_id INTEGER NOT NULL REFERENCES events(id),
    created_at TEXT NOT NULL,
    undone_at TEXT
);
"""

# Each signal is (pattern, weight, label). The score only decides which
# messages the agent reads. The agent makes the real judgment.
SIGNALS = [
    (r"^\s*(no|nope|wrong|incorrect|stop|wait|undo|revert)\b", 3, "opens with a negation"),
    (r"\b(that|this|it)(\'?s| is) (not|wrong|incorrect)\b", 3, "says it is wrong"),
    (r"\bnot what i (asked|wanted|meant|said|expected)\b", 3, "not what i asked"),
    (r"\bi (already |just )?(said|told you|asked|mentioned|meant|wrote)\b", 3, "i said"),
    (r"\byou (forgot|missed|ignored|skipped|didn\'?t|did not|keep|still|should(n\'?t| not| have))\b", 2, "you did or missed"),
    (r"\bwhy (did|didn\'?t|are|aren\'?t|do|isn\'?t|wasn\'?t|would)\b", 2, "why did it"),
    (r"\bi (don\'?t|do not|didn\'?t|did not) (want|need|like|ask)\b", 2, "i do not want"),
    (r"\bplease (don\'?t|do not|stop|never)\b", 2, "please do not"),
    (r"\b(don\'?t|do not|never|stop|quit)\b", 1, "do not"),
    (r"\bshould(n\'?t| not| have)\b", 1, "should"),
    (r"\binstead\b", 1, "instead"),
    (r"\b(again|still|keep (doing|making|using|adding))\b", 1, "again"),
    (r"\b(always|from now on|going forward|next time|remember (to|that))\b", 1, "standing rule"),
    (r"\b(wrong|incorrect|mistake|bad|broken)\b", 1, "wrong"),
    (r"\b(revert|undo|roll ?back)\b", 1, "revert"),
    (r"\bnot (right|correct|good|helpful|working|needed|necessary)\b", 1, "not right"),
    (r"\btoo (long|verbose|much|many|wordy|big)\b", 1, "too much"),
    (r"\b(ignore|ignoring|ignored)\b", 1, "ignore"),
]
SIGNAL_RES = [(re.compile(p, re.I), w, label) for p, w, label in SIGNALS]
LONG_MESSAGE = 3000
MEDIUM_MESSAGE = 600
# Pairs with no keyword signal are cheap to judge, so keep their text short.
LOW_SCORE_MAX_CHARS = 800

BLOCK_RES = [
    re.compile(r"<skill-context\b.*?</skill-context>", re.S),
    re.compile(r"<system_notification>.*?</system_notification>", re.S),
    re.compile(r"<canvas-context>.*?</canvas-context>", re.S),
]
AUTOMATED_RES = [
    re.compile(r'^Session ".*" finished processing\.?$', re.S),
    re.compile(r"^Child session needs your input\.?$"),
    re.compile(r'^Session ".*" is waiting for you\b.*$', re.S),
    re.compile(r'^Session ".*" is waiting for plan approval\.?$', re.S),
]
# A coordinator session relays the user's own words into child sessions. The
# original message is already in the coordinator session, so skip the copy.
RELAYED_RE = re.compile(
    r"^(Forwarded user message|User request|User-directed|New request|New task)\b|\bCoordinator instructions:"
)


class DreamError(Exception):
    """A user-facing error. The CLI prints it and exits with status 2."""


# ---------------------------------------------------------------- time


def parse_ts(value):
    """Parse an ISO or SQLite timestamp into an aware UTC datetime."""
    if not value:
        return None
    text = str(value).strip().replace(" ", "T", 1)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), text, count=1)
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def fmt_ts(value: dt.datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def norm_ts(value):
    parsed = parse_ts(value)
    return fmt_ts(parsed) if parsed else None


def current_time(override=None) -> str:
    if override:
        normalized = norm_ts(override)
        if not normalized:
            raise DreamError("Cannot read the --now value: %s" % override)
        return normalized
    return fmt_ts(dt.datetime.now(UTC))


# ---------------------------------------------------------------- storage


def home_dir() -> Path:
    override = os.environ.get("DREAM_HOME")
    return Path(override).expanduser() if override else Path.home() / ".copilot" / "dream"


def store_path(arg=None) -> Path:
    chosen = arg or os.environ.get("DREAM_SESSION_STORE")
    if chosen:
        return Path(chosen).expanduser()
    return Path.home() / ".copilot" / "session-store.db"


@contextlib.contextmanager
def open_store(path: Path):
    """Open the session store read-only. This tool never writes to it."""
    if not path.is_file():
        raise DreamError("Session store not found: %s" % path)
    conn = sqlite3.connect("file:%s?mode=ro" % quote(str(path)), uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    try:
        yield conn
    finally:
        conn.close()


def open_ledger() -> sqlite3.Connection:
    home = home_dir()
    home.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(home / "ledger.db"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    event_columns = {row["name"] for row in conn.execute("PRAGMA table_info(events)")}
    if "actor" not in event_columns:
        conn.execute("ALTER TABLE events ADD COLUMN actor TEXT NOT NULL DEFAULT 'nightly'")
    merge_columns = {row["name"] for row in conn.execute("PRAGMA table_info(merge_snapshots)")}
    if "redirected_ids" not in merge_columns:
        conn.execute("ALTER TABLE merge_snapshots ADD COLUMN redirected_ids TEXT NOT NULL DEFAULT '[]'")
    return conn


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key, value):
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def delete_meta(conn, key):
    conn.execute("DELETE FROM meta WHERE key = ?", (key,))


def log_event(conn, now, rule_id, kind, detail="", actor="nightly"):
    conn.execute(
        "INSERT INTO events (ts, rule_id, kind, detail, actor) VALUES (?, ?, ?, ?, ?)",
        (now, rule_id, kind, detail, actor),
    )


def require_watermark(conn) -> int:
    value = get_meta(conn, "watermark")
    if value is None:
        raise DreamError("The ledger has no watermark. Run the init command first.")
    return int(value)


# ---------------------------------------------------------------- text


def clean_message(text) -> str:
    """Remove injected skill and system blocks. Return '' for automated text."""
    text = text or ""
    for rx in BLOCK_RES:
        text = rx.sub("", text)
    text = text.strip()
    if not text or any(rx.match(text) for rx in AUTOMATED_RES):
        return ""
    return text


def keyword_score(text: str):
    head = text[:2000]
    score = 0
    labels = []
    for rx, weight, label in SIGNAL_RES:
        if rx.search(head):
            score += weight
            labels.append(label)
    # Real corrections are short. Long text is usually a pasted log or an agent report.
    if len(text) > LONG_MESSAGE:
        score -= 2
        labels.append("long paste")
    elif len(text) > MEDIUM_MESSAGE:
        score -= 1
        labels.append("long message")
    return max(score, 0), labels


def clip(text, head, tail=0):
    text = text or ""
    if len(text) <= head + tail + 40:
        return text
    cut = len(text) - head - tail
    middle = "\n[... %d characters cut ...]\n" % cut
    return text[:head] + middle + (text[-tail:] if tail else "")


def title_key(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", title.lower()))


def one_line(text, width=110):
    flat = " ".join((text or "").split())
    return flat if len(flat) <= width else flat[: width - 3] + "..."


# ---------------------------------------------------------------- init and scan


def do_init(ledger, store, now, since_days, force):
    existing = get_meta(ledger, "watermark")
    if existing is not None and not force:
        raise DreamError(
            "The ledger is already initialized at watermark %s. Use --force to reset it." % existing
        )
    max_id = store.execute("SELECT COALESCE(MAX(id), 0) FROM turns").fetchone()[0]
    watermark = 0
    if since_days is not None:
        cutoff = parse_ts(now) - dt.timedelta(days=since_days)
        cutoff_text = cutoff.strftime("%Y-%m-%dT%H:%M:%S")
        first = store.execute(
            "SELECT MIN(id) FROM turns WHERE replace(substr(timestamp, 1, 19), ' ', 'T') >= ?",
            (cutoff_text,),
        ).fetchone()[0]
        watermark = (first - 1) if first is not None else max_id
    with transaction(ledger):
        set_meta(ledger, "watermark", watermark)
        set_meta(ledger, "initialized_at", now)
        if since_days is not None:
            set_meta(ledger, "since_days", since_days)
        log_event(ledger, now, None, "init", "watermark=%d since_days=%s" % (watermark, since_days))
    return {"watermark": watermark, "max_turn_id": max_id, "since_days": since_days}


def previous_turn(store, session_id, turn_index):
    return store.execute(
        "SELECT turn_index, user_message, assistant_response FROM turns "
        "WHERE session_id = ? AND turn_index < ? ORDER BY turn_index DESC LIMIT 1",
        (session_id, turn_index),
    ).fetchone()


def do_scan(ledger, store, limit, min_score, max_chars, first_turns=False):
    watermark = require_watermark(ledger)
    marker_sessions = {
        row[0]
        for row in store.execute(
            "SELECT DISTINCT session_id FROM turns WHERE instr(user_message, ?) > 0", (MARKER,)
        )
    }
    stats = {"dream_run": 0, "already_judged": 0, "automated": 0, "relayed": 0, "first_turn": 0, "low_score": 0}
    session_cache = {}
    pairs = []
    cursor = watermark
    scanned = 0
    finished = False
    while not finished:
        rows = store.execute(
            "SELECT id, session_id, turn_index, user_message, timestamp FROM turns "
            "WHERE id > ? ORDER BY id LIMIT 500",
            (cursor,),
        ).fetchall()
        if not rows:
            break
        for row in rows:
            cursor = row["id"]
            scanned += 1
            if row["session_id"] in marker_sessions:
                stats["dream_run"] += 1
            elif ledger.execute("SELECT 1 FROM judgments WHERE turn_id = ?", (row["id"],)).fetchone():
                stats["already_judged"] += 1
            else:
                text = clean_message(row["user_message"])
                if not text:
                    stats["automated"] += 1
                elif RELAYED_RE.search(text):
                    stats["relayed"] += 1
                else:
                    # A first message cannot correct an earlier turn. It is a kickoff or an automation prompt.
                    previous = previous_turn(store, row["session_id"], row["turn_index"])
                    score, labels = keyword_score(text)
                    if previous is None and not first_turns:
                        stats["first_turn"] += 1
                    elif score < min_score:
                        stats["low_score"] += 1
                    else:
                        pairs.append(build_pair(store, row, text, score, labels, previous, session_cache, max_chars))
            if len(pairs) >= limit:
                finished = True
                break
    # The keyword score only orders the pairs. It never removes one.
    pairs.sort(key=lambda pair: (-pair["score"], pair["turn_id"]))
    remaining = (
        store.execute("SELECT 1 FROM turns WHERE id > ? LIMIT 1", (cursor,)).fetchone() is not None
    )
    batch = {
        "type": "batch",
        "pairs": len(pairs),
        "scanned_turns": scanned,
        "skipped": stats,
        "watermark_from": watermark,
        "watermark_to": cursor,
        "remaining": remaining,
    }
    return pairs, batch


def build_pair(store, row, text, score, labels, previous, session_cache, max_chars):
    session_id = row["session_id"]
    if session_id not in session_cache:
        info = store.execute(
            "SELECT repository, summary FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        session_cache[session_id] = (info["repository"], info["summary"]) if info else (None, None)
    repository, summary = session_cache[session_id]
    if score < 1:
        max_chars = min(max_chars, LOW_SCORE_MAX_CHARS)
    return {
        "type": "pair",
        "turn_id": row["id"],
        "session_id": session_id,
        "turn_index": row["turn_index"],
        "timestamp": norm_ts(row["timestamp"]),
        "repository": repository,
        "session_summary": one_line(summary, 160) if summary else None,
        "score": score,
        "signals": labels,
        "user_message": clip(text, int(max_chars * 0.7), int(max_chars * 0.3)),
        "prev_user_message": clip(clean_message(previous["user_message"]), 500, 200) if previous else None,
        "prev_assistant_response": clip(previous["assistant_response"], int(max_chars * 0.4), int(max_chars * 0.6))
        if previous
        else None,
    }


def do_commit_watermark(ledger, store, now, new_id, rewind=False):
    current = require_watermark(ledger)
    max_id = store.execute("SELECT COALESCE(MAX(id), 0) FROM turns").fetchone()[0]
    if new_id < 0 or new_id > max_id:
        raise DreamError("Turn id %d is outside 0 to the newest turn id %d." % (new_id, max_id))
    row = store.execute("SELECT timestamp FROM turns WHERE id = ?", (new_id,)).fetchone()
    if new_id < current and rewind:
        # Judged turns stay judged, so a rewind only brings back turns with no judgment.
        # The scan coverage claim moves back too. A rule cannot heal on turns that were not fully judged.
        with transaction(ledger):
            set_meta(ledger, "watermark", new_id)
            if row:
                set_meta(ledger, "scanned_through", norm_ts(row["timestamp"]) or now)
            else:
                delete_meta(ledger, "scanned_through")
            log_event(ledger, now, None, "rewind", "watermark %d to %d" % (current, new_id))
        return {"watermark": new_id, "advanced": False, "rewound": True, "from": current}
    if new_id <= current:
        return {"watermark": current, "advanced": False}
    with transaction(ledger):
        set_meta(ledger, "watermark", new_id)
        set_meta(ledger, "last_scan_at", now)
        if row:
            set_meta(ledger, "scanned_through", norm_ts(row["timestamp"]) or now)
    return {"watermark": new_id, "advanced": True}


# ---------------------------------------------------------------- rules


def resolve_rule(conn, rule_id):
    """Follow the merge chain to the live rule. Raise when it does not exist."""
    seen = set()
    while True:
        row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        if row is None:
            raise DreamError("Rule %s does not exist." % rule_id)
        if row["merged_into"] is None:
            return row
        if row["id"] in seen:
            raise DreamError("Rule %s has a merge loop." % rule_id)
        seen.add(row["id"])
        rule_id = row["merged_into"]


def validate_rule_fields(data, label):
    values = {}
    for field in ("title", "wrong_behavior", "right_behavior", "rule_text"):
        value = (data.get(field) or "").strip()
        if not value:
            raise DreamError("%s needs a non-empty %s." % (label, field))
        values[field] = value
    values["rule_text"] = " ".join(values["rule_text"].split())
    if "dream:start" in values["rule_text"] or "dream:end" in values["rule_text"]:
        raise DreamError("%s: rule_text must not contain a dream marker." % label)
    if len(values["title"]) > MAX_TITLE:
        raise DreamError("%s: title is longer than %d characters." % (label, MAX_TITLE))
    if len(values["rule_text"]) > MAX_RULE_TEXT:
        raise DreamError("%s: rule_text is longer than %d characters." % (label, MAX_RULE_TEXT))
    scope = (data.get("scope") or "user").strip()
    if not SCOPE_RE.match(scope):
        raise DreamError("%s: scope must be 'user' or 'owner/repo'." % label)
    values["scope"] = scope
    return values


def create_rule(conn, now, fields):
    key = title_key(fields["title"])
    existing = conn.execute(
        "SELECT id FROM rules WHERE title_key = ? AND scope = ? AND merged_into IS NULL "
        "ORDER BY status = 'retired', id LIMIT 1",
        (key, fields["scope"]),
    ).fetchone()
    if existing:
        return existing["id"], False
    cursor = conn.execute(
        "INSERT INTO rules (title, title_key, wrong_behavior, right_behavior, rule_text, scope, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            fields["title"],
            key,
            fields["wrong_behavior"],
            fields["right_behavior"],
            fields["rule_text"],
            fields["scope"],
            now,
            now,
        ),
    )
    log_event(conn, now, cursor.lastrowid, "created", fields["title"])
    return cursor.lastrowid, True


def fetch_turn(store, turn_id):
    row = store.execute(
        "SELECT t.id, t.session_id, t.turn_index, t.user_message, t.timestamp, "
        "s.repository, s.created_at AS session_created "
        "FROM turns t LEFT JOIN sessions s ON s.id = t.session_id WHERE t.id = ?",
        (turn_id,),
    ).fetchone()
    if row is None:
        raise DreamError("Turn id %s is not in the session store." % turn_id)
    started = norm_ts(row["session_created"])
    if not started:
        first = store.execute(
            "SELECT MIN(timestamp) FROM turns WHERE session_id = ?", (row["session_id"],)
        ).fetchone()[0]
        started = norm_ts(first)
    return row, started


def do_record(ledger, store, now, payload):
    items = payload.get("judgments") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise DreamError("The input must be a JSON list or an object with a 'judgments' list.")
    summary = {"corrections": 0, "non_corrections": 0, "skipped_existing": 0, "new_rules": [], "linked": {}}
    keymap = {}
    with transaction(ledger):
        for index, item in enumerate(items):
            label = "Item %d" % index
            if not isinstance(item, dict) or "turn_id" not in item:
                raise DreamError("%s needs a turn_id." % label)
            turn_id = int(item["turn_id"])
            if ledger.execute("SELECT 1 FROM judgments WHERE turn_id = ?", (turn_id,)).fetchone():
                summary["skipped_existing"] += 1
                continue
            row, started = fetch_turn(store, turn_id)
            is_correction = bool(item.get("is_correction"))
            ledger.execute(
                "INSERT INTO judgments (turn_id, session_id, turn_index, is_correction, reason, judged_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (turn_id, row["session_id"], row["turn_index"], int(is_correction), item.get("reason"), now),
            )
            if not is_correction:
                summary["non_corrections"] += 1
                continue
            rule = link_rule(ledger, now, item, keymap, label, summary)
            ledger.execute(
                "INSERT INTO corrections (rule_id, turn_id, session_id, turn_index, ts, session_started, "
                "repository, wrong_behavior, right_behavior, user_text, recorded_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rule["id"],
                    turn_id,
                    row["session_id"],
                    row["turn_index"],
                    norm_ts(row["timestamp"]) or now,
                    started,
                    row["repository"],
                    (item.get("wrong") or rule["wrong_behavior"]),
                    (item.get("right") or rule["right_behavior"]),
                    clip(clean_message(row["user_message"]), 1400, 600),
                    now,
                ),
            )
            log_event(ledger, now, rule["id"], "correction", "turn %d" % turn_id)
            summary["corrections"] += 1
            summary["linked"][str(rule["id"])] = summary["linked"].get(str(rule["id"]), 0) + 1
        refresh_counts(ledger, now)
    return summary


def link_rule(conn, now, item, keymap, label, summary):
    if item.get("rule_id") is not None:
        return resolve_rule(conn, int(item["rule_id"]))
    if item.get("rule_key"):
        if item["rule_key"] not in keymap:
            raise DreamError("%s uses rule_key %r before a new_rule defines it." % (label, item["rule_key"]))
        return resolve_rule(conn, keymap[item["rule_key"]])
    new_rule = item.get("new_rule")
    if not isinstance(new_rule, dict):
        raise DreamError("%s is a correction and needs rule_id, rule_key, or new_rule." % label)
    fields = validate_rule_fields(new_rule, label)
    rule_id, created = create_rule(conn, now, fields)
    if created:
        summary["new_rules"].append(rule_id)
    if new_rule.get("key"):
        keymap[new_rule["key"]] = rule_id
    return resolve_rule(conn, rule_id)


def refresh_counts(conn, now):
    """Recompute repeat counts, sessions, first and last seen, and recurrences."""
    for rule in conn.execute("SELECT id, status, active_since FROM rules WHERE merged_into IS NULL").fetchall():
        agg = conn.execute(
            "SELECT COUNT(*) AS n, COUNT(DISTINCT session_id) AS s, MIN(ts) AS first, MAX(ts) AS last "
            "FROM corrections WHERE rule_id = ?",
            (rule["id"],),
        ).fetchone()
        recurrences = 0
        if rule["active_since"] and rule["status"] in IN_EFFECT:
            recurrences = conn.execute(
                "SELECT COUNT(*) FROM corrections WHERE rule_id = ? AND ts > ? "
                "AND COALESCE(session_started, ts) > ?",
                (rule["id"], rule["active_since"], rule["active_since"]),
            ).fetchone()[0]
        conn.execute(
            "UPDATE rules SET repeat_count = ?, session_count = ?, first_seen = ?, last_seen = ?, "
            "recurrences = ?, updated_at = ? WHERE id = ?",
            (agg["n"], agg["s"], agg["first"], agg["last"], recurrences, now, rule["id"]),
        )


def do_score(ledger, now, ready_repeats, ready_sessions, heal_days, actor="nightly"):
    """Move rules through the status flow. Only real changes write events."""
    changes = []
    with transaction(ledger):
        refresh_counts(ledger, now)
        scanned_through = get_meta(ledger, "scanned_through")
        for rule in ledger.execute(
            "SELECT * FROM rules WHERE merged_into IS NULL AND status IN (%s)"
            % ",".join("?" * len(LIVE)),
            LIVE,
        ).fetchall():
            new_status, why = next_status(rule, now, scanned_through, ready_repeats, ready_sessions, heal_days)
            if new_status == rule["status"]:
                continue
            fields = {"status": new_status}
            if new_status == "weak":
                fields.update(weak_count=rule["weak_count"] + 1, weak_at=now)
            if new_status == "healed":
                fields.update(healed_at=now)
            assignments = ", ".join("%s = ?" % name for name in fields)
            ledger.execute(
                "UPDATE rules SET %s, updated_at = ? WHERE id = ?" % assignments,
                (*fields.values(), now, rule["id"]),
            )
            log_event(ledger, now, rule["id"], new_status, why, actor)
            changes.append({"rule_id": rule["id"], "title": rule["title"], "from": rule["status"], "to": new_status, "why": why})
    return {"changes": changes}


def next_status(rule, now, scanned_through, ready_repeats, ready_sessions, heal_days):
    status = rule["status"]
    if status == "candidate":
        if rule["repeat_count"] >= ready_repeats and rule["session_count"] >= ready_sessions:
            return "ready", "%d corrections in %d sessions" % (rule["repeat_count"], rule["session_count"])
    elif status in ("active", "healed") and rule["recurrences"] > 0:
        return "weak", "%d recurrence(s) since %s" % (rule["recurrences"], rule["active_since"])
    elif status == "active" and rule["active_since"]:
        window_end = parse_ts(rule["active_since"]) + dt.timedelta(days=heal_days)
        covered = parse_ts(scanned_through)
        if parse_ts(now) >= window_end and covered is not None and covered >= window_end:
            return "healed", "no recurrence in %d days" % heal_days
    return status, ""


def target_status(rule, via):
    """Map a promotion channel to a status. Only manual and activate start the clock."""
    if via == "instructions":
        if rule["scope"] != "user":
            raise DreamError("Only user scope rules go to the instructions file. Use --via proposal for %s." % rule["scope"])
        return "queued"
    return "proposed" if via == "proposal" else "active"


@contextlib.contextmanager
def rule_change(ledger, rule_id, expected):
    """A review may be open while another panel or the nightly job changes a rule."""
    with transaction(ledger):
        rule = resolve_rule(ledger, rule_id)
        if expected is not None and (
            rule["id"] != rule_id or expected != "%s:%d" % (rule["status"], rule["revision"])
        ):
            raise DreamError("This rule changed. Refresh the dashboard and review it again.")
        yield rule


def do_promote(ledger, now, rule_id, via, ref, force, expected=None, actor="nightly"):
    with rule_change(ledger, rule_id, expected) as rule:
        if rule["status"] not in ("candidate", "ready", "proposed"):
            raise DreamError("Rule %d is %s. Use strengthen for a weak rule." % (rule["id"], rule["status"]))
        if rule["status"] == "candidate" and not force:
            raise DreamError("Rule %d is still a candidate. Use --force to promote it early." % rule["id"])
        if via == "proposal" and rule["status"] == "proposed":
            raise DreamError("Rule %d is already proposed." % rule["id"])
        status = target_status(rule, via)
        since = now if status == "active" else None
        ledger.execute(
            "UPDATE rules SET status = ?, active_since = ?, promoted_via = ?, promoted_ref = ?, "
            "promoted_at = ?, recurrences = 0, updated_at = ? WHERE id = ?",
            (status, since, via, ref, now, now, rule["id"]),
        )
        log_event(ledger, now, rule["id"], {"active": "promoted"}.get(status, status), "%s %s" % (via, ref or ""), actor)
    return {"rule_id": rule["id"], "status": status, "active_since": since}


def do_strengthen(ledger, now, rule_id, rule_text, via, ref, expected=None, actor="nightly"):
    rule_text = " ".join(rule_text.split())
    if not rule_text or len(rule_text) > MAX_RULE_TEXT:
        raise DreamError("rule_text must have 1 to %d characters." % MAX_RULE_TEXT)
    if "dream:start" in rule_text or "dream:end" in rule_text:
        raise DreamError("rule_text must not contain a dream marker.")
    with rule_change(ledger, rule_id, expected) as rule:
        if rule["status"] not in LIVE:
            raise DreamError("Rule %d is %s and cannot be strengthened." % (rule["id"], rule["status"]))
        if rule_text == rule["rule_text"]:
            raise DreamError("The rule text did not change. Edit the text or cancel.")
        if rule["status"] in ("candidate", "ready"):
            ledger.execute(
                "UPDATE rules SET rule_text = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                (rule_text, now, rule["id"]),
            )
            log_event(
                ledger, now, rule["id"], "edited",
                json.dumps({"revision": rule["revision"] + 1, "before": rule["rule_text"], "after": rule_text}),
                actor,
            )
            return {"rule_id": rule["id"], "status": rule["status"], "revision": rule["revision"] + 1, "active_since": None}
        status = target_status(rule, via)
        since = now if status == "active" else None
        ledger.execute(
            "UPDATE rules SET rule_text = ?, revision = revision + 1, status = ?, active_since = ?, "
            "promoted_via = ?, promoted_ref = ?, promoted_at = ?, recurrences = 0, updated_at = ? WHERE id = ?",
            (rule_text, status, since, via, ref, now, now, rule["id"]),
        )
        log_event(
            ledger, now, rule["id"], "strengthened",
            json.dumps({
                "revision": rule["revision"] + 1, "via": via,
                "before": rule["rule_text"], "after": rule_text,
            }),
            actor,
        )
    return {"rule_id": rule["id"], "status": status, "revision": rule["revision"] + 1, "active_since": since}


def do_merge(ledger, now, from_id, into_id, actor="nightly"):
    source = resolve_rule(ledger, from_id)
    target = resolve_rule(ledger, into_id)
    if source["id"] == target["id"]:
        raise DreamError("Both ids point to the same rule.")
    with transaction(ledger):
        source_before = dict(source)
        target_before = dict(target)
        correction_ids = [
            row["id"] for row in ledger.execute(
                "SELECT id FROM corrections WHERE rule_id = ? ORDER BY id", (source["id"],)
            )
        ]
        redirected_ids = [
            row["id"] for row in ledger.execute(
                "SELECT id FROM rules WHERE merged_into = ? ORDER BY id", (source["id"],)
            )
        ]
        ledger.execute("UPDATE corrections SET rule_id = ? WHERE rule_id = ?", (target["id"], source["id"]))
        ledger.execute("UPDATE rules SET merged_into = ?, status = 'merged', updated_at = ? WHERE id = ?", (target["id"], now, source["id"]))
        ledger.execute("UPDATE rules SET merged_into = ? WHERE merged_into = ?", (target["id"], source["id"]))
        detail = json.dumps({
            "source": source["id"], "target": target["id"],
            "source_title": source["title"], "target_title": target["title"],
            "source_text": source["rule_text"], "target_text": target["rule_text"],
            "corrections": len(correction_ids),
        })
        log_event(ledger, now, target["id"], "merged", detail, actor)
        event_id = ledger.execute("SELECT last_insert_rowid()").fetchone()[0]
        ledger.execute(
            "INSERT INTO merge_snapshots "
            "(source_rule_id, target_rule_id, source_before, target_before, correction_ids, redirected_ids, merged_event_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source["id"], target["id"], json.dumps(source_before), json.dumps(target_before),
             json.dumps(correction_ids), json.dumps(redirected_ids), event_id, now),
        )
        refresh_counts(ledger, now)
    return {"merged": source["id"], "into": target["id"]}


def do_unmerge(ledger, now, merge_id, expected=None, actor="dashboard"):
    with transaction(ledger):
        merge = ledger.execute("SELECT * FROM merge_snapshots WHERE id = ?", (merge_id,)).fetchone()
        if merge is None:
            raise DreamError("Merge %d was not found." % merge_id)
        if merge["undone_at"]:
            raise DreamError("Merge %d was already undone." % merge_id)
        source = ledger.execute("SELECT * FROM rules WHERE id = ?", (merge["source_rule_id"],)).fetchone()
        target = ledger.execute("SELECT * FROM rules WHERE id = ?", (merge["target_rule_id"],)).fetchone()
        if source is None or target is None:
            raise DreamError("The rules for merge %d are no longer available." % merge_id)
        current = "%s:%d,%s:%d" % (
            source["status"], source["revision"], target["status"], target["revision"],
        )
        if expected is not None and current != expected:
            raise DreamError("This merge changed. Refresh the dashboard and review it again.")
        if source["status"] != "merged" or source["merged_into"] != target["id"]:
            raise DreamError("This merge changed. Undo later merges first.")
        if target["merged_into"] is not None:
            raise DreamError("Undo later merges first.")
        source_before = json.loads(merge["source_before"])
        fields = [key for key in source_before if key != "id"]
        ledger.execute(
            "UPDATE rules SET %s WHERE id = ?" % ", ".join("%s = ?" % key for key in fields),
            (*(source_before[key] for key in fields), source["id"]),
        )
        correction_ids = json.loads(merge["correction_ids"])
        if correction_ids:
            ledger.execute(
                "UPDATE corrections SET rule_id = ? WHERE rule_id = ? AND id IN (%s)"
                % ",".join("?" * len(correction_ids)),
                (source["id"], target["id"], *correction_ids),
            )
        redirected_ids = json.loads(merge["redirected_ids"])
        if redirected_ids:
            ledger.execute(
                "UPDATE rules SET merged_into = ? WHERE merged_into = ? AND id IN (%s)"
                % ",".join("?" * len(redirected_ids)),
                (source["id"], target["id"], *redirected_ids),
            )
        ledger.execute("UPDATE merge_snapshots SET undone_at = ? WHERE id = ?", (now, merge_id))
        detail = json.dumps({"merge_id": merge_id, "source": source["id"], "target": target["id"]})
        log_event(ledger, now, source["id"], "unmerged", detail, actor)
        refresh_counts(ledger, now)
    return {"merge_id": merge_id, "unmerged": source["id"], "from": target["id"], "status": source_before["status"]}


def do_retire(ledger, now, rule_id, reason, expected=None, actor="nightly"):
    with rule_change(ledger, rule_id, expected) as rule:
        ledger.execute("UPDATE rules SET status = 'retired', updated_at = ? WHERE id = ?", (now, rule["id"]))
        log_event(ledger, now, rule["id"], "retired", reason or "", actor)
    return {"rule_id": rule["id"], "status": "retired"}


def rule_dict(rule, compact=False):
    keys = ["id", "title", "scope", "status", "repeat_count", "session_count", "last_seen",
            "wrong_behavior", "right_behavior", "rule_text"]
    if not compact:
        keys += ["first_seen", "revision", "active_since", "recurrences", "weak_count", "weak_at",
                 "healed_at", "promoted_via", "promoted_ref", "promoted_at"]
    return {key: rule[key] for key in keys}


def list_rules(ledger, statuses=None, rule_id=None):
    if rule_id is not None:
        return [resolve_rule(ledger, rule_id)]
    wanted = statuses or LIVE
    return ledger.execute(
        "SELECT * FROM rules WHERE merged_into IS NULL AND status IN (%s) ORDER BY id" % ",".join("?" * len(wanted)),
        tuple(wanted),
    ).fetchall()


def show_rule(ledger, rule_id):
    rule = resolve_rule(ledger, rule_id)
    corrections = ledger.execute(
        "SELECT turn_id, session_id, ts, session_started, repository, wrong_behavior, right_behavior, user_text "
        "FROM corrections WHERE rule_id = ? ORDER BY ts",
        (rule["id"],),
    ).fetchall()
    events = ledger.execute(
        "SELECT ts, kind, detail FROM events WHERE rule_id = ? ORDER BY id", (rule["id"],)
    ).fetchall()
    return {
        "rule": rule_dict(rule),
        "corrections": [dict(row) for row in corrections],
        "events": [dict(row) for row in events],
    }


def do_status(ledger):
    counts = {
        row["status"]: row["n"]
        for row in ledger.execute("SELECT status, COUNT(*) AS n FROM rules GROUP BY status")
    }
    return {
        "ledger": str(home_dir() / "ledger.db"),
        "watermark": get_meta(ledger, "watermark"),
        "scanned_through": get_meta(ledger, "scanned_through"),
        "last_scan_at": get_meta(ledger, "last_scan_at"),
        "rules": counts,
        "corrections": ledger.execute("SELECT COUNT(*) FROM corrections").fetchone()[0],
        "judged_turns": ledger.execute("SELECT COUNT(*) FROM judgments").fetchone()[0],
    }


# ---------------------------------------------------------------- instructions file


def read_text_exact(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def find_block(text: str, path: Path):
    """Return (inner_start, inner_end). Fail unless the file has one clean marker pair."""
    if text.count(BLOCK_START) != 1 or text.count(BLOCK_END) != 1:
        raise DreamError(
            "%s must hold exactly one start marker (%s) and one end marker (%s)." % (path, BLOCK_START, BLOCK_END)
        )
    start = text.index(BLOCK_START) + len(BLOCK_START)
    end = text.index(BLOCK_END)
    if end < start:
        raise DreamError("%s has the dream end marker before the start marker." % path)
    return start, end


def block_bullets(inner: str):
    return [line[2:].strip() for line in inner.splitlines() if line.startswith("- ")]


def do_render_instructions(ledger, now, target, cap, dry_run):
    """Rewrite only the text between the dream markers. Never touch anything else."""
    path = Path(target).expanduser().resolve()
    if not path.is_file():
        raise DreamError("Instructions file not found: %s" % path)
    text = read_text_exact(path)
    start, end = find_block(text, path)
    in_effect = ledger.execute(
        "SELECT * FROM rules WHERE merged_into IS NULL AND scope = 'user' "
        "AND status IN ('active', 'weak', 'healed') ORDER BY id"
    ).fetchall()
    queued = ledger.execute(
        "SELECT * FROM rules WHERE merged_into IS NULL AND scope = 'user' AND status = 'queued' ORDER BY id"
    ).fetchall()
    ordered = in_effect + queued
    chosen, overflow = ordered[:cap], ordered[cap:]
    newline = "\r\n" if "\r\n" in text else "\n"
    body = [BLOCK_INTRO, ""]
    body += ["- %s" % rule["rule_text"] for rule in chosen] or ["No learned rules yet."]
    updated = text[:start] + newline + newline.join(body) + newline + text[end:]

    old_bullets = block_bullets(text[start:end])
    new_bullets = [rule["rule_text"] for rule in chosen]
    known = {row["rule_text"]: row for row in ledger.execute("SELECT id, title, rule_text FROM rules")}

    def describe(bullet):
        row = known.get(bullet)
        return {"rule_id": row["id"] if row else None, "title": row["title"] if row else None, "text": bullet}

    added = [describe(b) for b in new_bullets if b not in old_bullets]
    removed = [describe(b) for b in old_bullets if b not in new_bullets]
    changed = updated != text
    message = commit_message(now, added, removed)
    queued_ids = {str(rule["id"]): rule["revision"] for rule in chosen if rule["status"] == "queued"}
    if not dry_run:
        if changed:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(updated)
        with transaction(ledger):
            set_meta(
                ledger, "pending_render",
                json.dumps({"rules": queued_ids, "target": str(path), "changed": changed}),
            )
            set_meta(ledger, "render_overflow", json.dumps([
                {"id": r["id"], "title": r["title"], "status": r["status"], "rule_text": r["rule_text"]}
                for r in overflow
            ]))
    return {
        "target": str(path),
        "changed": changed,
        "dry_run": dry_run,
        "rendered": [rule["id"] for rule in chosen],
        "queued": [int(rule_id) for rule_id in queued_ids],
        "overflow": [{"id": r["id"], "title": r["title"], "rule_text": r["rule_text"]} for r in overflow],
        "added": added,
        "removed": removed,
        "commit_message": message,
    }


def commit_message(now, added, removed):
    lines = ["dream: update learned corrections (%s)" % now[:10], ""]
    for kind, items in (("add", added), ("remove", removed)):
        for item in items:
            label = "#%d %s" % (item["rule_id"], item["title"]) if item["rule_id"] else "unknown rule"
            lines.append("- %s %s: %s" % (kind, label, item["text"]))
    return "\n".join(lines).rstrip()


def do_activate(ledger, now, ref):
    """Start the self-healing clock for queued rules, once their commit is pushed."""
    raw = get_meta(ledger, "pending_render")
    if raw is None:
        raise DreamError("Nothing is pending. Run render-instructions first.")
    pending = json.loads(raw)["rules"]
    activated = []
    with transaction(ledger):
        for rule_id, revision in pending.items():
            rule = ledger.execute(
                "SELECT * FROM rules WHERE id = ? AND status = 'queued' AND revision = ?", (int(rule_id), revision)
            ).fetchone()
            if rule is None:
                continue
            ledger.execute(
                "UPDATE rules SET status = 'active', active_since = ?, promoted_ref = ?, promoted_at = ?, "
                "recurrences = 0, updated_at = ? WHERE id = ?",
                (now, ref, now, now, rule["id"]),
            )
            log_event(ledger, now, rule["id"], "promoted", "instructions %s" % ref)
            activated.append(rule["id"])
        if pending.get("changed") or activated:
            log_event(
                ledger, now, None, "pushed",
                json.dumps({"ref": ref, "activated": activated}),
            )
        delete_meta(ledger, "pending_render")
    return {"activated": activated, "active_since": now}


# ---------------------------------------------------------------- report


def healing_stats(ledger):
    healed = ledger.execute("SELECT COUNT(*) FROM events WHERE kind = 'healed'").fetchone()[0]
    weak = ledger.execute("SELECT COUNT(*) FROM events WHERE kind = 'weak'").fetchone()[0]
    active = ledger.execute("SELECT COUNT(*) FROM rules WHERE status = 'active' AND merged_into IS NULL").fetchone()[0]
    ended = healed + weak
    return {
        "healed": healed, "weak": weak, "active": active, "days": HEAL_DAYS,
        "rate": round(100.0 * healed / ended) if ended else None,
    }


def decision_items(ledger):
    ready = ledger.execute(
        "SELECT id, title, scope, status, weak_count FROM rules "
        "WHERE merged_into IS NULL AND status = 'ready' AND scope = 'user' ORDER BY id"
    ).fetchall()
    proposed = ledger.execute(
        "SELECT id, title, scope, status, weak_count FROM rules "
        "WHERE merged_into IS NULL AND status = 'proposed' ORDER BY id"
    ).fetchall()
    repeated_weak = ledger.execute(
        "SELECT id, title, scope, status, weak_count FROM rules "
        "WHERE merged_into IS NULL AND status = 'weak' AND weak_count >= 2 ORDER BY id"
    ).fetchall()
    overflow = json.loads(get_meta(ledger, "render_overflow") or "[]")
    items = [
        dict(row, reason="ready") for row in ready
    ] + [
        dict(row, reason="proposal") for row in proposed
    ] + [
        dict(row, reason="repeated_weak") for row in repeated_weak
    ]
    seen = {item["id"] for item in items}
    for item in overflow:
        if item.get("id") not in seen:
            items.append(dict(item, reason="overflow"))
            seen.add(item.get("id"))
    return items


def dashboard_events(ledger, where="1", params=(), limit=""):
    columns = {row["name"] for row in ledger.execute("PRAGMA table_info(events)")}
    actor = "actor" if "actor" in columns else "'nightly' AS actor"
    rows = ledger.execute(
        f"SELECT id, ts, rule_id, kind, detail, {actor} FROM events WHERE {where} ORDER BY id DESC {limit}",
        params,
    )
    for row in rows:
        event = dict(row)
        if event["kind"] in ("edited", "strengthened", "merged", "unmerged", "run_summary", "pushed"):
            try:
                event["data"] = json.loads(event["detail"] or "{}")
            except json.JSONDecodeError:
                event["data"] = {}
        elif event["kind"] == "correction":
            match = re.fullmatch(r"turn (\d+)", event["detail"] or "")
            if match:
                event["turn_id"] = int(match[1])
        yield event


def dashboard_run(ledger, run_id):
    run = ledger.execute(
        "SELECT ts, detail FROM events WHERE kind = 'run_summary' AND id = ?", (run_id,)
    ).fetchone()
    if not run:
        raise DreamError("Nightly report not found. Refresh the dashboard.")
    previous = ledger.execute(
        "SELECT id, ts FROM events WHERE kind = 'run_summary' AND id < ? ORDER BY id DESC LIMIT 1", (run_id,)
    ).fetchone()
    events = [
        event for event in dashboard_events(ledger, "id > ? AND id < ?", (previous["id"] if previous else 0, run_id))
        if event["actor"] == "nightly"
    ]
    pairs = [dict(row) for row in ledger.execute(
        "SELECT turn_id, is_correction, reason FROM judgments WHERE judged_at > ? AND judged_at <= ? "
        "ORDER BY is_correction DESC, turn_id DESC", (previous["ts"] if previous else "", run["ts"])
    )]
    # Older reports have only second-resolution timestamps, not individual judgment IDs.
    if (len(pairs) != json.loads(run["detail"])["pairs_judged"]
            or {p["turn_id"] for p in pairs if p["is_correction"]}
            != {e.get("turn_id") for e in events if e["kind"] == "correction"}):
        pairs = None
    return {"events": events, "pairs": pairs}


def dashboard_turn(ledger, turn_id, session_store):
    judgment = ledger.execute("SELECT * FROM judgments WHERE turn_id = ?", (turn_id,)).fetchone()
    if not judgment:
        raise DreamError("Dream did not judge this turn.")
    with open_store(store_path(session_store)) as store:
        row, _ = fetch_turn(store, turn_id)
        if row["session_id"] != judgment["session_id"] or row["turn_index"] != judgment["turn_index"]:
            raise DreamError("This turn no longer matches the local session.")
        previous = previous_turn(store, row["session_id"], row["turn_index"])
        return {
            "session_id": row["session_id"], "repository": row["repository"], "ts": norm_ts(row["timestamp"]),
            "user_text": clean_message(row["user_message"]),
            "assistant": previous["assistant_response"] if previous else None,
        }


def do_dashboard(now, run_id=None, turn_id=None, session_store=None):
    path = home_dir() / "ledger.db"
    if not path.is_file():
        raise DreamError("Dream ledger not found: %s. Run dream init first." % path)
    # SQLite may need to create WAL sidecars. Do not create a database or allow SQL writes.
    with contextlib.closing(sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True)) as ledger:
        ledger.row_factory = sqlite3.Row
        ledger.execute("PRAGMA query_only = ON")
        ledger.execute("BEGIN")
        if run_id is not None:
            return dashboard_run(ledger, run_id)
        if turn_id is not None:
            return dashboard_turn(ledger, turn_id, session_store)
        rules = {r["id"]: dict(rule_dict(r), corrections=[]) for r in list_rules(ledger, LIVE + ("retired",))}
        for row in ledger.execute(
            "SELECT rule_id, turn_id, ts, session_id, repository, wrong_behavior, right_behavior, user_text "
            "FROM corrections ORDER BY ts DESC, id DESC"
        ):
            rules[row["rule_id"]]["corrections"].append(dict(row))
        events = list(dashboard_events(ledger, limit="LIMIT 500"))
        merged_rules = [dict(row) for row in ledger.execute(
            "SELECT id, title, rule_text, merged_into FROM rules WHERE merged_into IS NOT NULL"
        )]
        table_exists = ledger.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'merge_snapshots'"
        ).fetchone()
        merges = []
        if table_exists:
            for merge in ledger.execute(
                "SELECT * FROM merge_snapshots ORDER BY id DESC LIMIT 200"
            ):
                source_before = json.loads(merge["source_before"])
                target_before = json.loads(merge["target_before"])
                merges.append({
                    "id": merge["id"],
                    "event_id": merge["merged_event_id"],
                    "source_id": merge["source_rule_id"],
                    "target_id": merge["target_rule_id"],
                    "source_title": source_before["title"],
                    "target_title": target_before["title"],
                    "source_text": source_before["rule_text"],
                    "target_text": target_before["rule_text"],
                    "source_revision": source_before["revision"],
                    "target_revision": target_before["revision"],
                    "correction_count": len(json.loads(merge["correction_ids"])),
                    "created_at": merge["created_at"],
                    "undone_at": merge["undone_at"],
                    "source_status": ledger.execute(
                        "SELECT status FROM rules WHERE id = ?", (merge["source_rule_id"],)
                    ).fetchone()["status"],
                    "source_current_revision": ledger.execute(
                        "SELECT revision FROM rules WHERE id = ?", (merge["source_rule_id"],)
                    ).fetchone()["revision"],
                    "target_status": ledger.execute(
                        "SELECT status FROM rules WHERE id = ?", (merge["target_rule_id"],)
                    ).fetchone()["status"],
                    "target_current_revision": ledger.execute(
                        "SELECT revision FROM rules WHERE id = ?", (merge["target_rule_id"],)
                    ).fetchone()["revision"],
                    "undoable": (
                        not merge["undone_at"]
                        and ledger.execute(
                            "SELECT merged_into FROM rules WHERE id = ?", (merge["source_rule_id"],)
                        ).fetchone()["merged_into"] == merge["target_rule_id"]
                        and ledger.execute(
                            "SELECT merged_into FROM rules WHERE id = ?", (merge["target_rule_id"],)
                        ).fetchone()["merged_into"] is None
                    ),
                })
        pending_render = json.loads(get_meta(ledger, "pending_render") or "null")
        overflow = json.loads(get_meta(ledger, "render_overflow") or "[]")
        last_run_row = ledger.execute(
            "SELECT id, detail FROM events WHERE kind = 'run_summary' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        last_run = None
        if last_run_row:
            try:
                last_run = json.loads(last_run_row["detail"])
                last_run["id"] = last_run_row["id"]
            except json.JSONDecodeError:
                last_run = None
        cutoff = fmt_ts(parse_ts(now) - dt.timedelta(days=14))
        correction_count = ledger.execute(
            "SELECT COUNT(*) FROM corrections WHERE ts >= ?", (cutoff,)
        ).fetchone()[0]
        status_counts = {
            row["status"]: row["n"]
            for row in ledger.execute(
                "SELECT status, COUNT(*) AS n FROM rules WHERE merged_into IS NULL GROUP BY status"
            )
        }
        queued_rules = [
            dict(rule_dict(row), corrections=[]) for row in ledger.execute(
                "SELECT * FROM rules WHERE merged_into IS NULL AND scope = 'user' AND status = 'queued' ORDER BY id"
            )
        ]
        attention = decision_items(ledger)
        return {
            "rules": list(rules.values()), "healing": healing_stats(ledger),
            "scanned_through": get_meta(ledger, "scanned_through"),
            "counts": status_counts,
            "corrections_per_day": {
                "count": correction_count, "days": 14, "rate": round(correction_count / 14, 1),
            },
            "attention": attention,
            "queued_rules": queued_rules,
            "events": events,
            "checks": list(dashboard_events(ledger, "kind IN ('healed', 'weak')")),
            "correction_cutoff": cutoff,
            "merged_rules": merged_rules,
            "merges": merges,
            "render_overflow": overflow,
            "pending_render": pending_render,
            "pending_push": bool(
                queued_rules or (
                    pending_render
                    and (pending_render.get("changed") or (pending_render.get("rules") or {}).keys())
                )
            ),
            "last_run": last_run,
        }


def rule_line(rule):
    return "- **#%d %s** (%s, %d %s in %d %s, last %s)" % (
        rule["id"], rule["title"], rule["scope"],
        rule["repeat_count"], "correction" if rule["repeat_count"] == 1 else "corrections",
        rule["session_count"], "session" if rule["session_count"] == 1 else "sessions",
        rule["last_seen"] or "never",
    )


def rule_block(rule):
    lines = [rule_line(rule)]
    lines.append("  - Wrong: %s" % rule["wrong_behavior"])
    lines.append("  - Right: %s" % rule["right_behavior"])
    lines.append("  - Rule: %s" % rule["rule_text"])
    return lines


def summarize_run(ledger, now, notes):
    cursor = int(get_meta(ledger, "run_event_cursor", "0"))
    recent = ledger.execute(
        "SELECT kind, detail FROM events WHERE id > ? AND actor = 'nightly' ORDER BY id", (cursor,)
    ).fetchall()
    judged = ledger.execute("SELECT COUNT(*) FROM judgments").fetchone()[0]
    previous_judged = int(get_meta(ledger, "run_judged_count", "0"))
    summary = {
        "at": now,
        "pairs_judged": max(0, judged - previous_judged),
        "corrections": sum(row["kind"] == "correction" for row in recent),
        "new_rules": sum(row["kind"] == "created" for row in recent),
        "merges": sum(row["kind"] == "merged" for row in recent),
        "rewrites": sum(row["kind"] == "strengthened" for row in recent),
        "pushes": sum(row["kind"] == "pushed" for row in recent),
        "healed": sum(row["kind"] == "healed" for row in recent),
        "weak": sum(row["kind"] == "weak" for row in recent),
        "notes": notes,
    }
    with transaction(ledger):
        log_event(ledger, now, None, "run_summary", json.dumps(summary))
        event_id = ledger.execute("SELECT last_insert_rowid()").fetchone()[0]
        set_meta(ledger, "run_event_cursor", event_id)
        set_meta(ledger, "run_judged_count", judged)
    return summary


def build_report(ledger, now, notes, summary=None):
    rules = list_rules(ledger)
    by_status = {}
    for rule in rules:
        by_status.setdefault(rule["status"], []).append(rule)
    stats = healing_stats(ledger)
    decisions = decision_items(ledger)
    title = (
        "%d decision%s %s" % (
            len(decisions), "" if len(decisions) == 1 else "s",
            "waits" if len(decisions) == 1 else "wait",
        )
        if decisions else "Nothing needs you"
    )
    lines = ["# %s" % title, "", "Generated: %s" % now, ""]
    lines += ["## Run", "",
              "- Pairs judged: %d" % (summary or {}).get("pairs_judged", 0),
              "- Corrections: %d" % (summary or {}).get("corrections", 0),
              "- New rules: %d" % (summary or {}).get("new_rules", 0),
              "- Merges: %d" % (summary or {}).get("merges", 0),
              "- Rewrites: %d" % (summary or {}).get("rewrites", 0),
              "- Pushes: %d" % (summary or {}).get("pushes", 0),
              "- Healed: %d" % (summary or {}).get("healed", 0),
              "- Weak: %d" % (summary or {}).get("weak", 0),
              "- Decisions waiting: %d" % len(decisions),
              "- Watermark: turn id %s" % get_meta(ledger, "watermark", "none"),
              "- Scanned through: %s" % get_meta(ledger, "scanned_through", "never"),
              "- Corrections in ledger: %d" % ledger.execute("SELECT COUNT(*) FROM corrections").fetchone()[0],
              "- Turns judged: %d" % ledger.execute("SELECT COUNT(*) FROM judgments").fetchone()[0]]
    lines += ["- Note: %s" % note for note in notes]
    lines += ["", "## Rules by status", "", "| Status | Count |", "|---|---|"]
    for status in LIVE:
        lines.append("| %s | %d |" % (status, len(by_status.get(status, []))))
    lines += ["", "## Needs action", ""]
    sections = [
        ("ready", "Ready. User rules wait for your Promote action."),
        ("queued", "Queued. These rules wait for a pushed instructions commit."),
        ("weak", "Weak. The correction came back after the rule went active."),
        ("proposed", "Proposed for a repository. Apply each proposal, then run promote with --via manual."),
    ]
    any_action = False
    for status, heading in sections:
        if by_status.get(status):
            any_action = True
            lines += ["### %s" % heading, ""]
            for rule in by_status[status]:
                lines += rule_block(rule)
                if status == "weak" and rule["weak_count"] >= 2:
                    lines.append("  - Needs your review after %d weak results." % rule["weak_count"])
                elif status == "weak":
                    lines.append("  - Recurrences since %s: %d" % (rule["active_since"], rule["recurrences"]))
            lines.append("")
    overflow = json.loads(get_meta(ledger, "render_overflow") or "[]")
    if overflow:
        any_action = True
        lines += ["### Over the instructions cap. Consolidate these rules by hand.", ""]
        lines += ["- **#%d %s** (%s): %s" % (r["id"], r["title"], r["status"], r["rule_text"]) for r in overflow]
        lines.append("")
    if not any_action:
        lines += ["Nothing needs action.", ""]
    lines += ["## Self-healing", ""]
    rate = "%d%%" % stats["rate"] if stats["rate"] is not None else "not known yet"
    lines += [
        "- Measurement windows that ended healed: %d" % stats["healed"],
        "- Measurement windows that ended weak: %d" % stats["weak"],
        "- Heal rate: %s" % rate,
        "- Active rules still in their %d day window: %d" % (stats["days"], stats["active"]),
        "",
        "## Recent corrections",
        "",
    ]
    recent = ledger.execute(
        "SELECT c.ts, c.rule_id, c.repository, c.user_text FROM corrections c ORDER BY c.ts DESC LIMIT 10"
    ).fetchall()
    if recent:
        lines += ["| When | Rule | Repository | User words |", "|---|---|---|---|"]
        for row in recent:
            text = one_line(row["user_text"], 90).replace("|", "/")
            lines.append("| %s | #%d | %s | %s |" % (row["ts"], row["rule_id"], row["repository"] or "none", text))
    else:
        lines.append("No corrections yet.")
    return "\n".join(lines) + "\n"


def build_rules_file(ledger, now):
    rules = list_rules(ledger)
    by_status = {}
    for rule in rules:
        by_status.setdefault(rule["status"], []).append(rule)
    lines = ["# Dream rules", "", "Generated: %s" % now, ""]
    groups = [
        ("In effect", ("active", "weak", "healed")),
        ("Pending promotion", ("ready", "queued")),
        ("Proposed", ("proposed",)),
        ("Candidates", ("candidate",)),
    ]
    for heading, statuses in groups:
        members = [r for status in statuses for r in by_status.get(status, [])]
        lines += ["## %s" % heading, ""]
        if not members:
            lines += ["None.", ""]
            continue
        for rule in members:
            lines += rule_block(rule)
            lines.append("  - Status: %s, revision %d" % (rule["status"], rule["revision"]))
            lines.append("")
    return "\n".join(lines)


def do_report(ledger, now, notes):
    home = home_dir()
    home.mkdir(parents=True, exist_ok=True)
    report = home / "report.md"
    rules = home / "rules.md"
    summary = summarize_run(ledger, now, notes)
    report.write_text(build_report(ledger, now, notes, summary), encoding="utf-8")
    rules.write_text(build_rules_file(ledger, now), encoding="utf-8")
    return {"report": str(report), "rules": str(rules)}


# ---------------------------------------------------------------- CLI


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))


VIA_CHOICES = ("instructions", "proposal", "manual")


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--now", default=argparse.SUPPRESS, help="Override the clock (ISO timestamp). For tests.")
    common.add_argument("--session-store", default=argparse.SUPPRESS, help="Path to the session store.")
    common.add_argument("--actor", choices=("nightly", "dashboard"), default="nightly")
    parser = argparse.ArgumentParser(description=__doc__, parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", parents=[common], help="Set the first watermark.")
    p.add_argument("--since-days", type=int, default=None)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("scan", parents=[common], help="Emit JSON lines of new pairs.")
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--min-score", type=int, default=0, help="Hide pairs below this keyword score. The default keeps every pair.")
    p.add_argument("--all", action="store_true", help="Same as --min-score 0. Kept for old prompts.")
    p.add_argument("--first-turns", action="store_true", help="Also emit the first message of each session.")
    p.add_argument("--max-chars", type=int, default=1500)

    p = sub.add_parser("rules", parents=[common], help="List rules as JSON lines.")
    p.add_argument("--status", help="Comma separated statuses.")
    p.add_argument("--id", type=int)
    p.add_argument("--compact", action="store_true")

    p = sub.add_parser("show", parents=[common], help="Show one rule with corrections and events.")
    p.add_argument("--rule-id", type=int, required=True)

    sub.add_parser("record", parents=[common], help="Read judgments as JSON on stdin.")

    p = sub.add_parser("commit-watermark", parents=[common], help="Advance the watermark.")
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--rewind", action="store_true", help="Allow a lower id, to judge old turns again.")

    p = sub.add_parser("score", parents=[common], help="Recompute counts and statuses.")
    p.add_argument("--ready-repeats", type=int, default=READY_MIN_REPEATS)
    p.add_argument("--ready-sessions", type=int, default=READY_MIN_SESSIONS)
    p.add_argument("--heal-days", type=int, default=HEAL_DAYS)

    change = argparse.ArgumentParser(add_help=False, parents=[common])
    change.add_argument("--rule-id", type=int, required=True)
    change.add_argument("--if-current", help="Require the displayed status:revision before applying a change.")

    p = sub.add_parser("promote", parents=[change], help="Record that a rule is now in effect.")
    p.add_argument("--via", choices=VIA_CHOICES, required=True)
    p.add_argument("--ref", default="")
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("strengthen", parents=[change], help="Edit rule text without promoting a candidate.")
    p.add_argument("--rule-text", required=True)
    p.add_argument("--via", choices=VIA_CHOICES, required=True)
    p.add_argument("--ref", default="")

    p = sub.add_parser("render-instructions", parents=[common], help="Rewrite the dream block in the instructions file.")
    p.add_argument("--target", required=True)
    p.add_argument("--cap", type=int, default=DEFAULT_CAP)
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("activate", parents=[common], help="Start the clock for rules rendered and pushed.")
    p.add_argument("--ref", required=True, help="The pushed commit SHA.")

    p = sub.add_parser("merge", parents=[common], help="Merge a duplicate rule into another.")
    p.add_argument("--from-id", type=int, required=True)
    p.add_argument("--into-id", type=int, required=True)

    p = sub.add_parser("unmerge", parents=[common], help="Undo a duplicate-rule merge.")
    p.add_argument("--merge-id", type=int, required=True)
    p.add_argument("--if-current", help="Require source:revision,target:revision before undoing.")

    p = sub.add_parser("retire", parents=[change], help="Stop tracking a rule.")
    p.add_argument("--reason", default="")

    p = sub.add_parser("report", parents=[common], help="Write report.md and rules.md.")
    p.add_argument("--note", action="append", default=[])

    sub.add_parser("status", parents=[common], help="Show ledger counts.")
    p = sub.add_parser("dashboard", parents=[common], help="Read dashboard rules, events, and self-healing results.")
    detail = p.add_mutually_exclusive_group()
    detail.add_argument("--run-id", type=int, help="Show the evidence for one nightly report.")
    detail.add_argument("--turn-id", type=int, help="Show a judged message and the preceding reply.")
    return parser


def run(args) -> int:
    now = current_time(getattr(args, "now", None))
    session_store = getattr(args, "session_store", None)
    command = args.command
    if command == "dashboard":
        emit(do_dashboard(now, args.run_id, args.turn_id, session_store))
        return 0
    ledger = open_ledger()
    try:
        if command in ("init", "scan", "commit-watermark", "record"):
            with open_store(store_path(session_store)) as store:
                if command == "init":
                    emit(do_init(ledger, store, now, args.since_days, args.force))
                elif command == "scan":
                    min_score = 0 if args.all else args.min_score
                    pairs, batch = do_scan(ledger, store, args.limit, min_score, args.max_chars, args.first_turns)
                    for pair in pairs:
                        emit(pair)
                    emit(batch)
                elif command == "commit-watermark":
                    emit(do_commit_watermark(ledger, store, now, args.id, args.rewind))
                else:
                    emit(do_record(ledger, store, now, json.load(sys.stdin)))
        elif command == "rules":
            statuses = tuple(s.strip() for s in args.status.split(",")) if args.status else None
            for rule in list_rules(ledger, statuses, args.id):
                emit(rule_dict(rule, args.compact))
        elif command == "show":
            emit(show_rule(ledger, args.rule_id))
        elif command == "score":
            emit(do_score(ledger, now, args.ready_repeats, args.ready_sessions, args.heal_days, args.actor))
        elif command == "promote":
            emit(do_promote(ledger, now, args.rule_id, args.via, args.ref, args.force, args.if_current, args.actor))
        elif command == "strengthen":
            emit(do_strengthen(
                ledger, now, args.rule_id, args.rule_text, args.via, args.ref, args.if_current, args.actor
            ))
        elif command == "render-instructions":
            emit(do_render_instructions(ledger, now, args.target, args.cap, args.dry_run))
        elif command == "activate":
            emit(do_activate(ledger, now, args.ref))
        elif command == "merge":
            emit(do_merge(ledger, now, args.from_id, args.into_id, args.actor))
        elif command == "unmerge":
            emit(do_unmerge(ledger, now, args.merge_id, args.if_current, args.actor))
        elif command == "retire":
            emit(do_retire(ledger, now, args.rule_id, args.reason, args.if_current, args.actor))
        elif command == "report":
            emit(do_report(ledger, now, args.note))
        elif command == "status":
            emit(do_status(ledger))
    finally:
        ledger.close()
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except DreamError as error:
        print("error: %s" % error, file=sys.stderr)
        return 2
    except json.JSONDecodeError as error:
        print("error: stdin is not valid JSON: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
