# Drift: Debian-VM på Proxmox bakom Cloudflare Tunnel

Inga portar öppnas inåt. `cloudflared` på VM:en ringer ut till Cloudflare, som
skickar trafiken för `liga.wh1xdy.com` vidare till `127.0.0.1:8080`.

## 1. VM

Debian 13, 1 vCPU, 1 GB RAM och 10 GB disk räcker. Egen VM, inte Diarium-VM:en.
Den behöver bara utgående trafik (HTTPS till Cloudflare, Yahoo, Nasdaq och
tidsstämplingstjänsterna, samt NTP). Rätt klocka är viktigt: ordertiden stängs
efter VM:ens klocka, så kontrollera tidssynken med `timedatectl` (ska visa
`System clock synchronized: yes`).

```
sudo apt update && sudo apt install -y git python3-venv openssl nodejs
sudo useradd --system --home /var/lib/portfoljlabbet --create-home --shell /usr/sbin/nologin labbet
sudo chmod 700 /var/lib/portfoljlabbet
sudo git clone https://github.com/wh1xdy/finance-platform /opt/portfoljlabbet
sudo python3 -m venv /opt/portfoljlabbet/.venv
sudo /opt/portfoljlabbet/.venv/bin/pip install -e /opt/portfoljlabbet
sudo cp /opt/portfoljlabbet/deploy/portfoljlabbet.env /etc/portfoljlabbet.env
sudo cp /opt/portfoljlabbet/deploy/labbet-*.service /opt/portfoljlabbet/deploy/labbet-tick.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now labbet-webb.service labbet-tick.timer
```

## 2. Cloudflare Tunnel

I Cloudflares instrumentpanel: Zero Trust → Networks → Tunnels → Create a tunnel
(Cloudflared), namn `liga`. Kopiera installationskommandot för Debian som visas
(det innehåller tunnelns token) och kör det på VM:en. Lägg sedan till en Public
Hostname: `liga.wh1xdy.com` → `HTTP` → `localhost:8080`. DNS-posten skapas automatiskt.

Rekommenderat i Cloudflare för domänen: SSL/TLS-läge Full, "Always Use HTTPS" på.

## 3. Konton och första ligan

```
sudo -u labbet env $(cat /etc/portfoljlabbet.env | xargs) /opt/portfoljlabbet/.venv/bin/labbet skapa-admin Alex
sudo -u labbet env $(cat /etc/portfoljlabbet.env | xargs) /opt/portfoljlabbet/.venv/bin/labbet liga skapa /opt/portfoljlabbet/ligor/vinterligan.toml
sudo -u labbet env $(cat /etc/portfoljlabbet.env | xargs) /opt/portfoljlabbet/.venv/bin/labbet liga inbjudan <liga-id> --antal 4
```

## 4. Uppdatera koden

```
sudo git -C /opt/portfoljlabbet pull --ff-only
sudo /opt/portfoljlabbet/.venv/bin/pip install -e /opt/portfoljlabbet
sudo systemctl restart labbet-webb.service
```

Sidfoten visar vilken commit som körs. Ändra aldrig motorn under en pågående liga:
en ändrad regel ger andra omräkningar av gamla fyllningar, och `labbet verifiera`
visar det som avvikelser.

## 5. Säkerhetskopia

Allt finns i `/var/lib/portfoljlabbet` (databas, arkiv, stämplar). Ta en
ögonblicksbild av VM:en i Proxmox, eller kopiera katalogen när `labbet-tick` inte kör.
