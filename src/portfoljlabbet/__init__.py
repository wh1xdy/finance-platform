"""Portföljlabbet – simulator för aktieinvesteringar med påhittat kapital.

Inga riktiga pengar används. Allt som påverkar en portfölj är en händelse i en
hashkedjad logg, och portföljerna och topplistan går att räkna fram på nytt ur
loggen och de registrerade kurserna.
"""

__version__ = "0.1.0"


class Fel(Exception):
    """Fel som visas för användaren utan stackspår."""
