"""Hashkedjad händelselogg.

Varje händelse har
    innehall = sha256(kanonisk(data))
    hash     = sha256(kanonisk({nr, tid, typ, foregaende, innehall}))
Uppdelningen gör att en export kan dölja innehållet i en händelse (t.ex. en annan
spelares order som ännu inte fyllts) och ändå gå att kontrollera: kedjan räknas om
med innehållshashen, och den som har datan kan kontrollera att den ger samma hash.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Iterator

from portfoljlabbet import Fel
from portfoljlabbet.db import transaktion
from portfoljlabbet.tid import iso, nu

GENESIS = "0" * 64


def kanonisk(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def innehallshash(data: Any) -> str:
    return sha256(kanonisk(data))


def posthash(nr: int, tid: str, typ: str, foregaende: str, innehall: str) -> str:
    return sha256(kanonisk({"nr": nr, "tid": tid, "typ": typ, "foregaende": foregaende, "innehall": innehall}))


@dataclass(frozen=True)
class Handelse:
    nr: int
    tid: str
    typ: str
    data: dict | None
    innehall: str
    foregaende: str
    hash: str

    def som_dict(self, dold: bool = False) -> dict:
        return {"nr": self.nr, "tid": self.tid, "typ": self.typ, "data": None if dold else self.data,
                "innehall": self.innehall, "foregaende": self.foregaende, "hash": self.hash}

    @staticmethod
    def fran_rad(r: sqlite3.Row) -> "Handelse":
        return Handelse(r["nr"], r["tid"], r["typ"], json.loads(r["data"]), r["innehall"], r["foregaende"], r["hash"])


def huvud(db: sqlite3.Connection) -> Handelse | None:
    r = db.execute("SELECT * FROM handelse ORDER BY nr DESC LIMIT 1").fetchone()
    return Handelse.fran_rad(r) if r else None


def logga(db: sqlite3.Connection, typ: str, data: dict) -> Handelse:
    with transaktion(db):
        h = huvud(db)
        nr = 1 if h is None else h.nr + 1
        foregaende = GENESIS if h is None else h.hash
        tid = iso(nu())
        if h is not None and tid < h.tid:
            raise Fel("Klockan går bakåt jämfört med senaste händelsen. Avbryter.")
        innehall = innehallshash(data)
        hsh = posthash(nr, tid, typ, foregaende, innehall)
        db.execute(
            "INSERT INTO handelse (nr, tid, typ, data, innehall, foregaende, hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (nr, tid, typ, kanonisk(data).decode(), innehall, foregaende, hsh),
        )
        return Handelse(nr, tid, typ, data, innehall, foregaende, hsh)


def alla(db: sqlite3.Connection, fran: int = 0) -> Iterator[Handelse]:
    for r in db.execute("SELECT * FROM handelse WHERE nr > ? ORDER BY nr", (fran,)):
        yield Handelse.fran_rad(r)


def kontrollera(poster: list[dict]) -> list[str]:
    """Kontrollerar en kedja (från databasen eller en export). Poster med data=None
    kontrolleras bara via innehållshashen."""
    problem = []
    foregaende = GENESIS
    for i, p in enumerate(poster, start=1):
        if p["nr"] != i:
            problem.append(f"händelse {p['nr']}: väntade nr {i}")
        if p["foregaende"] != foregaende:
            problem.append(f"händelse {p['nr']}: pekar inte på föregående händelse")
        if p.get("data") is not None and innehallshash(p["data"]) != p["innehall"]:
            problem.append(f"händelse {p['nr']}: innehållet stämmer inte med innehållshashen")
        if posthash(p["nr"], p["tid"], p["typ"], p["foregaende"], p["innehall"]) != p["hash"]:
            problem.append(f"händelse {p['nr']}: hashen stämmer inte")
        foregaende = p["hash"]
    return problem
