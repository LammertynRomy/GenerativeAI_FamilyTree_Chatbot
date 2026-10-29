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
| Verhalen-MCP-server (Wikipedia en RAG) | http://localhost:8001/mcp |
| MCP Inspector (tools testen zonder taalmodel) | http://localhost:6274 |
| Postgres met pgvector (gebruiker/wachtwoord/database: `stamboom`) | localhost:5432 |

In de Inspector: zet `stamboom` aan, daarna tabblad **Tools** → `zoek_persoon` met bv. "Boudewijn",
de ID kopiëren en gebruiken in `ouders`, `kinderen`, `partner` of `broers_zussen`.
`vind_relatie` neemt twee ID's en zegt hoe die personen familie zijn (in beide richtingen).

De Inspector toont beide servers (uit `inspector/servers.json`): zet met de schakelaar
de server aan die je wilt testen, `stamboom` of `verhalen`.
`zoek_in_verhalen` zoekt in de database (optioneel enkel over één persoon), `zoek_artikel`
zoekt live titels op Wikipedia en `lees_artikel` geeft de inleiding of één sectie van een artikel.
De database moet daarvoor gevuld zijn (zie stap 5 hieronder).

## Handige commando's

```bash
docker compose run --rm stamboom pytest -v    # tests draaien
docker compose restart stamboom verhalen      # na een codewijziging in een server
docker compose build                          # na een wijziging in requirements.txt
docker compose down                           # alles stoppen

# data opnieuw ophalen en de graaf opnieuw bouwen (stap 1 en 2)
docker compose run --rm stamboom python stamboom/stap1_wikidata.py
docker compose run --rm stamboom python stamboom/stap2_graaf.py
```

## Postgres en RAG (stap 5)

```bash
docker compose up -d                                                   # start ook Postgres
docker compose run --rm stamboom python stamboom/naar_postgres.py      # 5a: stamboom.json -> personen, relaties
docker compose run --rm stamboom python verhalen/wikipedia_ophalen.py  # 5b: artikels -> data/wiki/ (één keer)
docker compose run --rm stamboom python verhalen/rag.py                # 5c: opknippen + embeddings -> stukken
docker compose run --rm stamboom python verhalen/rag.py "Waarom deed Leopold III troonsafstand?"
docker compose run --rm stamboom python verhalen/rag.py --test         # 10 testvragen (tests/rag_vragen.csv)

STAMBOOM_BRON=db docker compose up -d     # stamboomserver laadt de graaf uit Postgres i.p.v. JSON
docker compose down -v                    # alles stoppen én de database wissen
```

## Mappen

- `data/`: personen.json (stap 1), stamboom.json (de graaf, stap 2), correcties.json, wiki/ (stap 5)
- `db/`: schema.sql met de tabellen personen, relaties en stukken
- `stamboom/`: ophalen uit Wikidata, graaf bouwen, MCP-server, naar Postgres, personen op naam zoeken
- `verhalen/`: Wikipedia ophalen, opknippen, embeddings en hybride zoeken (RAG), MCP-server
- `tests/`: pytest-tests
