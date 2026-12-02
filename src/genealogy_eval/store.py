"""Team credentials, submission admission and durable score history."""

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hmac import compare_digest
from math import ceil
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep, time
from uuid import UUID, uuid4

from .challenge import COOLDOWN_SECONDS, Challenge, Normalized, canonical_json
from .errors import OrganizerError, invalid_key
from .scoring import grade

SQLITE_TIMEOUT_SECONDS = 10
FINAL_WINDOW_SECONDS = 30 * 60
FINAL_COOLDOWN_SECONDS = 5 * 60
GRACE_SECONDS = 10 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS challenge (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    fingerprint TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teams (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    api_key TEXT,
    credential_version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    archived_at REAL
);
CREATE TABLE IF NOT EXISTS submissions (
    id TEXT PRIMARY KEY,
    team_id TEXT NOT NULL REFERENCES teams(id),
    submitted_at REAL NOT NULL,
    predictions TEXT NOT NULL,
    public_score REAL NOT NULL,
    private_score REAL NOT NULL,
    idempotency_key TEXT,
    payload_sha256 TEXT NOT NULL,
    UNIQUE (team_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS submissions_team_time
    ON submissions (team_id, submitted_at DESC);
"""

STANDINGS = """
WITH scores AS (
    SELECT team_id, public_score, private_score,
           max(public_score) OVER (PARTITION BY team_id) AS best_public_score,
           max(private_score) OVER (PARTITION BY team_id) AS best_private_score,
           row_number() OVER (
               PARTITION BY team_id ORDER BY submitted_at DESC, rowid DESC
           ) AS recency
    FROM submissions
)
SELECT teams.id, teams.name, scores.public_score AS latest_public_score,
       scores.private_score AS latest_private_score, best_public_score, best_private_score
FROM teams LEFT JOIN scores ON scores.team_id = teams.id AND scores.recency = 1
WHERE teams.archived_at IS NULL
ORDER BY best_private_score DESC, teams.id
"""


def iso(timestamp: float | None) -> str | None:
    return None if timestamp is None else datetime.fromtimestamp(timestamp, UTC).isoformat()


@dataclass(frozen=True)
class Principal:
    team_id: str | None = None
    key_version: int | None = None

    @property
    def is_admin(self) -> bool:
        return self.team_id is None

    def require_admin(self) -> None:
        if not self.is_admin:
            raise OrganizerError(403, "forbidden", "Organizer credentials are required.")


def setup_database(path: Path) -> None:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.parent.stat().st_mode & 0o077:
        raise ValueError("Set the organizer database directory permissions to 0700.")
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if os.fstat(descriptor).st_mode & 0o077:
            raise ValueError("Set the organizer database permissions to 0600.")
    finally:
        os.close(descriptor)


def team_view(row: sqlite3.Row) -> dict[str, object]:
    return {
        "id": row["id"],
        "name": row["name"],
        "api_key": row["api_key"],
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
        "archived_at": iso(row["archived_at"]),
    }


def score_view(row: sqlite3.Row, *, include_private_score: bool) -> dict[str, object]:
    result = {
        "id": row["id"],
        "submitted_at": iso(row["submitted_at"]),
        "public_score": row["public_score"],
    }
    if include_private_score:
        result["private_score"] = row["private_score"]
    return result


class Store:
    def __init__(
        self,
        path: Path,
        admin_key: str,
        challenge: Challenge,
        *,
        clock: Callable[[], float] = time,
        public_cutoff: float | None = None,
    ) -> None:
        self.path = path.absolute()
        self.admin_key = admin_key
        self.challenge = challenge
        self.clock = clock
        self.public_cutoff = public_cutoff

    def open(self) -> None:
        setup_database(self.path)
        self._initialize_schema()
        fingerprint = self.challenge.fingerprint()
        with self.transaction(write=True) as db:
            db.execute("INSERT OR IGNORE INTO challenge VALUES (1, ?)", (fingerprint,))
            row = db.execute("SELECT fingerprint FROM challenge").fetchone()
            if row["fingerprint"] != fingerprint:
                raise ValueError(
                    "Challenge or scoring changed. Use a new database for the new challenge."
                )

    def _initialize_schema(self) -> None:
        deadline = monotonic() + SQLITE_TIMEOUT_SECONDS
        while True:
            try:
                with closing(
                    sqlite3.connect(self.path, timeout=max(0, deadline - monotonic()))
                ) as db:
                    mode = db.execute("PRAGMA journal_mode = WAL").fetchone()[0]
                    if mode != "wal":
                        raise ValueError("Organizer storage must support SQLite WAL mode.")
                    db.executescript(SCHEMA)
                return
            except sqlite3.OperationalError as error:
                remaining = deadline - monotonic()
                if (error.sqlite_errorcode & 0xFF) not in (
                    sqlite3.SQLITE_BUSY,
                    sqlite3.SQLITE_LOCKED,
                ) or remaining <= 0:
                    raise
                # A fresh database can report BUSY immediately as workers switch it to WAL.
                sleep(min(0.05, remaining))

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            uri = self.path.as_uri() + "?mode=rw"
            with closing(
                sqlite3.connect(uri, timeout=SQLITE_TIMEOUT_SECONDS, uri=True, isolation_level=None)
            ) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                with db:
                    yield db
        except sqlite3.Error:
            raise OrganizerError(
                503, "storage_unavailable", "Organizer storage is unavailable."
            ) from None

    def authenticate(self, token: str) -> Principal:
        if not token or len(token) > 256 or not token.isascii():
            raise invalid_key()
        if compare_digest(token, self.admin_key):
            return Principal()
        try:
            team_id = str(UUID(token.partition(".")[0]))
        except ValueError:
            raise invalid_key() from None
        with self.transaction() as db:
            row = db.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
            if (
                row is None
                or row["archived_at"] is not None
                or not compare_digest(token, row["api_key"])
            ):
                raise invalid_key()
            return Principal(team_id, row["credential_version"])

    def authorized_team(
        self, db: sqlite3.Connection, principal: Principal, team_id: str
    ) -> sqlite3.Row:
        if not principal.is_admin and principal.team_id != team_id:
            raise OrganizerError(404, "not_found", "Team not found.")
        row = db.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
        if row is None:
            raise OrganizerError(404, "not_found", "Team not found.")
        if not principal.is_admin and (
            row["archived_at"] is not None or row["credential_version"] != principal.key_version
        ):
            raise invalid_key()
        return row

    def create_team(self, principal: Principal, name: str) -> dict[str, object]:
        principal.require_admin()
        team_id = str(uuid4())
        key = f"{team_id}.{token_urlsafe(32)}"
        with self.transaction(write=True) as db:
            now = self.clock()
            row = db.execute(
                "INSERT INTO teams (id, name, api_key, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?) RETURNING *",
                (team_id, name, key, now, now),
            ).fetchone()
            return team_view(row)

    def list_teams(self, principal: Principal) -> list[dict[str, object]]:
        principal.require_admin()
        with self.transaction() as db:
            rows = db.execute("SELECT * FROM teams ORDER BY archived_at IS NOT NULL, name, id")
            return [team_view(row) for row in rows]

    def get_team(self, principal: Principal, team_id: str) -> dict[str, object]:
        with self.transaction() as db:
            return team_view(self.authorized_team(db, principal, team_id))

    def edit_team(
        self, principal: Principal, team_id: str, *, name: str | None = None
    ) -> dict[str, object]:
        with self.transaction(write=True) as db:
            row = self.authorized_team(db, principal, team_id)
            if row["archived_at"] is not None:
                raise OrganizerError(409, "archived_team", "This team is archived.")
            now = self.clock()
            if name is None:
                key = f"{team_id}.{token_urlsafe(32)}"
                row = db.execute(
                    "UPDATE teams SET api_key = ?, credential_version = credential_version + 1, "
                    "updated_at = ? WHERE id = ? RETURNING *",
                    (key, now, team_id),
                ).fetchone()
            else:
                row = db.execute(
                    "UPDATE teams SET name = ?, updated_at = ? WHERE id = ? RETURNING *",
                    (name, now, team_id),
                ).fetchone()
            return team_view(row)

    def archive_team(self, principal: Principal, team_id: str) -> None:
        principal.require_admin()
        with self.transaction(write=True) as db:
            row = self.authorized_team(db, principal, team_id)
            if row["archived_at"] is None:
                now = self.clock()
                db.execute(
                    "UPDATE teams SET api_key = NULL, credential_version = credential_version + 1, "
                    "archived_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, team_id),
                )

    def summary(
        self, db: sqlite3.Connection, team_id: str, *, include_private_score: bool
    ) -> dict[str, object]:
        latest = db.execute(
            "SELECT id, submitted_at, public_score, private_score FROM submissions "
            "WHERE team_id = ? ORDER BY submitted_at DESC, rowid DESC LIMIT 1",
            (team_id,),
        ).fetchone()
        best = db.execute(
            "SELECT max(public_score) AS public, max(private_score) AS private "
            "FROM submissions WHERE team_id = ?",
            (team_id,),
        ).fetchone()
        now = self.clock()
        next_at = self._next_admission(latest["submitted_at"]) if latest else None
        if self.public_cutoff is not None and (
            now >= self.public_cutoff or (next_at is not None and next_at >= self.public_cutoff)
        ):
            next_at = None
        result = {
            **self.public_schedule(),
            "server_time": iso(now),
            "latest": score_view(latest, include_private_score=include_private_score)
            if latest
            else None,
            "best_public_score": best["public"],
            "next_submission_at": iso(next_at),
        }
        if include_private_score:
            result["best_private_score"] = best["private"]
        return result

    @staticmethod
    def _submission_team(principal: Principal) -> str:
        if principal.team_id is None:
            raise OrganizerError(403, "forbidden", "Submit with your team API key.")
        return principal.team_id

    @staticmethod
    def _submission_retry(
        db: sqlite3.Connection, team_id: str, idempotency_key: str | None
    ) -> sqlite3.Row | None:
        if idempotency_key is None:
            return None
        return db.execute(
            "SELECT id, submitted_at, public_score, payload_sha256 FROM submissions "
            "WHERE team_id = ? AND idempotency_key = ?",
            (team_id, idempotency_key),
        ).fetchone()

    def public_schedule(self) -> dict[str, object]:
        if self.public_cutoff is None:
            return {}
        return {
            "submission_deadline": iso(self.public_cutoff),
            "reduced_cooldown_from": iso(self.public_cutoff - FINAL_WINDOW_SECONDS),
            "reduced_cooldown_seconds": FINAL_COOLDOWN_SECONDS,
        }

    def _next_admission(self, last: float) -> float:
        regular = last + COOLDOWN_SECONDS
        if self.public_cutoff is None:
            return regular
        reduced = max(self.public_cutoff - FINAL_WINDOW_SECONDS, last + FINAL_COOLDOWN_SECONDS)
        return min(regular, reduced, self.public_cutoff)

    def _check_admission(self, db: sqlite3.Connection, team_id: str, now: float) -> None:
        if self.public_cutoff is not None and now >= self.public_cutoff:
            if now >= self.public_cutoff + GRACE_SECONDS:
                raise OrganizerError(403, "submissions_closed", "Submissions are closed.")
            return
        last = db.execute(
            "SELECT max(submitted_at) FROM submissions WHERE team_id = ?", (team_id,)
        ).fetchone()[0]
        if last is not None:
            next_at = self._next_admission(last)
            if now < next_at:
                raise OrganizerError(
                    429,
                    "submission_cooldown",
                    "Your team is in its submission cooldown.",
                    retry_after=ceil(next_at - now),
                )

    def check_submission_window(self, principal: Principal, idempotency_key: str | None) -> None:
        """Reject ineligible new entries before reading or expanding their JSON."""
        team_id = self._submission_team(principal)
        with self.transaction() as db:
            self.authorized_team(db, principal, team_id)
            if self._submission_retry(db, team_id, idempotency_key) is None:
                self._check_admission(db, team_id, self.clock())

    def submit(
        self,
        principal: Principal,
        predictions: Normalized,
        idempotency_key: str | None,
    ) -> tuple[bool, dict[str, object]]:
        team_id = self._submission_team(principal)
        payload = canonical_json({"_submitted": predictions})
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self.transaction(write=True) as db:
            self.authorized_team(db, principal, team_id)
            existing = self._submission_retry(db, team_id, idempotency_key)
            if existing is not None:
                if existing["payload_sha256"] != digest:
                    saved = json.loads(
                        db.execute(
                            "SELECT predictions FROM submissions WHERE id = ?", (existing["id"],)
                        ).fetchone()["predictions"]
                    )
                    if "_submitted" not in saved and any(
                        isinstance(cell, dict)
                        for student in saved.values()
                        for capability in student.values()
                        for cell in capability.values()
                    ):
                        raise OrganizerError(
                            409,
                            "legacy_retry_unavailable",
                            "Check submission history for this earlier entry.",
                        )
                    if saved.get("_submitted", saved) != predictions:
                        raise OrganizerError(
                            409,
                            "idempotency_conflict",
                            "This retry key was used for a different submission.",
                        )
                return False, {
                    "submission": score_view(existing, include_private_score=False),
                    **self.summary(db, team_id, include_private_score=False),
                }
            now = self.clock()
            self._check_admission(db, team_id, now)
            grades = grade(self.challenge, predictions)
            row = db.execute(
                "INSERT INTO submissions (id, team_id, submitted_at, predictions, public_score, "
                "private_score, idempotency_key, payload_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "RETURNING id, submitted_at, public_score",
                (
                    str(uuid4()),
                    team_id,
                    now,
                    payload,
                    grades["public"],
                    grades["private"],
                    idempotency_key,
                    digest,
                ),
            ).fetchone()
            return True, {
                "submission": score_view(row, include_private_score=False),
                **self.summary(db, team_id, include_private_score=False),
            }

    def dashboard(self, principal: Principal, team_id: str) -> dict[str, object]:
        with self.transaction() as db:
            team = self.authorized_team(db, principal, team_id)
            rows = db.execute(
                "SELECT id, submitted_at, public_score, private_score FROM submissions "
                "WHERE team_id = ? ORDER BY submitted_at DESC, rowid DESC",
                (team_id,),
            )
            return {
                "team": team_view(team),
                "history": [score_view(row, include_private_score=True) for row in rows],
                **self.summary(db, team_id, include_private_score=True),
            }

    def submission_detail(
        self, principal: Principal, team_id: str, submission_id: str
    ) -> dict[str, object]:
        with self.transaction() as db:
            self.authorized_team(db, principal, team_id)
            row = db.execute(
                "SELECT * FROM submissions WHERE team_id = ? AND id = ?", (team_id, submission_id)
            ).fetchone()
            if row is None:
                raise OrganizerError(404, "not_found", "Submission not found.")
            saved = json.loads(row["predictions"])
            if "_submitted" in saved:
                predictions = saved["_submitted"]
            else:
                # Older rows cannot distinguish submitted variances from private defaults.
                predictions = {
                    student_id: {
                        capability: {
                            teacher: {"mean": cell["mean"]} if isinstance(cell, dict) else cell
                            for teacher, cell in values.items()
                        }
                        for capability, values in saved[student_id].items()
                    }
                    for student_id, student in self.challenge.students.items()
                    if student.split == "public"
                }
            return {
                **score_view(row, include_private_score=True),
                "students": [
                    {
                        "id": student_id,
                        "teachers": student.teachers,
                        "predictions": predictions[student_id],
                        "reference": self.challenge.truth[student_id],
                    }
                    for student_id, student in self.challenge.students.items()
                    if student.split == "public"
                ],
            }

    def public_results(self) -> list[float]:
        with self.transaction() as db:
            return [
                row[0]
                for row in db.execute(
                    "SELECT max(public_score) AS best FROM submissions "
                    "JOIN teams ON teams.id = submissions.team_id WHERE teams.archived_at IS NULL "
                    "GROUP BY team_id ORDER BY best DESC"
                )
            ]

    def standings(
        self, principal: Principal, *, include_history: bool = False
    ) -> list[dict[str, object]]:
        principal.require_admin()
        with self.transaction() as db:
            items = [dict(row) for row in db.execute(STANDINGS)]
            if include_history:
                histories: dict[str, list[dict[str, object]]] = {item["id"]: [] for item in items}
                rows = db.execute(
                    "SELECT s.team_id, s.submitted_at, s.private_score FROM submissions s "
                    "JOIN teams t ON t.id = s.team_id WHERE t.archived_at IS NULL "
                    "ORDER BY s.submitted_at, s.rowid"
                )
                for row in rows:
                    histories[row["team_id"]].append(
                        {"submitted_at": iso(row["submitted_at"]), "score": row["private_score"]}
                    )
                for item in items:
                    item["score_history"] = histories[item["id"]]
            return items
