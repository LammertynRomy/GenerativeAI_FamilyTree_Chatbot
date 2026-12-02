# RoyalBot

RoyalBot is een chatbot die vragen over de Belgische koninklijke familie beantwoordt.
Relaties komen uit een stamboomgraaf (Wikidata), niet uit het geheugen van het taalmodel.

## Starten

Nodig: [Docker Desktop](https://www.docker.com/products/docker-desktop/). Python lokaal installeren is niet nodig.
Voor de agent en de demo ook een `.env`-bestand met de gegevens van Azure OpenAI en een
internetverbinding (zie stap 7). De MCP-servers, de database en de Inspector werken zonder.

```bash
docker compose up          # bouwt de image de eerste keer en start alles
```

| Wat | Adres |
|---|---|
| Stamboom-MCP-server | http://localhost:8000/mcp |
| Verhalen-MCP-server (Wikipedia en RAG) | http://localhost:8001/mcp |
| Wikidata-MCP-server (trouwdata, ambten, opvolging; via een externe MCP) | http://localhost:8002/mcp |
| Streamlit-demo (chat en stamboom, stap 9) | http://localhost:8501 |
| Beelden-MCP-server (portretten en illustraties, diffusiemodel) | http://localhost:8003/mcp |
| MCP Inspector (tools testen zonder taalmodel) | http://localhost:6274 |
| Postgres met pgvector (gebruiker/wachtwoord/database: `stamboom`) | localhost:5432 |

In de Inspector: zet `stamboom` aan, daarna tabblad **Tools** → `zoek_persoon` met bv. "Boudewijn",
de ID kopiëren en gebruiken in `ouders`, `kinderen`, `partner` of `broers_zussen`.
`vind_relatie` neemt twee ID's en zegt hoe die personen familie zijn (in beide richtingen).

De Inspector toont beide servers (uit `inspector/servers.json`): zet met de schakelaar
de server aan die je wilt testen, `stamboom`, `verhalen`, `wikidata` of `beelden`.
`zoek_in_verhalen` zoekt in de database (optioneel enkel over één persoon) en `lees_artikel`
geeft de inleiding of één sectie van een gevonden artikel. Beide gebruiken enkel de artikels in
`data/wiki/` (de eigen bronnen). Staat het antwoord daar niet in, dan zoekt `zoek_op_wikipedia`
live op Wikipedia: het artikel over de persoon in het Nederlands, Engels en Frans (via Wikidata),
of zonder persoon de zoekresultaten voor een kort onderwerp. Taal per taal, in die volgorde: past
een stuk goed, dan stopt het. Enkel Wikipedia, geen andere websites; het antwoord vermeldt dat
het "live van Wikipedia" komt, met de link. Uitzetten (bv. voor een herhaalbare evaluatie):
`VERHALEN_INTERNET=uit docker compose up`. Een onderwerp dat vaak gevraagd wordt, voeg je beter
toe aan `GEBEURTENISSEN` in `verhalen/wikipedia_ophalen.py` (stap 5b en 5c opnieuw).

Woorden in de vraag en in de tekst verschillen soms ("gestudeerd" tegenover "middelbaar
onderwijs"). Het zoeken op betekenis vond het stuk over de scholen van prins Laurent daardoor
niet. Daarom geeft het model een zoekvraag met synoniemen door ("... studies, opleiding, school,
onderwijs, universiteit"): dan staat dat stuk bovenaan.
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
docker compose run --rm stamboom python verhalen/rag.py --test         # 20 testvragen (tests/rag_vragen.csv), met en zonder reranker

STAMBOOM_BRON=db docker compose up -d     # stamboomserver laadt de graaf uit Postgres i.p.v. JSON
RERANKER=uit docker compose up -d         # zoeken zonder reranker (sneller, minder geheugen)
docker compose down -v                    # alles stoppen én de database wissen
```

### Reranker

Na het hybride zoeken herrangschikt een cross-encoder (`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`)
de kandidaten: hij leest vraag en stuk samen en geeft een score van 0 tot 1. Eerst 10 kandidaten
(~0,5 s); is het beste stuk onzeker (score < 0,8), dan telkens 10 extra, tot 30. De eerste start
downloadt het model (~0,5 GB, in `.cache/`).

| Reranker (20 testvragen, 10 kandidaten) | Juiste stuk in de top 4 | Tijd per zoekvraag |
|---|---|---|
| geen | 18/20 | ~0,1 s |
| `BAAI/bge-reranker-v2-m3` (eerst gebruikt) | 20/20 | 5,6 s |
| `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` (nu) | 19/20 | 0,5 s |

De grote reranker was de traagste stap van heel RoyalBot. Terug naar de grote:
`RERANKER=BAAI/bge-reranker-v2-m3 docker compose up` (de drempel past zich aan).

## Agent (stap 7)

Het taalmodel is `gpt-4.1-mini` op Azure OpenAI. Nodig: een deployment van dat model in
Azure AI Foundry en een `.env`-bestand met de gegevens ervan:

```bash
cp .env.example .env      # en vul endpoint, sleutel en deploymentnaam in (zie de uitleg in het bestand)
```

`.env` staat in `.gitignore` en `.dockerignore`: de sleutel komt nooit op GitHub of in de image.

```bash
docker compose up -d                  # MCP-servers en database
docker compose run --rm agent         # chatten in de terminal ('stop' om te stoppen)
docker compose run --rm agent python agent/agent.py "Hoe is Filip familie van Boudewijn?"
AZURE_OPENAI_DEPLOYMENT=andere-deployment docker compose run --rm agent   # met een andere deployment
```

Eerder draaide de agent met een lokaal model via Ollama (`qwen3:8b`): 7 tot 33 s per vraag.
Daarom nu een cloudmodel: snel, sterk in toolaanroepen en goedkoop.

`qwen3:8b` tegenover `gpt-4.1-mini` op alle vragen uit `tests/vragen.csv` (zelfde prompt en tools):

| | `qwen3:8b` (lokaal) | `gpt-4.1-mini` (Azure) |
|---|---|---|
| Juist beantwoord | 63/75 | 73/76 |
| Fout feit in het antwoord | 2 ("vrouw van Albert I" → zijn moeder; "zoon die koning werd na Boudewijn" → Boudewijn) | 0 |
| Geweigerd of niet gevonden | 4 (3 verhaalvragen zonder tools, volledige doopnaam) | 2 (Fabiola's land, volledige doopnaam) |
| Onnodige terugvraag | 3 | 1 ("prinses Elisabeth") |
| Tijd per vraag | 7 tot 33 s | gem. 3,0 s (mediaan 2,3 s, max 10,8 s) |

Kanttekening: de meting met `qwen3:8b` gebeurde vóór de verbeterde naamzoeker; 3 van zijn
fouten (Henri van Luxemburg, prins Boudewijn (1869), Albert I en Leopold II) zijn sindsdien in de
tools opgelost. Ook zonder die 3 blijft `gpt-4.1-mini` beter: geen verzonnen feiten en
"de zoon van Leopold III die koning werd na Boudewijn" lukt nu (`kinderen` + `koningen`).
Blijft open: de volledige doopnaam (Wikidata-aliassen) en "Uit welk land kwam Fabiola?" (het
model zocht niet in de verhalen; de namencontrole hield "Spanje" daarom terecht tegen).

Modelkeuze met lokale modellen (17 testvragen, zelfde prompt en tools), vóór de overstap naar Azure:
- `qwen2.5:7b`: toolaanroepen mislukken soms (tekst in plaats van een aanroep), haalt "schoonzus" en "schoonbroer" door elkaar.
- `granite4:3b`: roept de tools netjes aan, maar verzint er feiten bij.
- `qwen3:8b`: alle toolaanroepen correct, geen verzonnen feiten, maar traag.

### Namencontrole
Na elk antwoord kijkt de agent na of elke naam en elk jaartal in het antwoord ook in de vraag
of in een toolresultaat staat. Zo niet, dan krijgt het model één nieuwe poging met die
feedback; lukt dat ook niet, dan zegt de agent dat hij het niet weet. Dit vangt verzonnen
personen en jaartallen op, ook bij vraagsoorten waar we niet aan dachten (bv. de verzonnen
kinderen bij "had Leopold I kinderen met Louise Marie"). Niet opgevangen: een echte naam in
een verkeerde rol. Gemeten op de vragen uit `tests/vragen.csv`: met `qwen3:8b` (64 vragen)
2 keer een nieuwe poging, geen terecht antwoord geweigerd; met `gpt-4.1-mini` (76 vragen) 1 keer
(Fabiola, "Spanje" stond niet in de toolresultaten), ook geen terecht antwoord geweigerd.

## Externe MCP: Wikidata (trouwdata, ambten en opvolging)

De stamboom kent geen trouwdata en geen opvolging. Die haalt de server `wikidata/server.py`
live op bij een **externe MCP-server**: de officiële
[Wikidata-MCP van Wikimedia Deutschland](https://www.wikidata.org/wiki/Wikidata:MCP)
(`https://wd-mcp.wmcloud.org/mcp/`, geen login nodig).

```
agent ──► wikidata-MCP (eigen server, 4 tools) ──► Wikidata-MCP van Wikimedia (extern)
```

- `partners(persoon)`: met wie, wanneer en waar, in volgorde van trouwdatum, tot wanneer
  en door wiens overlijden. Lost "wie was de eerste vrouw van Leopold I?" op.
- `ambten(persoon)`: Koning der Belgen, Hertog van Brabant ... met begin, einde, voorganger en
  opvolger. Lost "wie werd koning na Boudewijn?" op.
- `koningen()`: de rij koningen der Belgen met begin en einde (één vaste SPARQL-vraag via de
  externe tool `execute_sparql`). Voor "wie was de eerste koning?".
- `opleiding_en_beroep(persoon)`: scholen, studies, diploma's (P69) en beroepen (P106). Voor
  "wat heeft X gestudeerd?"; de agent zoekt tegelijk in de verhalen voor meer uitleg.

De agent krijgt de tool `partner` van de stamboomserver niet meer (`VERBORGEN` in
`agent/agent.py`): `partners` geeft dezelfde personen (allebei Wikidata P26, voor alle 312
personen gelijk) plus de juiste volgorde. `partner` sorteert op geboortejaar, en dat gaf soms een
fout antwoord op "de eerste man van X" (bv. Sybille de Selys Longchamps). In de Inspector en de
tests blijft `partner` bestaan. De wikidata-tool heette eerst `huwelijken`, maar dan koos het
model (`qwen3:8b`) bij "de man van Mathilde" vaak `ouders`; met de naam `partners` ging het telkens goed.
Ook `gpt-4.1-mini` kiest bij alle partnervragen uit `tests/vragen.csv` de tool `partners`.

Waarom niet de agent rechtstreeks met de externe server verbinden? Die heeft algemene tools
(`search_items`, `execute_sparql` ...): het model moet dan zelf Wikidata-ID's, P-codes en SPARQL
kiezen, en dat is foutgevoelig (zeker voor een klein model) en moeilijk te testen. Onze server stelt vaste vragen
(`get_statement_values` voor P26, P39 en P97, en één vaste SPARQL-vraag) met de ID's uit de stamboom en geeft een
kant-en-klare zin terug. Enkel personen uit de stamboom kunnen opgevraagd worden.

Elk antwoord van de externe server wordt bewaard in `data/wikidata_cache.json`. De server kijkt
eerst in die cache (meteen klaar) en vraagt enkel wat er niet in staat live op (1 tot 3 s per
aanroep); de bron vermeldt "uit de cache" of "live opgevraagd". Zo werkt het ook zonder internet.
Nieuwere gegevens van Wikidata komen in de cache met `--cache-vullen` (zie hieronder).
Weet Wikidata iets niet (bv. geen huwelijk), dan staat er een lege tekst in de cache: ook dat
is een antwoord, zodat de server offline "geen huwelijk" kan zeggen in plaats van een fout.
`opgehaald` is de datum waarop een tekst laatst veranderd is: blijft het antwoord van Wikidata
hetzelfde, dan blijft het bestand onaangeroerd (geen ruis in Git).

```bash
docker compose run --rm wikidata python wikidata/server.py --cache-vullen   # cache bijwerken met Wikidata (~5 min)
WIKIDATA_MODUS=cache docker compose up        # nooit naar internet, enkel de cache (herhaalbare evaluatie)
```

## Beelden met een diffusiemodel

De server `beelden/server.py` (http://localhost:8003/mcp) maakt beelden met het diffusiemodel
**FLUX.1 Kontext [pro]** op Azure AI Foundry. RoyalBot verzint niets, ook geen gezichten: elk beeld
vertrekt van een bron.

```
agent ──► beelden-MCP (2 tools)
            ├─ portret(persoon, stijl):        echt portret uit Wikidata (P18, Wikimedia Commons)
            │                                   → FLUX past enkel de stijl aan (image-to-image)
            └─ illustratie(gebeurtenis, stijl): zoek_in_verhalen op de verhalen-server (RAG)
                                                → gpt-4.1-mini maakt er een beeldprompt van
                                                → FLUX maakt het beeld (text-to-image)
```

- Voorbeelden: "Maak een portret van Boudewijn als strip", "Toon het ongeval van koningin Astrid als aquarel".
- **Enkel artistieke stijlen** (olieverfschilderij, aquarel, potloodtekening, houtskooltekening, strip,
  pop-art, art nouveau, glas-in-lood, postzegel, Japanse houtsnede, mozaïek, kinderboek), nooit
  fotorealistisch: zo kan er ook van wie nog leeft geen "echte foto" (deepfake) gemaakt worden.
- Elk beeld krijgt in de app een **label** ("AI-illustratie ..., geen echte foto") en de **bron**
  (het echte portret of de Wikipedia-artikels).
- Geen portret in Wikidata, of niets in de verhalen over de gebeurtenis: dan geen beeld.
- **Groepsportret** (`groepsportret(personen, stijl, fotos)`): 2 tot 6 personen samen op één beeld,
  bv. "Maak een portret van Filip en Mathilde samen als aquarel". Elk gezicht komt van het echte
  portret. Met **FLUX.2 [pro]** (meerdere referentiebeelden, `AZURE_BEELD2_DEPLOYMENT` in `.env`);
  zonder FLUX.2 zet onze code de portretten naast elkaar in een collage en stileert FLUX.1 Kontext
  die. Eén persoon blijft altijd FLUX.1 Kontext. Het label zegt "deze personen stonden nooit zo samen
  op een foto".
- **Meerdere foto's**: staan er in Wikidata meerdere portretten (bv. Albert II: 1993 en 2010), dan vraagt
  RoyalBot eerst welke ("de foto uit 1993 of de foto uit 2010?"), met de echte foto's klein eronder.
  Zonder jaartal in Wikidata heet een foto naar zijn bestandsnaam. Het antwoord ("die uit 2010", "de
  tweede") wordt een nieuwe aanroep `portret(persoon, stijl, foto="2010")`.
- **Cache**: elk beeld komt in `data/beelden/` (niet in Git). Dezelfde vraag (persoon of gebeurtenis
  + stijl) kost dus maar één keer geld (~$0,04 per beeld).
- De beelden-server is zelf een client van de verhalen-server en gebruikt de code van de
  wikidata-server (zelfde externe Wikidata-MCP en cache) voor het echte portret.

Het model deployen (één keer):
1. Azure AI Foundry → het project van gpt-4.1-mini → *Model catalog* → **FLUX.1-Kontext-pro** →
   *Deploy* (Global Standard). Nodig: een abonnement met betaalmethode.
2. Vul in `.env` in: `AZURE_BEELD_ENDPOINT` (bv. `https://<naam>.services.ai.azure.com`),
   `AZURE_BEELD_API_KEY` en `AZURE_BEELD_DEPLOYMENT` (zie `.env.example`).
3. `docker compose up -d beelden` en test in de Inspector: `portret` met "Leopold I" en "aquarel".

Zonder die gegevens werkt RoyalBot gewoon; enkel beelden maken lukt dan niet (de agent zegt dat).

De server spreekt FLUX aan via de route van Black Forest Labs op Azure
(`/providers/blackforestlabs/v1/flux-kontext-pro`), met het startbeeld als base64 in `input_image`.
De OpenAI-route (`/openai/v1/images/edits`) weigert Kontext: "Model not supported with Responses API".

Beperking: een diffusiemodel voegt soms details toe die nergens in de prompt staan. In de proef
"de eedaflegging van Leopold I in 1831" stond een kerstboom, terwijl de eed op 21 juli was. Het
label "AI-illustratie, geen echte foto" blijft dus nodig.

## Streamlit-demo (stap 9)

```bash
docker compose up        # start ook de app; open http://localhost:8501
```

Nodig: het `.env`-bestand met de Azure-gegevens uit stap 7.
Links de chat, rechts de stamboom. Alles past op één
scherm: de pagina scrollt niet, enkel de chat zelf.

- De stamboom is een klassieke stamboom: partners naast elkaar met een stippellijn, hun
  kinderen eronder aan een balk, één generatie per rij. Graphviz (`dot`, zit in de
  Docker-image) kiest de volgorde zodat zo weinig mogelijk lijnen kruisen; partners vormen
  daarbij één blok, zodat ze altijd naast elkaar staan. De lijnen tekenen we zelf (SVG).
  Niets is versleepbaar; zoomen (scrollwiel, knoppen) en verschuiven (slepen) kan wel.
- De personen uit het laatste antwoord lichten fluogeel op: de ID's uit de stamboomtools, en bij
  een verhaalvraag de personen over wie de gevonden Wikipedia-artikels gaan. Mannen staan in
  het blauwgrijs, vrouwen in het groengrijs.
- Standaard toont de stamboom enkel die personen plus hun ouders, kinderen en partners (bij meer
  dan 10 personen enkel die personen). De schakelaar "Hele stamboom" toont alle 312 personen;
  dat blijft druk (veel huwelijken tussen families geven lange lijnen).
- Tijdens het zoeken toont RoyalBot waar hij zoekt ("zoekt in de stamboom", "zoekt in de
  Wikipedia-verhalen", "vraagt Wikidata op"; tools die het model tegelijk aanroept, samen).
  Het antwoord verschijnt woord per woord (streaming, `agent.vraag_stream`). Keurt de
  namencontrole het antwoord achteraf af, dan verdwijnt het en komt het verbeterde antwoord
  (of "ik vind geen betrouwbaar antwoord") in de plaats.
- Onder elk antwoord in kleine letters: hoe een vervolgvraag begrepen werd, de duur, de
  gebruikte tools en of de namencontrole moest ingrijpen.
- De agent wordt maar één keer gemaakt (`@st.cache_resource`), in een eigen event loop
  (de agent is async, Streamlit niet). Vervolgvragen werken zoals in de terminal.
- De pagina zelf laadt niets van een CDN. Internet is wel nodig voor het taalmodel op Azure;
  de Wikidata-tools gebruiken eerst de cache.

## Mappen

- `data/`: personen.json (stap 1), stamboom.json (de graaf, stap 2), correcties.json, wiki/ (stap 5)
- `db/`: schema.sql met de tabellen personen, relaties en stukken
- `stamboom/`: ophalen uit Wikidata, graaf bouwen, MCP-server, naar Postgres, personen op naam zoeken
- `verhalen/`: Wikipedia ophalen, opknippen, embeddings en hybride zoeken (RAG), MCP-server
- `wikidata/`: MCP-server voor trouwdata en ambten, client van de externe Wikidata-MCP
- `beelden/`: MCP-server voor portretten en illustraties met een diffusiemodel (FLUX.1 Kontext)
- `agent/`: de agent (gpt-4.1-mini via Azure OpenAI + de drie MCP-servers)
- `app/`: de Streamlit-demo en het tekenen van de stamboom
- `tests/`: pytest-tests
