"""Stap 3: de stamboom-MCP-server.

Deze server laadt de graaf uit stap 2 (data/stamboom.json) en biedt hem aan als
MCP-tools. Het taalmodel kan zelf geen graaf lezen: het vraagt via MCP een tool aan
("ouders van Q12976"), deze server rekent het antwoord uit in Python en stuurt JSON terug.

Elke tool geeft namen én Wikidata-ID's terug, plus een veld "bron" met de gebruikte
relaties, zodat de chatbot kan tonen waarop zijn antwoord gebaseerd is.

Transport:
- streamable-http (standaard): de server luistert op poort 8000, endpoint /mcp.
  Zo kunnen andere containers (Inspector, later de agent) hem bereiken via
  http://stamboom:8000/mcp.
- stdio: met MCP_TRANSPORT=stdio praat de server via stdin/stdout, handig om lokaal
  zonder Docker te testen. Daarom nooit print() gebruiken: dat zou het protocol breken.
  Meldingen gaan via logging naar stderr.

Gebruik:
    docker compose up                       # server + MCP Inspector
    python stamboom/server.py               # lokaal, zonder Docker
"""
import difflib
import json
import logging
import os
import re
import unicodedata
from pathlib import Path

import networkx as nx
from mcp.server.fastmcp import FastMCP

from relaties import bepaal_relatie
from stap2_graaf import kinderen as _kinderen, ouders as _ouders, partners as _partners

# ---------- graaf inladen (één keer, bij het opstarten) ----------
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stamboom")

if os.getenv("STAMBOOM_BRON", "json") == "db":
    # stap 5: dezelfde graaf, maar uit Postgres (gevuld door naar_postgres.py)
    from naar_postgres import lees_graaf
    G = lees_graaf()
    BRON = "Postgres"
else:
    # Het pad hangt af van de plaats van dit bestand, niet van de map waarin je de server start.
    PAD = Path(__file__).resolve().parent.parent / "data" / "stamboom.json"
    G = nx.node_link_graph(json.loads(PAD.read_text(encoding="utf-8")), edges="edges")
    BRON = PAD.name
log.info("Graaf geladen uit %s: %d personen, %d bogen", BRON, G.number_of_nodes(), G.number_of_edges())

# host 0.0.0.0: luisteren op alle netwerkkaarten, zodat andere containers erbij kunnen.
mcp = FastMCP("stamboom", host="0.0.0.0", port=8000)

WIKIDATA = "Wikidata (P22 vader, P25 moeder, P40 kind, P26 partner)"


# ---------- hulpfuncties (geen tools) ----------
def info(q, wiki=False):
    """De gegevens van één persoon zoals de tools ze teruggeven."""
    d = G.nodes[q]
    uit = {"id": q, "naam": d["naam"], "geboren": d.get("geboren"), "overleden": d.get("overleden")}
    if wiki:
        uit["wikipedia"] = d.get("wiki")
        uit["wikidata"] = f"https://www.wikidata.org/wiki/{q}"
    return uit


def rol(q, man, vrouw, onbekend):
    """Kiest het juiste woord volgens het geslacht, bv. rol(q, "vader", "moeder", "ouder")."""
    geslacht = G.nodes[q].get("geslacht")
    return man if geslacht == "mannelijk" else vrouw if geslacht == "vrouwelijk" else onbekend


def naam(q):
    return G.nodes[q]["naam"]


def op_leeftijd(personen):
    """Sorteert op geboortejaar; personen zonder geboortejaar achteraan."""
    return sorted(personen, key=lambda q: G.nodes[q].get("geboren") or 9999)


RANGNUMMER = re.compile(r"^(i|ii|iii|iv|v|vi|vii|viii|ix|x)$")
VULWOORDEN = {"van", "de", "der", "den", "von", "und", "zu", "y", "of", "en",
              "koning", "koningin", "prins", "prinses", "keizer", "keizerin",
              "hertog", "hertogin", "graaf", "gravin", "aartshertog", "aartshertogin"}


def woorden(tekst):
    """Maakt van een naam een lijst vergelijkbare woorden.

    "Koning Boudewijn I van België" -> ["boudewijn", "i", "belgie"]
    Kleine letters, accenten weg (ë -> e), leestekens weg en vulwoorden weg.
    """
    tekst = unicodedata.normalize("NFKD", tekst.lower())
    tekst = "".join(c for c in tekst if not unicodedata.combining(c))
    return [w for w in re.findall(r"[a-z0-9]+", tekst) if w not in VULWOORDEN]


