"""
feedback.py
===========
Thumbs up or down on an answer (backlog item 24).

One rating per answer, keyed by the answer's trace id: a later rating of the
same answer by the same person replaces the earlier one. Each rating records who
gave it (`rated_by`: a per-user key's user, else "owner"); a different person
cannot overwrite it -- only an admin can (SECURITY_STANDARDS 6.3: user B cannot
change user A's record; review of item 22). Ratings stored before the column
existed have no rater and can be replaced by anyone who may rate. The reason is optional free text, so it is
screened like a question (question_screen, audit item 41) before it is stored,
it never goes into a trace or a log line, and it is kept FEEDBACK_RETENTION_DAYS
(default 90, like the approval queue's free text, item 60; 0 keeps it forever).

Storage is the same as the approval queue's (state_db): Postgres when
STATE_DB_URL is set, else FEEDBACK_DB (default logs/feedback.sqlite). On Render's
free plan without Postgres the file is wiped on a redeploy, like every SQLite
store there.

`scripts/feedback_to_cases.py` turns each thumbs-down into a candidate eval case
for the owner to finish.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import state_db
from settings import Settings

FEEDBACK_DB = Settings.from_env().feedback_db  # backlog item 18 step 1h
RATINGS = ("up", "down")
MAX_REASON_CHARS = 500


def retention_days() -> int:
    return Settings.from_env().feedback_retention_days  # read when a store is made, as before


class FeedbackStore:
    def __init__(self, path: Optional[str] = None):
        self.path = path or FEEDBACK_DB
        with state_db.connect(self.path) as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS answer_feedback (
                    trace_id    TEXT PRIMARY KEY,
                    rating      TEXT NOT NULL,      -- up | down
                    reason      TEXT,
                    rated_at    TEXT NOT NULL,
                    rated_by    TEXT
                )
            """)
        self._add_rated_by()
        self.retention_days = retention_days()
        self._purge_due()

    def _add_rated_by(self) -> None:
        """A table made before `rated_by` existed (the deploy's Neon table) gets
        the column, once. Each step on its own connection: a failed SELECT
        aborts a Postgres transaction."""
        try:
            with state_db.connect(self.path) as con:
                con.execute("SELECT rated_by FROM answer_feedback WHERE 1 = 0")
            return
        except Exception:  # noqa: BLE001 -- the column is missing
            pass
        try:
            with state_db.connect(self.path) as con:
                con.execute("ALTER TABLE answer_feedback ADD COLUMN rated_by TEXT")
        except Exception:  # noqa: BLE001 -- another process added it first
            with state_db.connect(self.path) as con:
                con.execute("SELECT rated_by FROM answer_feedback WHERE 1 = 0")

    def rate(
        self,
        trace_id: str,
        rating: str,
        reason: Optional[str] = None,
        rated_by: str = "owner",
        may_replace_others: bool = False,
    ) -> None:
        """Store a rating. Raises PermissionError when the answer was already
        rated by someone else and the caller may not replace others' ratings."""
        if rating not in RATINGS:
            raise ValueError(f"rating must be one of {RATINGS}")
        reason = (reason or "").strip()[:MAX_REASON_CHARS] or None
        now = datetime.now(timezone.utc).isoformat()
        self._purge_due()  # on every write: a process that never restarts still forgets
        with state_db.connect(self.path) as con:
            # the same upsert in SQLite (3.24+) and Postgres; the WHERE makes the
            # ownership check part of the one statement, so two raters racing
            # cannot both win
            cur = con.execute(
                "INSERT INTO answer_feedback (trace_id, rating, reason, rated_at, rated_by) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (trace_id) DO UPDATE SET rating = excluded.rating, "
                "reason = excluded.reason, rated_at = excluded.rated_at, "
                "rated_by = excluded.rated_by "
                "WHERE answer_feedback.rated_by IS NULL OR answer_feedback.rated_by = ? OR ?",
                (trace_id, rating, reason, now, rated_by, rated_by, bool(may_replace_others)),
            )
            if cur.rowcount == 0:
                raise PermissionError("this answer was rated by someone else")

    def summary(self) -> dict[str, Any]:
        """Counts only, never reasons (what /metrics shows)."""
        with state_db.connect(self.path) as con:
            rows = con.execute(
                "SELECT rating, COUNT(*) AS n FROM answer_feedback GROUP BY rating"
            ).fetchall()
        counts = {r["rating"]: int(r["n"]) for r in rows}
        up, down = counts.get("up", 0), counts.get("down", 0)
        total = up + down
        return {
            "total": total,
            "up": up,
            "down": down,
            "down_share": round(down / total, 3) if total else None,
        }

    def rated_down(self) -> list[dict[str, Any]]:
        with state_db.connect(self.path) as con:
            rows = con.execute(
                "SELECT trace_id, reason, rated_at FROM answer_feedback "
                "WHERE rating = 'down' ORDER BY rated_at"
            ).fetchall()
        return [dict(r) for r in rows]

    def _purge_due(self) -> None:
        if self.retention_days > 0:
            self.purge(self.retention_days)

    def purge(self, older_than_days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat()
        with state_db.connect(self.path) as con:
            n = len(
                con.execute(
                    "SELECT trace_id FROM answer_feedback WHERE rated_at < ?", (cutoff,)
                ).fetchall()
            )
            if n:
                con.execute("DELETE FROM answer_feedback WHERE rated_at < ?", (cutoff,))
        return n
