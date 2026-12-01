# Product

## Register

product

## Users

Fyra tonåringar (Alex och kompisar, alla minderåriga) som tävlar i en liga med påhittat kapital.
Två sorters användare:
- **Diskretionära handlare** som väljer aktier med magkänsla och bolagsanalys. De är vana vid
  Avanzas app och förväntar sig samma snabbhet: söka aktie, se graf och nyckeltal, köpa på några sekunder.
- **Kvantspelare** (Alex) som handlar via API från egna skript och använder webben för att följa
  ställningen och granska.

Sammanhang: mobilen på kvällen, på bussen eller i sängen, och vid datorn strax före ordertiden 17:15.

## Product Purpose

En simulator för att öva på investeringar, där topplistan mäter riskjusterad avkastning (Sharpe).
Varje order och värdering går att granska, och order är förseglade tills ordertiden gått ut.
Lyckat = kompisen som är van vid Avanza tycker att det är lika smidigt, och alla litar på ställningen.

## Brand Personality

Skarp, lugn, nördig. Siffrorna i centrum, inga krusiduller. Tonen är saklig och kunnig, aldrig hetsig.
Det är en simulator för ekonomi och utbildning, inte spel om pengar: inga ord som "satsa", "vinst",
"jackpot", inga konfetti-belöningar för affärer.

## Anti-references

- Spelappar och kasinoestetik: neonfärger, blinkande vinster, konfetti, "streaks".
- Robinhood-gamification: belöningsanimationer när man köper.
- Generiska SaaS-dashboards med stora siffror, små etiketter och gradientaccenter.
- Krångliga mäklarterminaler med tio paneler (Nordnets proffsläge): för tätt för mobilen.

## Design Principles

1. **Avanza-förtrogenhet.** Följ de mönster en van mäklarappanvändare redan kan (innehavslista,
   aktiesida med graf och köp/sälj, nyckeltal). Lånad förtrogenhet slår originalitet.
2. **Siffrorna först.** Värde, förändring och risk ska kunna läsas på en sekund. Tabulära siffror,
   tydlig plus/minus-färg, inget som konkurrerar med datan.
3. **Ärlighet om tid.** Allt fylls till stängningskurs. Gränssnittet ska alltid visa när nästa
   ordertid stänger och att priset är en uppskattning tills dess.
4. **Förtroende syns.** Förseglade order, kvitton och granskning ska kännas som en kvalitet, inte som
   en krånglig extra funktion.
5. **Lugn tävling.** Topplistan ska engagera utan att hetsa: riskjusterat, inte vem som chansade mest.

## Accessibility & Inclusion

WCAG 2.2 AA. Plus/minus visas alltid med tecken (+/−) och inte bara färg (färgblindhet).
Respektera `prefers-reduced-motion` och `prefers-color-scheme`. Fungerar med en hand på en
375 px bred skärm; tryckytor minst 44 px.
