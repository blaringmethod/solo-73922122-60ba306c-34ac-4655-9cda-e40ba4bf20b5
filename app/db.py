"""SQLite persistence for the single stored race.

Every request opens its own connection.  Writes take ``BEGIN IMMEDIATE`` so
that sync-point correction and publication serialise against each other: a
publish always evaluates whatever evidence is committed at the moment it
writes, never a snapshot read before a concurrent correction.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

RACE_ID = 1
RACE_NAME = "接力赛"
MAX_CARDS = 12

SCHEMA = """
CREATE TABLE IF NOT EXISTS race (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_point (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    race_id     INTEGER NOT NULL REFERENCES race(id),
    position    INTEGER NOT NULL,
    a_from_ms   INTEGER NOT NULL,
    a_to_ms     INTEGER NOT NULL CHECK (a_from_ms <= a_to_ms),
    b_ms        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS handover (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    race_id          INTEGER NOT NULL REFERENCES race(id),
    label            TEXT NOT NULL DEFAULT '',
    zone_a_from_ms   INTEGER NOT NULL,
    zone_a_to_ms     INTEGER NOT NULL CHECK (zone_a_from_ms <= zone_a_to_ms),
    handover_b_ms    INTEGER NOT NULL,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS publication (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    handover_id             INTEGER NOT NULL REFERENCES handover(id),
    revision                INTEGER NOT NULL,
    status                  TEXT NOT NULL
                                CHECK (status IN ('active', 'retracted')),
    verdict                 TEXT NOT NULL
                                CHECK (verdict IN ('in_zone', 'out_of_zone')),
    evidence_json           TEXT NOT NULL,
    possible_from_ms        INTEGER NOT NULL,
    possible_to_ms          INTEGER NOT NULL,
    signed_at               TEXT NOT NULL,
    closed_at               TEXT,
    close_reason            TEXT,
    UNIQUE (handover_id, revision)
);

CREATE UNIQUE INDEX IF NOT EXISTS one_active_publication_per_handover
    ON publication(handover_id) WHERE status = 'active';

CREATE INDEX IF NOT EXISTS publication_by_handover
    ON publication(handover_id, revision DESC);

-- -- review desk: A-camera storage cards, loans and tickets -------------------

CREATE TABLE IF NOT EXISTS card (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    card_no        TEXT NOT NULL UNIQUE,
    registered_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS card_segment (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id     INTEGER NOT NULL REFERENCES card(id),
    position    INTEGER NOT NULL,
    from_ms     INTEGER NOT NULL,
    to_ms       INTEGER NOT NULL CHECK (from_ms <= to_ms)
);

CREATE INDEX IF NOT EXISTS card_segment_by_card
    ON card_segment(card_id, position, id);

CREATE TABLE IF NOT EXISTS review_ticket (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    status          TEXT NOT NULL CHECK (status IN ('reserved', 'returned')),
    offset_from_ms  INTEGER NOT NULL,
    offset_to_ms    INTEGER NOT NULL CHECK (offset_from_ms <= offset_to_ms),
    created_at      TEXT NOT NULL,
    returned_at     TEXT
);

CREATE TABLE IF NOT EXISTS review_ticket_handover (
    ticket_id          INTEGER NOT NULL REFERENCES review_ticket(id),
    position           INTEGER NOT NULL,
    handover_id        INTEGER NOT NULL REFERENCES handover(id),
    required_from_ms   INTEGER NOT NULL,
    required_to_ms     INTEGER NOT NULL CHECK (required_from_ms <= required_to_ms),
    PRIMARY KEY (ticket_id, position)
);

CREATE TABLE IF NOT EXISTS card_loan (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id    INTEGER NOT NULL REFERENCES review_ticket(id),
    card_id      INTEGER NOT NULL REFERENCES card(id),
    status       TEXT NOT NULL CHECK (status IN ('reserved', 'returned')),
    reserved_at  TEXT NOT NULL,
    returned_at  TEXT
);

-- A card is lent to at most one ticket at a time; returning the ticket (which
-- flips every loan to 'returned') makes it idle again.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_loan_per_card
    ON card_loan(card_id) WHERE status = 'reserved';

CREATE INDEX IF NOT EXISTS loan_by_ticket ON card_loan(ticket_id, id);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.path,
            timeout=10.0,
            isolation_level=None,  # explicit transactions only
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    @contextmanager
    def read_tx(self) -> Iterator[sqlite3.Connection]:
        """A single consistent committed snapshot for a read request."""
        conn = self.connect()
        try:
            conn.execute("BEGIN DEFERRED")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        """Serialised writer; acquires SQLite's write lock before reading."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def init(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            conn.executescript(SCHEMA)
            conn.execute(
                "INSERT OR IGNORE INTO race (id, name, created_at) VALUES (?, ?, ?)",
                (RACE_ID, RACE_NAME, utc_now()),
            )
        finally:
            conn.close()
