# Sharpe

Namnet kommer från Sharpekvoten, som topplistan rangordnar efter.

En öppen simulator för att öva på aktieinvesteringar med påhittat kapital. Vänner
tävlar i ligor med riktiga stängningskurser från Stockholmsbörsen, Oslo Børs och
de amerikanska börserna (S&P 500 och Nasdaq-100). Topplistan mäter riskjusterad
avkastning (Sharpe), och varje order och värdering går att granska i efterhand,
även när den som driver sajten själv är med och spelar.

En liga kan ha en slutdag eller vara öppen: då pågår den tills vidare, nya
deltagare kan gå med när som helst och topplistan kan visas för den senaste
månaden eller tre månaderna. Med parametern `overforingar` kan deltagarna skicka
pengar till varandra; de följer samma ordertid som order och avkastningen räknas
tidsviktat, så en överföring ändrar värdet men inte någons avkastning eller Sharpe.

Utöver topplistan visar sajten varifrån avkastningen kommit (resultat per sektor)
och vem som har den mest hållbara portföljen: minst andel av aktieinnehavet i
fossil energi, tobak och spel, i snitt över tiden. Sektor och bransch kommer från
Yahoo; måttet är grovt och inget ESG-betyg.

Inga riktiga pengar används och ingenting kan vinnas eller förloras.

## Grundregeln

**En order fylls aldrig till ett pris som gick att känna till när ordern lades.**

- Alla order fylls till dagens stängningskurs. Ordertiden stänger 15 minuter före
  börsens stängning. Order som kommer senare fylls nästa handelsdag. Webben och
  API:et följer samma regel, så det finns ingen fördel i att vara snabb.
- När ordertiden stänger skickas kedjans huvud till en extern tidsstämplingstjänst
  (RFC 3161). Bara order som fanns i kedjan före stämpeln fylls. Kommer stämpeln
  efter handelns slut, eller visar kursdatan avslut före stämpeln (t.ex. en halvdag
  som kalendern missat), fylls ingenting den dagen och ordrarna väntar.
- En makulering som loggats efter stängningen gäller först efter fyllningen.

## Förseglade order

Order från webben krypteras i webbläsaren med tidslåst kryptering (tlock) mot
drand quicknet, till rundan direkt efter ordertiden. Servern får bara
kryptotexten. Ingen, inte heller den som driver sajten, kan läsa en order före
ordertiden, och ingen kan låta bli att visa en order när stängningskursen gått
emot (öppningen kräver bara drands publika runda). Klartexten binder ordern till
användare, liga och order-id, så att en kopierad kryptotext blir ogiltig.

Servern öppnar ordrarna efter ordertiden med samma bundle i Node.js och loggar
innehållet (`order_oppnad`). `labbet verifiera-export … --tlock` öppnar dem på
nytt och jämför. Bundlen byggs reproducerbart ur `verktyg/tlock/` (`npm ci && npm run bygg`).
Bottar kan skicka öppna order via API:et (`/order`) eller förseglade (`/forseglade`).

## Förtroendemodellen

| Hot | Skydd |
|---|---|
| Operatören ändrar en order eller en fyllning i efterhand | Hashkedjad logg; spelarna har kvitton med orderns hash; SQLite-triggers stoppar ändringar |
| Operatören lägger in en order efter att ha sett stängningskursen | Ordern hamnar efter den stämplade stängningen i kedjan och fylls inte |
| Operatören påstår ett fördelaktigt fyllningspris | `fyllning` är bara ett påstående; motorn räknar alltid om ur reglerna, och omräkningen gäller |
| Operatören ändrar kostnaderna för att gynna sin bot | Parametrarna låses i `liga_skapad`; det finns ingen funktion för att ändra dem; varje deltagare godkänner deras hash |
| Operatören tar över ett konto | Återställning av lösenord loggas synligt för ligan |
| Någon kopierar en annans order innan de fylls | Webbens order är tidslåst krypterade (drand); exporten visar andras order bara som hashar tills deras eget tillfälle fyllts |
| Operatören påstår fel innehåll i en förseglad order | Kryptotexten ligger i kedjan; `--tlock` öppnar den på nytt och jämför |
| Kursdatan manipuleras | Källans råa svar arkiveras med SHA-256 i händelsen; vem som helst kan jämföra med källan |

