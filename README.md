# Stamboom-chatbot

Chatbot die vragen over de Belgische koninklijke familie beantwoordt. Relaties komen uit
een stamboomgraaf (Wikidata), niet uit het geheugen van het taalmodel.

## Starten

Nodig: [Docker Desktop](https://www.docker.com/products/docker-desktop/). Python lokaal installeren is niet nodig.

```bash
docker compose up          # bouwt de image de eerste keer en start alles
```

| Wat | Adres |
|---|---|
| Stamboom-MCP-server | http://localhost:8000/mcp |
| MCP Inspector (tools testen zonder taalmodel) | http://localhost:6274 |

In de Inspector: **Connect**, daarna tabblad **Tools** → `zoek_persoon` met bv. "Boudewijn",
de ID kopiëren en gebruiken in `ouders`, `kinderen`, `partner` of `broers_zussen`.
`vind_relatie` neemt twee ID's en zegt hoe die personen familie zijn (in beide richtingen).

## Handige commando's

```bash
docker compose run --rm stamboom pytest -v    # tests draaien
docker compose restart stamboom               # na een codewijziging in stamboom/server.py
docker compose build                          # na een wijziging in requirements.txt
docker compose down                           # alles stoppen

# data opnieuw ophalen en de graaf opnieuw bouwen (stap 1 en 2)
docker compose run --rm stamboom python stamboom/stap1_wikidata.py
docker compose run --rm stamboom python stamboom/stap2_graaf.py
```

## Mappen

- `data/`: personen.json (stap 1), stamboom.json (de graaf, stap 2), correcties.json
- `stamboom/`: ophalen uit Wikidata, graaf bouwen, MCP-server
- `tests/`: pytest-tests
