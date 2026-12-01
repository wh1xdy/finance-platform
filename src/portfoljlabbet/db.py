"""SQLite. Händelseloggen är sanningen; övriga tabeller gäller bara inloggning.

Ligor, medlemskap, order, kurser och fyllningar finns bara i händelseloggen.
Smeknamn och lösenord ligger utanför kedjan, så att ett konto kan tas bort
utan att kedjan bryts (kedjan känner bara till slumpade användar-id).
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS handelse (
    nr INTEGER PRIMARY KEY,
    tid TEXT NOT NULL,
    typ TEXT NOT NULL,
    data TEXT NOT NULL,
    innehall TEXT NOT NULL,
    foregaende TEXT NOT NULL,
    hash TEXT NOT NULL UNIQUE
);
CREATE TRIGGER IF NOT EXISTS handelse_ingen_andring BEFORE UPDATE ON handelse
BEGIN SELECT RAISE(ABORT, 'händelseloggen får inte ändras'); END;
CREATE TRIGGER IF NOT EXISTS handelse_ingen_radering BEFORE DELETE ON handelse
BEGIN SELECT RAISE(ABORT, 'händelseloggen får inte raderas'); END;

CREATE TABLE IF NOT EXISTS anvandare (
    id TEXT PRIMARY KEY,
    smeknamn TEXT UNIQUE COLLATE NOCASE,
    losenord TEXT,
    admin INTEGER NOT NULL DEFAULT 0,
    skapad TEXT NOT NULL,
    borttagen TEXT
);

CREATE TABLE IF NOT EXISTS session (
    token_hash TEXT PRIMARY KEY,
    anvandare_id TEXT NOT NULL REFERENCES anvandare(id),
    csrf TEXT NOT NULL,
    skapad TEXT NOT NULL,
    senast TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_nyckel (
    id INTEGER PRIMARY KEY,
    anvandare_id TEXT NOT NULL REFERENCES anvandare(id),
    hash TEXT NOT NULL UNIQUE,
    prefix TEXT NOT NULL,
    namn TEXT NOT NULL,
    skapad TEXT NOT NULL,
    senast_anvand TEXT,
    aterkallad TEXT
);

CREATE TABLE IF NOT EXISTS inbjudan (
    kod_hash TEXT PRIMARY KEY,
    liga_id TEXT NOT NULL,
    skapad TEXT NOT NULL,
    giltig_till TEXT NOT NULL,
    anvand TEXT,
    anvand_av TEXT
);

CREATE TABLE IF NOT EXISTS aterstallning (
    kod_hash TEXT PRIMARY KEY,
    anvandare_id TEXT NOT NULL REFERENCES anvandare(id),
    giltig_till TEXT NOT NULL,
    anvand TEXT
);
"""


def oppna(sokvag: Path) -> sqlite3.Connection:
    db = sqlite3.connect(sokvag, isolation_level=None, check_same_thread=False, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    return db


@contextmanager
def transaktion(db: sqlite3.Connection):
    """BEGIN IMMEDIATE, så att två processer aldrig skriver kedjan samtidigt. Kan nästlas."""
    if db.in_transaction:
        yield db
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")
