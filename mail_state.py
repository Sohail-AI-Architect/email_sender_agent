"""Durable per-account delivery ledger. No addresses, bodies or tokens on disk."""

import hashlib
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


class StateError(Exception):
    pass


class Duplicate(StateError):
    pass


class DailyLimit(StateError):
    pass


def state_file() -> Path:
    home = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".local/state"
    folder = home / "email_sender_agent"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        not folder.is_absolute()
        or folder.is_symlink()
        or folder.resolve().is_relative_to(Path(__file__).resolve().parent)
    ):
        raise StateError("Unsafe state location.")
    if os.name == "posix" and (
        folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077
    ):
        raise StateError("State directory must be owner-only.")
    db = folder / "ledger.sqlite3"
    if db.is_symlink():
        raise StateError("Unsafe ledger path.")
    return db


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Ledger:
    """Count sent rows plus pending reservations under a single SQLite write lock."""

    def __init__(self, path: Path, account: str, limit: int = 20):
        self.path = path
        self.owner = digest(account.casefold())
        self.limit = limit
        with self._transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS deliveries (
                    account TEXT NOT NULL, source TEXT NOT NULL,
                    op TEXT NOT NULL UNIQUE, day TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending','sent')),
                    PRIMARY KEY(account, source)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS by_day ON deliveries(account, day)")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=10, isolation_level=None)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def reserve(self, message_id: str, *, now: datetime | None = None) -> str:
        """Pending rows block retries even after a timeout or process crash."""
        source = digest(message_id)
        op = uuid4().hex
        with self._transaction() as db:
            day = (now or datetime.now(UTC)).astimezone(UTC).date().isoformat()
            if db.execute(
                "SELECT 1 FROM deliveries WHERE account=? AND source=?",
                (self.owner, source),
            ).fetchone():
                raise Duplicate("Already sent or pending. Reconcile with Gmail Sent.")
            used = db.execute(
                "SELECT COUNT(*) FROM deliveries WHERE account=? AND day=?",
                (self.owner, day),
            ).fetchone()[0]
            if used >= self.limit:
                raise DailyLimit("Daily delivery limit reached.")
            db.execute(
                "INSERT INTO deliveries VALUES (?,?,?,?, 'pending')",
                (self.owner, source, op, day),
            )
        return op

    def complete(self, op: str) -> None:
        # The counter is the count of sent rows, so no independent increment can be lost.
        with self._transaction() as db:
            cursor = db.execute(
                "UPDATE deliveries SET state='sent' WHERE account=? AND op=? AND state='pending'",
                (self.owner, op),
            )
            if cursor.rowcount != 1:
                raise StateError("Delivery reservation missing or already completed.")

    def counts(self, day: str) -> tuple[int, int]:
        with self._transaction() as db:
            counts = dict(
                db.execute(
                    "SELECT state, COUNT(*) FROM deliveries WHERE account=? AND day=? GROUP BY state",
                    (self.owner, day),
                )
            )
        return counts.get("sent", 0), counts.get("pending", 0)
