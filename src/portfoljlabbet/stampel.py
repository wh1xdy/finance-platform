"""Externa tidsstämplar (RFC 3161) på händelsekedjans huvud.

Bara kedjehuvudets SHA-256 (32 byte) skickas till tidsstämplingstjänsten.
Stämpeln bevisar att allt i kedjan fram till huvudet fanns vid TSA:s tidpunkt –
det är den som gör att operatören inte kan lägga in order i efterhand.
Kontrollera själv: openssl ts -verify -digest <hash> -in <fil>.tsr -CAfile <rotcertifikat>
"""

from __future__ import annotations

import secrets
import subprocess
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path

import httpx

from portfoljlabbet import Fel


@dataclass
class Stampelinfo:
    tid: str
    serienummer: int
    tsa_namn: str


def bygg_begaran(digest: bytes) -> tuple[bytes, int]:
    from asn1crypto import tsp

    nonce = secrets.randbits(63)
    req = tsp.TimeStampReq({
        "version": 1,
        "message_imprint": {"hash_algorithm": {"algorithm": "sha256"}, "hashed_message": digest},
        "nonce": nonce,
        "cert_req": True,
    })
    return req.dump(), nonce


def tolka_svar(der: bytes, digest: bytes, nonce: int | None = None) -> Stampelinfo:
    from asn1crypto import tsp

    try:
        svar = tsp.TimeStampResp.load(der)
        status = svar["status"]["status"].native
        if status not in ("granted", "granted_with_mods"):
            raise Fel(f"Tidsstämplingstjänsten nekade: {status}")
        signerat = svar["time_stamp_token"]["content"]
        info = signerat["encap_content_info"]["content"].parsed
    except Fel:
        raise
    except Exception as e:
        raise Fel(f"Kunde inte tolka tidsstämpeln: {e}") from e
    if info["message_imprint"]["hashed_message"].native != digest:
        raise Fel("Tidsstämpeln gäller en annan hash.")
    if nonce is not None and info["nonce"].native != nonce:
        raise Fel("Tidsstämpelns nonce stämmer inte.")
    namn = ""
    for cert in signerat["certificates"] or []:
        try:
            namn = cert.chosen.subject.human_friendly
            break
        except Exception:
            continue
    tid = info["gen_time"].native.astimezone(timezone.utc).isoformat(timespec="milliseconds")
    return Stampelinfo(tid, info["serial_number"].native, namn)


def hamta(url: str, hash_hex: str) -> tuple[bytes, Stampelinfo]:
    digest = bytes.fromhex(hash_hex)
    der, nonce = bygg_begaran(digest)
    try:
        r = httpx.post(url, content=der, headers={"Content-Type": "application/timestamp-query"}, timeout=20)
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise Fel(f"Kunde inte nå {url}: {e}") from e
    return r.content, tolka_svar(r.content, digest, nonce)


def ca_fil() -> str | None:
    try:
        katalog = subprocess.run(["openssl", "version", "-d"], capture_output=True, text=True).stdout
    except OSError:
        return None
    katalog = katalog.split('"')[1] if '"' in katalog else ""
    for k in (Path(katalog) / "cert.pem", Path("/etc/ssl/certs/ca-certificates.crt"), Path("/etc/ssl/cert.pem")):
        if k.exists():
            return str(k)
    return None


def kontrollera_openssl(fil: Path, hash_hex: str) -> str:
    ca = ca_fil()
    if ca is None:
        return "hittar inga rotcertifikat för openssl"
    try:
        r = subprocess.run(["openssl", "ts", "-verify", "-digest", hash_hex, "-in", str(fil), "-CAfile", ca],
                           capture_output=True, text=True)
    except OSError as e:
        return f"openssl saknas ({e})"
    ut = (r.stdout + r.stderr).strip()
    return "OK" if r.returncode == 0 and "Verification: OK" in ut else ut[-300:]
