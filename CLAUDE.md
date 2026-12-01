# Portföljlabbet – projektinstruktioner

Papperstradingliga för Alex och några kompisar (alla minderåriga). Svara på svenska.
Ge färdiga kommandon, aldrig `#`-kommentarer på rader att klistra in (zsh utan interactivecomments).

## Principer (ändras bara om Alex säger det)
- **Simulator för ekonomi och utbildning**, inte spel om pengar: inga ord som "satsa", "vinst", "jackpot"
  i gränssnittet. Inga riktiga pengar.
- **Grundregeln:** en order fylls aldrig till ett pris som gick att känna till när den lades.
  Fyllning till stängningskurs; ordertid N minuter före stängning; extern RFC 3161-stämpel före handelns slut.
- **Operatören är spelare.** Ingen kod får låta operatören ändra parametrar, order, kassor eller
  innehav. Allt går via händelser; `fyllning` räknas alltid om av motorn.
- **Händelseformatet är heligt.** `kedja.kanonisk`, `innehallshash`, `posthash` och tolkningen av
  befintliga händelsetyper ändras aldrig under en pågående liga. Nya regler = nya parametrar
  med standardvärde som ger samma resultat för gamla ligor.
- **Minsta möjliga personuppgifter:** smeknamn + lösenordshash. Kedjan bär bara slumpade id:n.
- Inga externa resurser i webben (CSP `'self'`), inga spårningskakor.

## Utveckling
```
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/pytest -q
```
Tester styr klockan (`tid.satt_nu`) och använder en falsk kurskälla och TSA (`tests/conftest.py`).
Kör aldrig experiment mot serverns datakatalog.
