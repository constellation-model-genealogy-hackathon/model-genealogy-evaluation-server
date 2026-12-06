"""Team credentials, submission admission and durable score history."""

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hmac import compare_digest, digest
from math import ceil
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep, time
from uuid import UUID, uuid4

from .challenge import COOLDOWN_SECONDS, LEGACY_SCORING, Challenge, Normalized, canonical_json
from .errors import OrganizerError, invalid_key
from .scoring import grade, grade_split

SQLITE_TIMEOUT_SECONDS = 10
FINAL_WINDOW_SECONDS = 10 * 60
FINAL_COOLDOWN_SECONDS = 5 * 60
LAST_MINUTE_SECONDS = 60
LAST_MINUTE_COOLDOWN_SECONDS = 2
GRACE_SECONDS = 60
NODE_STALE_SECONDS = 120

SCHEMA = """
CREATE TABLE IF NOT EXISTS challenge (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    fingerprint TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS announcement (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    id TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teams (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    api_key TEXT,
    credential_version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    archived_at REAL,
    github_repo_url TEXT,
    openrouter_key_hash TEXT,
    openrouter_api_key TEXT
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
CREATE TABLE IF NOT EXISTS team_nodes (
    id TEXT PRIMARY KEY,
    team_id TEXT NOT NULL UNIQUE REFERENCES teams(id),
    name TEXT NOT NULL,
    registration_nonce TEXT NOT NULL,
    last_seen_at REAL,
    metrics TEXT
);
CREATE TABLE IF NOT EXISTS preset_teams (
    slot INTEGER PRIMARY KEY CHECK (slot BETWEEN 1 AND 8),
    team_id TEXT NOT NULL UNIQUE REFERENCES teams(id)
);
CREATE TABLE IF NOT EXISTS node_ssh (
    node_id TEXT PRIMARY KEY REFERENCES team_nodes(id) ON DELETE CASCADE,
    command TEXT NOT NULL,
    password TEXT NOT NULL,
    expires_at REAL
);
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
        "github_repo_url": row["github_repo_url"],
        "openrouter_key_configured": bool(row["openrouter_api_key"]),
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
        "archived_at": iso(row["archived_at"]),
    }


def score_view(row: sqlite3.Row) -> dict[str, object]:
    return {
        "id": row["id"],
        "submitted_at": iso(row["submitted_at"]),
        "public_score": row["public_score"],
        "private_score": row["private_score"],
    }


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
                if not any(
                    row["fingerprint"] == self.challenge.fingerprint(scoring_version=version)
                    for version in LEGACY_SCORING
                ):
                    raise ValueError(
                        "Challenge or scoring changed. Use a new database for the new challenge."
                    )
                self._regrade_submissions(db)
                db.execute("UPDATE challenge SET fingerprint = ?", (fingerprint,))
            columns = {column["name"] for column in db.execute("PRAGMA table_info(teams)")}
            if "github_repo_url" not in columns:
                db.execute("ALTER TABLE teams ADD COLUMN github_repo_url TEXT")
            if "openrouter_key_hash" not in columns:
                db.execute("ALTER TABLE teams ADD COLUMN openrouter_key_hash TEXT")
            if "openrouter_api_key" not in columns:
                db.execute("ALTER TABLE teams ADD COLUMN openrouter_api_key TEXT")

    def _regrade_submissions(self, db: sqlite3.Connection) -> None:
        for row in db.execute("SELECT id, predictions FROM submissions"):
            saved = json.loads(row["predictions"])
            scores = grade(self.challenge, saved.get("_submitted", saved))
            db.execute(
                "UPDATE submissions SET public_score = ?, private_score = ? WHERE id = ?",
                (scores["public"], scores["private"], row["id"]),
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

    def create_team(
        self, principal: Principal, name: str, openrouter_api_key: str
    ) -> dict[str, object]:
        principal.require_admin()
        with self.transaction(write=True) as db:
            return team_view(self._create_team(db, name, openrouter_api_key))

    def _create_team(
        self, db: sqlite3.Connection, name: str, openrouter_api_key: str
    ) -> sqlite3.Row:
        team_id = str(uuid4())
        key = f"{team_id}.{token_urlsafe(32)}"
        key_hash = self._unassigned_openrouter_hash(db, team_id, openrouter_api_key)
        now = self.clock()
        return db.execute(
            "INSERT INTO teams (id, name, api_key, created_at, updated_at, "
            "openrouter_key_hash, openrouter_api_key) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING *",
            (team_id, name, key, now, now, key_hash, openrouter_api_key),
        ).fetchone()

    def list_teams(self, principal: Principal) -> list[dict[str, object]]:
        principal.require_admin()
        with self.transaction() as db:
            rows = db.execute("SELECT * FROM teams ORDER BY archived_at IS NOT NULL, name, id")
            return [team_view(row) for row in rows]

    def get_team(self, principal: Principal, team_id: str) -> dict[str, object]:
        with self.transaction() as db:
            return team_view(self.authorized_team(db, principal, team_id))

    def preset_teams(
        self, actor: Principal, keys: list[str] | None = None
    ) -> list[dict[str, object]]:
        actor.require_admin()
        roster = "SELECT teams.*, preset_teams.slot FROM preset_teams JOIN teams ON teams.id = team_id ORDER BY slot"
        with self.transaction(write=keys is not None) as db:
            if keys is not None:
                existing = {row["slot"]: row for row in db.execute(roster)}
                for slot, key in enumerate(keys, start=1):
                    team = existing.get(slot)
                    if team is None:
                        created = self._create_team(db, f"Team {slot:02d}", key)
                        db.execute(
                            "INSERT INTO preset_teams (slot, team_id) VALUES (?, ?)",
                            (slot, created["id"]),
                        )
                    elif team["archived_at"] is not None:
                        raise OrganizerError(
                            409, "archived_team", f"Team slot {slot:02d} is archived."
                        )
                    elif not team["openrouter_api_key"]:
                        self._set_openrouter_key(db, team["id"], key)
                    elif team["openrouter_api_key"] != key:
                        raise OrganizerError(
                            409,
                            "key_already_linked",
                            f"Team slot {slot:02d} already has an OpenRouter key.",
                        )
            return [{**team_view(row), "slot": row["slot"]} for row in db.execute(roster)]

    def repository_setup_key(self, team_id: str) -> str:
        return digest(
            self.admin_key.encode(), f"github-repository:{team_id}".encode(), "sha256"
        ).hex()

    def check_repository_setup_key(self, team_id: str, token: str) -> bool:
        return (
            len(token) == 64
            and token.isascii()
            and compare_digest(token, self.repository_setup_key(team_id))
        )

    def set_repository(
        self, principal: Principal, team_id: str, url: str, *, once: bool = False
    ) -> None:
        principal.require_admin()
        with self.transaction(write=True) as db:
            row = self.authorized_team(db, principal, team_id)
            if row["archived_at"] is not None:
                raise OrganizerError(409, "archived_team", "This team is archived.")
            if row["github_repo_url"] != url:
                if once and row["github_repo_url"] is not None:
                    raise OrganizerError(
                        409, "repo_already_set", "This team already has a repository."
                    )
                db.execute(
                    "UPDATE teams SET github_repo_url = ?, updated_at = ? WHERE id = ?",
                    (url, self.clock(), team_id),
                )

    def openrouter_key(self, principal: Principal, team_id: str) -> tuple[str | None, str | None]:
        with self.transaction() as db:
            row = self.authorized_team(db, principal, team_id)
            return row["openrouter_key_hash"], row["openrouter_api_key"]

    def _node_key(self, node: sqlite3.Row) -> str:
        identity = f"node-metrics:{node['team_id']}:{node['id']}:{node['registration_nonce']}"
        return digest(self.admin_key.encode(), identity.encode(), "sha256").hex()

    def assign_node(
        self,
        actor: Principal,
        team_id: str,
        node_id: str,
        name: str,
        command: str,
        password: str,
        expires_at: float | None,
    ) -> dict[str, str]:
        actor.require_admin()
        with self.transaction(write=True) as db:
            team = self.authorized_team(db, actor, team_id)
            if team["archived_at"] is not None:
                raise OrganizerError(409, "archived_team", "This team is archived.")
            if expires_at is not None and expires_at <= self.clock():
                raise OrganizerError(400, "expired_access", "SSH access must expire in the future.")
            db.execute(
                "INSERT INTO team_nodes (id, team_id, name, registration_nonce) VALUES (?, ?, ?, ?) "
                "ON CONFLICT DO NOTHING",
                (node_id, team_id, name, token_urlsafe(24)),
            )
            node = db.execute(
                "SELECT * FROM team_nodes WHERE id = ? AND team_id = ?",
                (node_id, team_id),
            ).fetchone()
            if node is None:
                raise OrganizerError(
                    409, "node_already_registered", "This node or team already has a registration."
                )
            db.execute(
                "INSERT INTO node_ssh VALUES (?, ?, ?, ?) ON CONFLICT(node_id) DO UPDATE SET "
                "command = excluded.command, password = excluded.password, expires_at = excluded.expires_at",
                (node_id, command, password, expires_at),
            )
            return {"node_id": node_id, "team_id": team_id, "node_key": self._node_key(node)}

    def node_access(self, actor: Principal, team_id: str) -> dict[str, object]:
        with self.transaction() as db:
            team = self.authorized_team(db, actor, team_id)
            access = db.execute(
                "SELECT node_ssh.* FROM node_ssh JOIN team_nodes ON team_nodes.id = node_ssh.node_id "
                "WHERE team_nodes.team_id = ? AND (expires_at IS NULL OR expires_at > ?)",
                (team_id, self.clock()),
            ).fetchone()
            if access is None or team["archived_at"] is not None:
                raise OrganizerError(404, "not_found", "SSH access is not available for this team.")
            return {
                "command": access["command"],
                "password": access["password"],
                "expires_at": iso(access["expires_at"]),
            }

    def report_node(self, node_id: str, key: str, metrics: str) -> None:
        with self.transaction(write=True) as db:
            node = db.execute(
                "SELECT team_nodes.* FROM team_nodes JOIN teams ON teams.id = team_nodes.team_id "
                "WHERE team_nodes.id = ? AND teams.archived_at IS NULL",
                (node_id,),
            ).fetchone()
            if (
                node is None
                or len(key) != 64
                or not key.isascii()
                or not compare_digest(key, self._node_key(node))
            ):
                raise invalid_key()
            db.execute(
                "UPDATE team_nodes SET last_seen_at = ?, metrics = ? WHERE id = ?",
                (self.clock(), metrics, node_id),
            )

    def unregister_node(self, actor: Principal, team_id: str) -> None:
        actor.require_admin()
        with self.transaction(write=True) as db:
            self.authorized_team(db, actor, team_id)
            db.execute("DELETE FROM team_nodes WHERE team_id = ?", (team_id,))

    def _node_status(self, db: sqlite3.Connection, team_id: str) -> dict[str, object] | None:
        node = db.execute("SELECT * FROM team_nodes WHERE team_id = ?", (team_id,)).fetchone()
        if node is None:
            return None
        seen = node["last_seen_at"]
        status = (
            "waiting"
            if seen is None
            else "online"
            if self.clock() - seen < NODE_STALE_SECONDS
            else "stale"
        )
        return {
            "name": node["name"],
            "status": status,
            "last_seen_at": iso(seen),
            "metrics": json.loads(node["metrics"]) if seen is not None else None,
        }

    @staticmethod
    def _unassigned_openrouter_hash(db: sqlite3.Connection, team_id: str, api_key: str) -> str:
        key_hash = hashlib.sha256(api_key.encode()).hexdigest()
        if db.execute(
            "SELECT 1 FROM teams WHERE openrouter_key_hash = ? AND id != ?", (key_hash, team_id)
        ).fetchone():
            raise OrganizerError(409, "key_already_linked", "That key is assigned to another team.")
        return key_hash

    def _set_openrouter_key(self, db: sqlite3.Connection, team_id: str, api_key: str) -> None:
        key_hash = self._unassigned_openrouter_hash(db, team_id, api_key)
        db.execute(
            "UPDATE teams SET openrouter_key_hash = ?, openrouter_api_key = ?, updated_at = ? WHERE id = ?",
            (key_hash, api_key, self.clock(), team_id),
        )

    def set_openrouter_key(self, principal: Principal, team_id: str, api_key: str) -> None:
        principal.require_admin()
        with self.transaction(write=True) as db:
            row = self.authorized_team(db, principal, team_id)
            if row["archived_at"] is not None:
                raise OrganizerError(409, "archived_team", "This team is archived.")
            self._set_openrouter_key(db, team_id, api_key)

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

    def summary(self, db: sqlite3.Connection, team_id: str) -> dict[str, object]:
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
        return {
            **self.public_schedule(),
            "cooldown_seconds": COOLDOWN_SECONDS,
            "server_time": iso(now),
            "latest": score_view(latest) if latest else None,
            "best_public_score": best["public"],
            "best_private_score": best["private"],
            "next_submission_at": iso(next_at),
        }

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
            "SELECT id, submitted_at, public_score, private_score, payload_sha256 "
            "FROM submissions "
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
            "last_minute_cooldown_from": iso(self.public_cutoff - LAST_MINUTE_SECONDS),
            "last_minute_cooldown_seconds": LAST_MINUTE_COOLDOWN_SECONDS,
        }

    def _next_admission(self, last: float) -> float:
        regular = last + COOLDOWN_SECONDS
        if self.public_cutoff is None:
            return regular
        reduced = max(self.public_cutoff - FINAL_WINDOW_SECONDS, last + FINAL_COOLDOWN_SECONDS)
        last_minute = max(
            self.public_cutoff - LAST_MINUTE_SECONDS, last + LAST_MINUTE_COOLDOWN_SECONDS
        )
        return min(regular, reduced, last_minute)

    def _check_admission(self, db: sqlite3.Connection, team_id: str, now: float) -> None:
        if self.public_cutoff is not None and now >= self.public_cutoff + GRACE_SECONDS:
            raise OrganizerError(403, "submissions_closed", "Submissions are closed.")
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

    def preview(
        self, principal: Principal, predictions: Normalized
    ) -> tuple[float, dict[str, float]]:
        team_id = self._submission_team(principal)
        with self.transaction() as db:
            self.authorized_team(db, principal, team_id)
        return grade_split(self.challenge, predictions, "public", partial=True)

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
                    "submission": score_view(existing),
                    **self.summary(db, team_id),
                }
            now = self.clock()
            self._check_admission(db, team_id, now)
            grades = grade(self.challenge, predictions)
            row = db.execute(
                "INSERT INTO submissions (id, team_id, submitted_at, predictions, public_score, "
                "private_score, idempotency_key, payload_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "RETURNING id, submitted_at, public_score, private_score",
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
                "submission": score_view(row),
                **self.summary(db, team_id),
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
                "team": {
                    **team_view(team),
                    "openrouter_api_key": team["openrouter_api_key"]
                    if team["archived_at"] is None
                    else None,
                },
                "history": [score_view(row) for row in rows],
                "node": self._node_status(db, team_id),
                **self.summary(db, team_id),
            }

    def submission_detail(
        self,
        principal: Principal,
        team_id: str,
        submission_id: str,
        *,
        include_private: bool = False,
    ) -> dict[str, object]:
        if include_private:
            principal.require_admin()
        with self.transaction() as db:
            self.authorized_team(db, principal, team_id)
            row = db.execute(
                "SELECT * FROM submissions WHERE team_id = ? AND id = ?", (team_id, submission_id)
            ).fetchone()
            if row is None:
                raise OrganizerError(404, "not_found", "Submission not found.")
            students = [
                (student_id, student)
                for student_id, student in self.challenge.students.items()
                if include_private or student.split == "public"
            ]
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
                    for student_id, _ in students
                    if student_id in saved
                }
            return {
                **score_view(row),
                "students": [
                    {
                        "id": student_id,
                        **({"split": student.split} if include_private else {}),
                        "teachers": student.teachers,
                        "predictions": predictions[student_id],
                        "reference": self.challenge.truth[student_id],
                    }
                    for student_id, student in students
                    if student_id in predictions
                ],
            }

    def judging_history(self, principal: Principal, team_id: str) -> dict[str, object]:
        principal.require_admin()
        with self.transaction() as db:
            team = self.authorized_team(db, principal, team_id)
            submissions = db.execute(
                "SELECT id, submitted_at, public_score, private_score FROM submissions "
                "WHERE team_id = ? ORDER BY submitted_at, rowid",
                (team_id,),
            )
            return {
                "github_repo_url": team["github_repo_url"],
                "submissions": [score_view(row) for row in submissions],
            }

    def announcement(self) -> dict[str, str] | None:
        with self.transaction() as db:
            row = db.execute("SELECT id, message FROM announcement WHERE singleton = 1").fetchone()
            return dict(row) if row is not None else None

    def publish_announcement(self, principal: Principal, message: str) -> dict[str, str]:
        principal.require_admin()
        announcement_id = str(uuid4())
        with self.transaction(write=True) as db:
            db.execute(
                "INSERT INTO announcement (singleton, id, message) VALUES (1, ?, ?) "
                "ON CONFLICT (singleton) DO UPDATE SET id = excluded.id, message = excluded.message",
                (announcement_id, message),
            )
        return {"id": announcement_id, "message": message}

    def clear_announcement(self, principal: Principal) -> None:
        principal.require_admin()
        with self.transaction(write=True) as db:
            db.execute("DELETE FROM announcement WHERE singleton = 1")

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