def score(zoekwoorden, q):
    """Hoe goed past persoon q bij de zoekwoorden? 0 = niet, 100 = exact.

    - 100: precies dezelfde woorden.
    - 80 (+10 als ook het rangnummer klopt): alle naamwoorden komen voor.
      "Boudewijn" past zo op elke Boudewijn; "Boudewijn I" krijgt bij
      Boudewijn I een bonus en komt dus bovenaan.
    - tot 60: schrijffouten. Per zoekwoord het best gelijkende woord in de naam
      (difflib). Elk zoekwoord moet minstens 0,75 gelijken, anders telt de persoon
      niet mee: zo vindt "Napoleon van België" niet zomaar iedereen die Napoleon heet.
    """
    naamwoorden = woorden(naam(q))
    if zoekwoorden == naamwoorden:
        return 100
    kern = [w for w in zoekwoorden if not RANGNUMMER.match(w)]
    rangen = [w for w in zoekwoorden if RANGNUMMER.match(w)]
    if kern and all(w in naamwoorden for w in kern):
        return 90 if rangen and all(r in naamwoorden for r in rangen) else 80
    if not kern or not naamwoorden:
        return 0
    per_woord = [max(difflib.SequenceMatcher(None, w, n).ratio() for n in naamwoorden)
                 for w in kern]
    if min(per_woord) < 0.75:
        return 0
    return round(60 * sum(per_woord) / len(per_woord))


def zoek(tekst):
    """Alle personen met een score > 0, best passend eerst."""
    zoekwoorden = woorden(tekst)
    scores = {q: score(zoekwoorden, q) for q in G}
    return sorted((q for q, s in scores.items() if s > 0),
                  key=lambda q: (-scores[q], G.nodes[q].get("geboren") or 9999)), scores


def persoon(id_of_naam):
    """Zet een Wikidata-ID (of een naam die op precies één persoon past) om naar een ID.

    Geeft (id, None) terug, of (None, foutmelding). Het model hoort eerst
    zoek_persoon te gebruiken, maar een klein model geeft soms toch een naam door.
    """
    tekst = id_of_naam.strip()
    if re.fullmatch(r"Q\d+", tekst):
        if tekst in G:
            return tekst, None
        return None, {"fout": f"Geen persoon met ID {tekst} in de stamboom. "
                              "Gebruik zoek_persoon om de juiste ID te vinden."}
    gevonden, scores = zoek(tekst)
    beste = [q for q in gevonden if scores[q] == scores[gevonden[0]]] if gevonden else []
    if len(beste) == 1:
        return beste[0], None
    return None, {"fout": f"'{tekst}' is geen eenduidige persoon. Gebruik eerst zoek_persoon "
                          "en geef daarna de ID (bv. Q12976) door.",
                  "kandidaten": [info(q) for q in gevonden[:10]]}


# ---------- tools ----------
# De docstring van elke tool is de handleiding voor het taalmodel: het leest die tekst
# om te beslissen welke tool het aanroept en wat het moet meegeven.

@mcp.tool()
def zoek_persoon(naam: str) -> dict:
    """Zoekt een persoon in de stamboom op naam en geeft zijn of haar ID terug.

    Gebruik deze tool ALTIJD eerst: de andere tools hebben een ID nodig (bv. "Q12976").
    Werkt ook met een deel van de naam, zonder rangnummer of met kleine schrijffouten
    ("Boudewijn", "koning Albert", "Fabiola"). Als "dubbelzinnig" true is, passen
    meerdere personen even goed: kies met het geboortejaar of vraag de gebruiker wie bedoeld wordt.
    """
    gevonden, scores = zoek(naam)
    if not gevonden:
        return {"kandidaten": [], "dubbelzinnig": False,
                "melding": f"Niemand gevonden voor '{naam}'. Deze persoon zit niet in de stamboom.",
                "bron": WIKIDATA}
    beste = scores[gevonden[0]]
    return {"kandidaten": [{**info(q), "score": scores[q]} for q in gevonden[:10]],
            "dubbelzinnig": sum(1 for q in gevonden if scores[q] == beste) > 1,
            "bron": WIKIDATA}


@mcp.tool()
def ouders(persoon_id: str) -> dict:
    """Geeft de vader en moeder van een persoon. Gebruik eerst zoek_persoon om de ID te vinden."""
    q, fout = persoon(persoon_id)
    if fout:
        return fout
    lijst = _ouders(G, q)
    return {"persoon": info(q, wiki=True),
            "ouders": [{**info(o), "rol": rol(o, "vader", "moeder", "ouder")} for o in lijst],
            "bron": [f"{naam(o)} is ouder van {naam(q)} ({WIKIDATA})" for o in lijst]}


