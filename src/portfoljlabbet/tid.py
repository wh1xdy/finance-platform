"""Tid. All lagrad tid är UTC; börstider räknas i Europe/Stockholm."""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

STOCKHOLM = ZoneInfo("Europe/Stockholm")

# Tester sätter denna för att styra klockan.
_fast: datetime | None = None


def nu() -> datetime:
    return _fast if _fast is not None else datetime.now(timezone.utc)


def satt_nu(t: datetime | None) -> None:
    global _fast
    _fast = t


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def fran_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)


def idag_stockholm() -> date:
    return nu().astimezone(STOCKHOLM).date()


def lokal(t: datetime) -> str:
    return t.astimezone(STOCKHOLM).strftime("%Y-%m-%d %H:%M")
