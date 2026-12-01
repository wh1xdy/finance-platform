"""Inställningar via miljövariabler (LABBET_*). Inga hemligheter i koden."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _hem() -> Path:
    if v := os.environ.get("LABBET_HOME"):
        return Path(v).expanduser()
    return Path("~/.local/share/portfoljlabbet").expanduser()


@dataclass(frozen=True)
class Konfig:
    hem: Path
    tsa: tuple[str, ...]
    kurskalla: str
    bas_url: str
    saker_cookie: bool

    @property
    def databas(self) -> Path:
        return self.hem / "labbet.sqlite"

    @property
    def arkiv(self) -> Path:
        return self.hem / "arkiv"

    @property
    def stamplar(self) -> Path:
        return self.hem / "stamplar"

    def skapa_kataloger(self) -> None:
        for k in (self.hem, self.arkiv, self.stamplar):
            k.mkdir(parents=True, exist_ok=True)
            os.chmod(k, 0o700)


def konfig() -> Konfig:
    tsa = os.environ.get("LABBET_TSA", "http://timestamp.digicert.com http://timestamp.sectigo.com")
    return Konfig(
        hem=_hem(),
        tsa=tuple(tsa.split()),
        kurskalla=os.environ.get("LABBET_KURSKALLA", "yahoo"),
        bas_url=os.environ.get("LABBET_BAS_URL", "http://localhost:8080").rstrip("/"),
        saker_cookie=os.environ.get("LABBET_SAKER_COOKIE", "ja") != "nej",
    )
