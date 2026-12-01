# Drift

Portföljlabbet kör på VM:en **Web** (Proxmox R630-0, VMID 501, Ubuntu 26.04, 10.40.0.19)
som användaren `wh1xdy`, med systemd-användartjänster (linger påslaget). Inga portar
öppnas inåt: Cloudflare-tunneln `web-r630` skickar `liga.wh1xdy.com` till
`http://localhost:8080`. Samma tunnel och Caddy betjänar `wh1xdy.com`; Portföljlabbet rör inte Caddy.

| Del | Plats |
|---|---|
| Kod | `~/portfoljlabbet` (klon av detta repo) |
| Data (databas, arkiv, stämplar) | `~/.local/share/portfoljlabbet` (0700) |
| Inställningar | `~/.config/portfoljlabbet.env` (se `portfoljlabbet.env`; värden med mellanslag inom citattecken) |
| Tjänster | `~/.config/systemd/user/labbet-webb.service`, `labbet-tick.service`, `labbet-tick.timer` (kopior i `anvandare/`) |
| Kommando | `~/.local/bin/labbet` läser inställningarna och kör `labbet` |

Krav på maskinen: Python 3.11+, `openssl`, synkad klocka (`timedatectl`) och **Node.js**
(öppnar förseglade order; utan Node väntar fyllningen tills det finns). Utgående HTTPS till
Yahoo, Nasdaq, DigiCert/Sectigo och api.drand.sh.

## Installera (utan root)

Ubuntu saknar `ensurepip` utan paketet `python3.x-venv`. Därför installeras beroendena från
wheels som laddas ner på en annan dator (`pip download --platform manylinux_2_28_x86_64
--python-version 3.14 --only-binary=:all: … editables pip`) och kopieras till `~/portfoljlabbet-hjul`:

```
python3 -m venv --without-pip ~/portfoljlabbet/.venv
~/portfoljlabbet/.venv/bin/python ~/portfoljlabbet-hjul/pip-*.whl/pip install --no-index --find-links ~/portfoljlabbet-hjul pip
~/portfoljlabbet/.venv/bin/pip install --no-index --find-links ~/portfoljlabbet-hjul -e ~/portfoljlabbet
systemctl --user enable --now labbet-webb.service labbet-tick.timer
```

## Uppdatera koden

```
git -C ~/portfoljlabbet pull --ff-only
systemctl --user restart labbet-webb.service
```

Sidfoten och `/halsa` visar vilken commit som körs. Ändra aldrig motorn under en pågående liga:
en ändrad regel ger andra omräkningar av gamla fyllningar, och `labbet verifiera` visar det som avvikelser.

## Loggar

```
journalctl --user -u labbet-tick -n 50
```

## Säkerhetskopia

Ta en ögonblicksbild av VM:en i Proxmox, eller kopiera `~/.local/share/portfoljlabbet`
när `labbet-tick` inte kör.