Kontrollera själv:

```
pip install git+https://github.com/wh1xdy/finance-platform
labbet verifiera-export export.json --kvitton kvitton.json --openssl
```

## Kostnadsmodellen

Courtage och slippage är ligaparametrar som låses när ligan skapas. Standard:

- **Courtage** 0,05 % utan minimiavgift.
- **Slippage** halva en modellerad spread, ur aktiens medianomsättning de 20
  senaste handelsdagarna *före* fyllningsdagen (känd i förväg, samma för alla):

  | Omsättning per dag | Spread | Slippage |
  |---|---|---|
  | ≥ 500 MSEK | 0,05 % | 0,025 % |
  | ≥ 100 MSEK | 0,08 % | 0,04 % |
  | ≥ 25 MSEK | 0,14 % | 0,07 % |
  | ≥ 5 MSEK | 0,25 % | 0,125 % |
  | lägre | 0,50 % | 0,25 % |

  Nivåerna kommer från Nasdaqs köp- och säljkurser för Large och Mid Cap
  (2026-12-01, median per omsättningsgrupp).

Varför inte noll? Med nollkostnad och fyllning till stängningskurs blir bid-ask
bounce en falsk edge: mean reversion på stängningskurser ser fantastisk ut på
ren mätfelseffekt. Simulatorn ska belöna riktiga edges.

## Topplistan

Sharpe = medel(r − r_f) / std(r − r_f) · √252 på dagliga värden vid stängning, där
r_f är ligans riskfria ränta (samma som räntan på kassan, så att bara kassa ger
Sharpe 0). Dessutom Sortino, volatilitet, största nedgång och investeringsgrad. Den
som i snitt haft mindre än `min_investeringsgrad` investerat rankas efter de andra.
De första 20 handelsdagarna är listan preliminär.

## Arkitektur

Python, FastAPI, SQLite och serverrenderad HTML utan byggsteg och utan externa resurser.

- `kedja.py` – hashkedjad händelselogg (`innehall = sha256(data)`, `hash = sha256(nr, tid, typ, foregaende, innehall)`).
- `motor.py` – ren omräkning av ligorna ur händelserna; samma kod live och vid granskning.
- `kalender.py` – Nasdaq Stockholms handelsdagar, halvdagar och ordertider.
- `kurser/` – utbytbara kurskällor (`yahoo.py` nu; en betald källa är en ny klass med samma `hamta`).
- `tjanst.py` – allt som skriver till kedjan, plus `tick` (stäng ordertid, hämta kurser, fyll, stämpla).
- `granskning.py` – export, kontroll av export och kvitton, full verifiering.
- `statistik.py` – Sharpe, Sortino, volatilitet, största nedgång.
- `webb/` – mobilgränssnitt och API (`/api/v1`, beskrivning på `/api`).
- `forsegling.py`, `oppna.mjs`, `webb/statiskt/tlock.min.js` – förseglade order (tlock-js 0.9.0).
- `klient/` – Python-klient med ombalansering mot målvikter.

Händelsetyper: `liga_skapad`, `medlem`, `order`, `order_forseglad`, `order_oppnad`, `order_makulerad`, `ordertid_stangd`,
`tidsstampel`, `kurser`, `fyllning`, `losenord_aterstallning`.

## Personuppgifter

Smeknamn och lösenordshash (argon2), inget annat. Kedjan känner bara slumpade id:n,
så ett konto kan tas bort utan att kedjan bryts. Inga spårningskakor, inga externa
skript, inga IP-loggar i applikationen.

## Utveckling

```
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/pytest -q
```

Lokalt: `LABBET_HOME=/tmp/labbet LABBET_SAKER_COOKIE=nej LABBET_TSA= .venv/bin/labbet webb`

Drift: se [deploy/README.md](deploy/README.md).

## Datakällor

Kurser från Yahoo Finance (inofficiellt, utan garantier). Aktielistan från Nasdaq
Nordic. Tidsstämplar från DigiCert, med Sectigo som reserv. Tidslås från drand (League of Entropy).

Tredjepartskod: `tlock.min.js` innehåller tlock-js, drand-client, @noble/curves, @noble/hashes,
@stablelib och buffer (MIT/Apache-2.0).
