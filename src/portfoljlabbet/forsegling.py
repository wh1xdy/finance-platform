"""Förseglade order: tidslåst kryptering mot drand quicknet (tlock).

Webbläsaren krypterar ordern så att den bara kan öppnas med drand-rundan som
publiceras direkt efter ordertiden. Ingen, inte heller den som driver servern,
kan läsa ordern innan dess, och ingen kan välja att låta bli att visa den
(öppningen kräver bara den publika rundan). Klartexten binder ordern till
användare, liga och order-id, så att en kopierad kryptotext blir ogiltig.

Servern öppnar med samma bundle som webbläsaren (tlock-js) i Node. Vem som
helst kan öppna kryptotexterna i en export på nytt och jämföra.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from portfoljlabbet import Fel

KEDJA = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"  # drand quicknet
GENESIS = 1692803367
PERIOD = 3
HAR = Path(__file__).parent
ORDER_ID = re.compile(r"^f_[0-9a-f]{16}$")


def runda_vid(t: datetime) -> int:
    return int((t.timestamp() - GENESIS) // PERIOD) + 1


def runda_for_ordertid(ordertid: datetime) -> int:
    """Första runda som publiceras efter ordertiden."""
    return runda_vid(ordertid) + 1


def rundans_tid(runda: int) -> float:
    return GENESIS + (runda - 1) * PERIOD


def rubrik(chiffer: str) -> tuple[int, str]:
    """Läs runda och kedja ur age-rubriken (stanza '-> tlock <runda> <kedja>')."""
    rader = [r for r in chiffer.strip().splitlines() if not r.startswith("-----")]
    try:
        binart = base64.b64decode("".join(rader), validate=True)
    except ValueError as e:
        raise Fel("Kryptotexten är inte giltig base64.") from e
    for rad in binart.split(b"\n")[:6]:
        if rad.startswith(b"-> tlock "):
            delar = rad.decode("ascii", "replace").split()
            if len(delar) >= 4 and delar[2].isdigit():
                return int(delar[2]), delar[3]
    raise Fel("Kryptotexten saknar tlock-rubrik.")


def node() -> str | None:
    return os.environ.get("LABBET_NODE") or shutil.which("node")


def oppna(chiffer: list[str]) -> list[dict]:
    """Öppnar kryptotexter via drand (nätverk). Returnerar [{'ok': bool, 'text'|'fel': str}]."""
    if not chiffer:
        return []
    n = node()
    if n is None:
        raise Fel("Node.js saknas; förseglade order kan inte öppnas (sätt LABBET_NODE).")
    r = subprocess.run([n, str(HAR / "oppna.mjs"), str(HAR / "webb" / "statiskt" / "tlock.min.js")],
                       input=json.dumps(chiffer), capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise Fel(f"Kunde inte öppna förseglade order: {r.stderr.strip()[-300:]}")
    return json.loads(r.stdout)


def tolka_klartext(text: str) -> dict:
    d = json.loads(text)
    if not isinstance(d, dict):
        raise ValueError("klartexten är inget objekt")
    return d
