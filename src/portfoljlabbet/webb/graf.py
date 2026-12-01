"""Linjediagram som SVG, ritade på servern.

CSP tillåter inga inline-stilar, så allt utseende kommer från klasser i
labbet.css. Linjerna skalas fritt (preserveAspectRatio="none") med
vector-effect="non-scaling-stroke"; axeletiketter är HTML på fasta höjder.
Datapunkterna ligger i data-attribut så att labbet.js kan visa värdet under
fingret, som i en mäklarapp.
"""

from __future__ import annotations

import json
from html import escape

from markupsafe import Markup

B, H = 1000, 300
NIVAER = 4  # stödlinjer: 0, 1/3, 2/3, 1 av höjden


def _skala(varden: list[float]) -> tuple[float, float]:
    lo, hi = min(varden), max(varden)
    if hi - lo < 1e-9:
        lo, hi = lo * 0.99 - 1e-6, hi * 1.01 + 1e-6
    marg = (hi - lo) * 0.08
    return lo - marg, hi + marg


def linje(serier: list[dict], format: str = "kr", ton: str | None = None, etikett: str = "Diagram",
          fmt=lambda v: f"{v:,.0f}".replace(",", " "), fmt_x=lambda d: d) -> Markup:
    """serier: [{"namn", "punkter": [(datum, värde)], "klass": "s0"}]. Alla serier delar x (datum)."""
    serier = [s for s in serier if len(s["punkter"]) >= 1]
    if not serier:
        return Markup('<div class="graf tom"><p>Ingen data än.</p></div>')
    datum = [d for d, _ in serier[0]["punkter"]]
    n = len(datum)
    lo, hi = _skala([v for s in serier for _, v in s["punkter"]])

    def x(i: int) -> float:
        return 0 if n == 1 else i * B / (n - 1)

    def y(v: float) -> float:
        return H - (v - lo) / (hi - lo) * H

    delar = []
    for k in range(NIVAER):
        yy = H * k / (NIVAER - 1)
        delar.append(f'<line class="g-stod" x1="0" x2="{B}" y1="{yy:.1f}" y2="{yy:.1f}" vector-effect="non-scaling-stroke"/>')
    for s in serier:
        pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, (_, v) in enumerate(s["punkter"]))
        if n == 1:
            pts = f"0,{y(s['punkter'][0][1]):.1f} {B},{y(s['punkter'][0][1]):.1f}"
        klass = escape(s.get("klass", "s0"))
        if len(serier) == 1:
            delar.append(f'<polygon class="g-yta {klass}" points="0,{H} {pts} {B},{H}"/>')
        delar.append(f'<polyline class="g-linje {klass}" points="{pts}" vector-effect="non-scaling-stroke"/>')
    data = {"datum": datum, "serier": [{"namn": s["namn"], "klass": s.get("klass", "s0"),
                                        "y": [round(v, 4) for _, v in s["punkter"]]} for s in serier],
            "lo": lo, "hi": hi, "format": format}
    etiketter = "".join(
        f'<span class="g-y g-y{k}">{escape(fmt(hi - (hi - lo) * k / (NIVAER - 1)))}</span>' for k in range(NIVAER))
    tonklass = f" ton-{escape(ton)}" if ton else ""
    return Markup(
        f'<figure class="graf{tonklass}" data-graf="{escape(json.dumps(data, ensure_ascii=False))}">'
        f'<div class="g-yta-wrap">{etiketter}'
        f'<svg viewBox="0 0 {B} {H}" preserveAspectRatio="none" role="img" aria-label="{escape(etikett)}">'
        f'{"".join(delar)}<line class="g-markor" x1="0" x2="0" y1="0" y2="{H}" vector-effect="non-scaling-stroke"/></svg>'
        f'</div><figcaption class="g-x"><span>{escape(fmt_x(datum[0]))}</span><span>{escape(fmt_x(datum[-1]))}</span></figcaption>'
        f'</figure>')
