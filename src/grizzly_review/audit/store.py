"""Append-only audit log: evidence of every decision the reviewer makes.

For any PR, this answers: did the webhook pass verification, which model saw
which (redacted) code with which prompt version, what was redacted, what was
found, what was posted, and what it cost (README §6.9).

Append-only is enforced by the database itself: triggers reject every UPDATE
and DELETE on audit tables, so even a bug in this code can't rewrite history.
Status changes are new rows in ``job_events``, never edits.

Never stored: code, diffs, model replies or secret values. Only identifiers,
types, counts, locations and outcomes.

Locally this is a SQLite file. On Azure the same tables move to PostgreSQL,
where the app's database role gets INSERT and SELECT only.
"""

import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from grizzly_review.settings import settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intake_events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    delivery_id TEXT,
    event TEXT,
    decision TEXT NOT NULL,          -- rejected | duplicate | skipped | queued
    reason TEXT,
    repo TEXT,
    pr_number INTEGER,
    head_sha TEXT
);
CREATE TABLE IF NOT EXISTS review_jobs (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    delivery_id TEXT NOT NULL,
    repo TEXT NOT NULL,
    pr_number INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    author TEXT
);
CREATE TABLE IF NOT EXISTS job_events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES review_jobs(id),
    status TEXT NOT NULL,            -- started | fetched | posted | failed | budget_exceeded | skipped
    detail TEXT
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES review_jobs(id),
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    latency_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS redactions (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES review_jobs(id),
    kind TEXT NOT NULL,              -- e.g. stripe_key, email. Never the value.
    is_secret INTEGER NOT NULL,
    file TEXT,
    line INTEGER
);
CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES review_jobs(id),
    source TEXT NOT NULL,            -- model | guardrails
    file TEXT,
    line INTEGER,
    severity TEXT,
    category TEXT,
    title TEXT,
    confidence REAL,
    posted INTEGER NOT NULL          -- 1 if shown in the PR comment, 0 if filtered out
);
"""

_AUDIT_TABLES = ["intake_events", "review_jobs", "job_events", "llm_calls", "redactions", "findings"]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class AuditLog:
    """Writes audit rows. Opens the database lazily on first use.

    Args:
        path: SQLite file path, or ":memory:" for tests.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            if self._path != ":memory:":
                Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.executescript(_SCHEMA)
            for table in _AUDIT_TABLES:
                conn.executescript(f"""
                    CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table}
                    BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
                    CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table}
                    BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
                """)
            conn.commit()
            self._conn = conn
        return self._conn

    def _insert(self, table: str, **values: Any) -> int:
        values = {"at": _now(), **values}
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._lock:
            db = self._db()
            cur = db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(values.values()))
            db.commit()
            return int(cur.lastrowid or 0)

    # --- intake ---------------------------------------------------------
    def intake(self, decision: str, delivery_id: str = "", event: str = "", reason: str = "",
               repo: str = "", pr_number: int | None = None, head_sha: str = "") -> None:
        """Record what intake decided about one webhook delivery."""
        self._insert("intake_events", delivery_id=delivery_id, event=event, decision=decision,
                     reason=reason, repo=repo, pr_number=pr_number, head_sha=head_sha)

    # --- worker ---------------------------------------------------------
    def start_job(self, delivery_id: str, repo: str, pr_number: int, head_sha: str,
                  author: str) -> int:
        """Record a review job and return its ID."""
        job_id = self._insert("review_jobs", delivery_id=delivery_id, repo=repo,
                              pr_number=pr_number, head_sha=head_sha, author=author)
        self.job_event(job_id, "started")
        return job_id

    def job_event(self, job_id: int, status: str, detail: str = "") -> None:
        self._insert("job_events", job_id=job_id, status=status, detail=detail)

    def llm_call(self, job_id: int, provider: str, model: str, prompt_version: str,
                 input_tokens: int, output_tokens: int, cost_usd: float, latency_ms: int) -> None:
        self._insert("llm_calls", job_id=job_id, provider=provider, model=model,
                     prompt_version=prompt_version, input_tokens=input_tokens,
                     output_tokens=output_tokens, cost_usd=cost_usd, latency_ms=latency_ms)

    def redaction(self, job_id: int, kind: str, is_secret: bool, file: str,
                  line: int | None) -> None:
        self._insert("redactions", job_id=job_id, kind=kind, is_secret=int(is_secret),
                     file=file, line=line)

    def finding(self, job_id: int, finding: dict[str, Any], posted: bool) -> None:
        self._insert("findings", job_id=job_id, source=finding.get("source", "model"),
                     file=finding.get("file"), line=finding.get("line"),
                     severity=finding.get("severity"), category=finding.get("category"),
                     title=finding.get("title"), confidence=finding.get("confidence"),
                     posted=int(posted))

    # --- reading --------------------------------------------------------
    def already_posted(self, repo: str, pr_number: int, head_sha: str) -> bool:
        """True if a review was already posted for this exact commit.

        Persistent (survives restarts), so a queue redelivery or a worker restart
        never posts a second review for the same code.
        """
        rows = self.query(
            "SELECT 1 FROM review_jobs j JOIN job_events e ON e.job_id = j.id "
            "WHERE j.repo = ? AND j.pr_number = ? AND j.head_sha = ? AND e.status = 'posted' LIMIT 1",
            (repo, pr_number, head_sha),
        )
        return bool(rows)

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._db().execute(sql, params))


audit = AuditLog(settings.audit_db_path)
