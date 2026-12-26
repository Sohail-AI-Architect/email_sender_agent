import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from mail_state import DailyLimit, Duplicate, Ledger, StateError

NOW = datetime(2026, 1, 1, 23, 59, tzinfo=UTC)
DAY = NOW.date().isoformat()


def test_counter_rollover_and_replay(tmp_path):
    file = tmp_path / "db"
    ledger = Ledger(file, "owner")
    for n in range(20):
        op = ledger.reserve(str(n), now=NOW)
        ledger.complete(op)
    assert ledger.counts(DAY) == (20, 0)
    with pytest.raises(DailyLimit):
        ledger.reserve("new", now=NOW)
    restarted = Ledger(file, "OWNER")
    tomorrow = NOW + timedelta(minutes=1)
    with pytest.raises(Duplicate):
        restarted.reserve("0", now=tomorrow)
    restarted.reserve("new", now=tomorrow)
    assert restarted.counts("2026-01-02") == (0, 1)
    Ledger(file, "another").reserve("0", now=NOW)


def test_pending_is_durable(tmp_path):
    path = tmp_path / "db"
    ledger = Ledger(path, "owner", limit=1)
    op = ledger.reserve("a", now=NOW)
    restarted = Ledger(path, "owner", limit=1)
    with pytest.raises(Duplicate):
        restarted.reserve("a", now=NOW)
    with pytest.raises(DailyLimit):
        restarted.reserve("b", now=NOW)
    with pytest.raises(StateError):
        restarted.complete("unknown")
    assert restarted.counts(DAY) == (0, 1)
    restarted.complete(op)
    with pytest.raises(StateError):
        restarted.complete(op)
    assert restarted.counts(DAY) == (1, 0)


@pytest.mark.parametrize(("same", "expected"), [(True, 1), (False, 3)])
def test_concurrent_reservations(tmp_path, same, expected):
    ledger = Ledger(tmp_path / "mail.db", "user", limit=3)

    def worker(n):
        try:
            op = ledger.reserve("a" if same else str(n), now=NOW)
        except (Duplicate, DailyLimit):
            return 0
        ledger.complete(op)
        return 1

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(pool.map(worker, range(12))) == expected
    assert ledger.counts(DAY) == (expected, 0)


def test_transaction_rolls_back(tmp_path):
    ledger = Ledger(tmp_path / "db", "owner")
    op = ledger.reserve("unique", now=NOW)
    with pytest.raises(sqlite3.OperationalError):
        with ledger._transaction() as conn:
            conn.execute("UPDATE deliveries SET state='sent' WHERE op=?", (op,))
            conn.execute("SELECT * FROM missing")
    assert ledger.counts(DAY) == (0, 1)