@mcp.tool()
def kinderen(persoon_id: str) -> dict:
    """Geeft alle kinderen (zonen en dochters) van een persoon, van oud naar jong.

    Gebruik eerst zoek_persoon om de ID te vinden.
    """
    q, fout = persoon(persoon_id)
    if fout:
        return fout
    lijst = op_leeftijd(_kinderen(G, q))
    return {"persoon": info(q, wiki=True),
            "kinderen": [{**info(k), "rol": rol(k, "zoon", "dochter", "kind")} for k in lijst],
            "bron": [f"{naam(q)} is ouder van {naam(k)} ({WIKIDATA})" for k in lijst]}


@mcp.tool()
def partner(persoon_id: str) -> dict:
    """Geeft de echtgeno(o)t(e) of partner(s) van een persoon. Gebruik eerst zoek_persoon om de ID te vinden."""
    q, fout = persoon(persoon_id)
    if fout:
        return fout
    lijst = op_leeftijd(_partners(G, q))
    return {"persoon": info(q, wiki=True),
            "partners": [{**info(p), "rol": rol(p, "echtgenoot", "echtgenote", "partner")}
                         for p in lijst],
            "bron": [f"{naam(q)} is partner van {naam(p)} ({WIKIDATA})" for p in lijst]}


@mcp.tool()
def broers_zussen(persoon_id: str) -> dict:
    """Geeft alle broers en zussen van een persoon: iedereen met minstens één gedeelde ouder.

    Per broer of zus staat erbij of het een volle broer/zus is (beide ouders gedeeld)
    of een halfbroer/halfzus (één ouder gedeeld). Gebruik eerst zoek_persoon om de ID te vinden.
    """
    q, fout = persoon(persoon_id)
    if fout:
        return fout
    ouders_q = set(_ouders(G, q))
    kandidaten = {k for o in ouders_q for k in _kinderen(G, o)} - {q}

    lijst, bron = [], []
    for s in op_leeftijd(kandidaten):
        ouders_s = set(_ouders(G, s))
        gedeeld = ouders_q & ouders_s
        if len(gedeeld) >= 2:
            soort, woord = "vol", rol(s, "broer", "zus", "broer/zus")
        elif len(ouders_q) >= 2 and len(ouders_s) >= 2:
            # allebei twee gekende ouders, maar maar één gemeenschappelijk
            soort, woord = "half", rol(s, "halfbroer", "halfzus", "halfbroer/halfzus")
        else:
            soort, woord = "onbekend (niet alle ouders bekend)", rol(s, "broer", "zus", "broer/zus")
        via = op_leeftijd(gedeeld)
        lijst.append({**info(s), "rol": woord, "soort": soort,
                      "gedeelde_ouders": [info(o) for o in via]})
        bron.append(f"{naam(q)} en {naam(s)} delen ouder(s) "
                    f"{' en '.join(naam(o) for o in via)} ({WIKIDATA})")
    return {"persoon": info(q, wiki=True), "broers_zussen": lijst, "bron": bron}


@mcp.tool()
def vind_relatie(persoon_x: str, persoon_y: str) -> dict:
    """Bepaalt hoe twee personen familie van elkaar zijn, ook bij verre of aangetrouwde familie.

    Gebruik dit voor vragen als "Hoe is X familie van Y?", "Is X de oom van Y?",
    of voor relaties als grootvader, neef, oudoom, schoonzus, stiefmoeder.
    Gebruik eerst zoek_persoon om beide ID's te vinden.

    Het resultaat geeft beide richtingen:
    - "relatie": wat persoon_y is voor persoon_x (veld "zin" is een kant-en-klare zin),
    - "omgekeerd": wat persoon_x is voor persoon_y.
    Kies de zin die bij de vraag past. "andere_relaties" bevat extra manieren waarop
    ze familie zijn, en "pad" de personen ertussen. Vermeld de "toelichting" als die er is.
    """
    x, fout = persoon(persoon_x)
    if fout:
        return fout
    y, fout = persoon(persoon_y)
    if fout:
        return fout
    uit = bepaal_relatie(G, x, y)
    uit["x"], uit["y"] = info(x, wiki=True), info(y, wiki=True)
    uit["bron"] = [f"{regel} ({WIKIDATA})" for regel in uit.get("bron", [])]
    return uit


if __name__ == "__main__":
    mcp.run(transport=os.getenv("MCP_TRANSPORT", "streamable-http"))
