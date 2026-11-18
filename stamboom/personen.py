"""De stamboomgraaf inladen en personen op naam zoeken.

Gedeeld door de stamboomserver (stap 3) en de verhalenserver (stap 6), zodat een naam
als "Astrid" of "Boudewijn I" in beide servers op dezelfde manier wordt opgelost.
"""
import difflib
import json
import os
import re
import unicodedata
from functools import cache
from pathlib import Path
from urllib.parse import unquote

import networkx as nx

PAD = Path(__file__).resolve().parent.parent / "data" / "stamboom.json"
WIKI = Path(__file__).resolve().parent.parent / "data" / "wiki"

# Zijn meerdere personen even goed (bv. "Boudewijn"), dan kiezen we de bekendste als die
# duidelijk bekender is: een Wikipedia-artikel dat minstens zoveel keer langer is.
# Gemeten: "Boudewijn" 8,4 (de koning tegenover zijn oudoom, duidelijk), "Elisabeth" 2,6
# (Sisi tegenover koningin Elisabeth), "Charlotte" 3,2, "Astrid" 1,2: daar moet de agent vragen.
DUIDELIJK_BEKENDER = 5


def laad_graaf():
    """Laadt de stamboomgraaf. Geeft (graaf, naam van de bron) terug.

    Standaard uit data/stamboom.json; met STAMBOOM_BRON=db uit Postgres (stap 5).
    """
    if os.getenv("STAMBOOM_BRON", "json") == "db":
        from naar_postgres import lees_graaf
        return lees_graaf(), "Postgres"
    # Het pad hangt af van de plaats van dit bestand, niet van de map waarin je de server start.
    return nx.node_link_graph(json.loads(PAD.read_text(encoding="utf-8")), edges="edges"), PAD.name


def kort(G, q):
    """De basisgegevens van een persoon, bv. om kandidaten op te sommen."""
    d = G.nodes[q]
    return {"id": q, "naam": d["naam"], "geboren": d.get("geboren"), "overleden": d.get("overleden")}


RANGNUMMER = re.compile(r"^(i|ii|iii|iv|v|vi|vii|viii|ix|x)$")
TITELS = {"koning", "koningin", "prins", "prinses", "keizer", "keizerin",
          "hertog", "hertogin", "graaf", "gravin", "aartshertog", "aartshertogin",
          "groothertog", "groothertogin", "kroonprins", "kroonprinses", "vorst", "vorstin",
          "markgraaf", "markgravin", "landgraaf", "landgravin", "tsaar", "tsarina"}
VULWOORDEN = {"van", "de", "der", "den", "von", "und", "zu", "y", "of", "en"} | TITELS
# Een geboortejaar in de vraag, bv. "prins Boudewijn (1869)"
JAAR = re.compile(r"\b(1\d{3}|20\d{2})\b")


def woorden(tekst, titels=False):
    """Maakt van een naam een lijst vergelijkbare woorden.

    "Koning Boudewijn I van België" -> ["boudewijn", "i", "belgie"]
    Kleine letters, accenten weg (ë -> e), leestekens weg en vulwoorden weg.
    Met titels=True blijven titels staan: ["koning", "boudewijn", "i", "belgie"].
    """
    tekst = unicodedata.normalize("NFKD", tekst.lower())
    tekst = "".join(c for c in tekst if not unicodedata.combining(c))
    weg = VULWOORDEN - TITELS if titels else VULWOORDEN
    return [w for w in re.findall(r"[a-z0-9]+", tekst) if w not in weg]


def score(G, zoekwoorden, q, met_titels=None):
    """Hoe goed past persoon q bij de zoekwoorden? 0 = niet, 100 = exact.

    met_titels: de zoekwoorden mét titels (woorden(tekst, titels=True)).

    - 100: precies dezelfde woorden, ook de titels. Zonder die laatste voorwaarde was
      "Keizer Leopold II" exact voor de vraag "Leopold II", en de Belgische koning niet.
      Wie wel "keizer Leopold II" vraagt, krijgt zo de keizer.
    - 80 (+10 als ook het rangnummer klopt): alle naamwoorden komen voor.
      "Boudewijn" past zo op elke Boudewijn; "Boudewijn I" krijgt bij
      Boudewijn I een bonus en komt dus bovenaan.
    - tot 60: schrijffouten. Per zoekwoord het best gelijkende woord in de naam
      (difflib). Elk zoekwoord moet minstens 0,75 gelijken, anders telt de persoon
      niet mee: zo vindt "Napoleon van België" niet zomaar iedereen die Napoleon heet.
    """
    naamwoorden = woorden(G.nodes[q]["naam"])
    if (met_titels or zoekwoorden) == woorden(G.nodes[q]["naam"], titels=True):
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


@cache
def _artikellengtes():
    """{Wikipedia-URL in kleine letters: lengte van het artikel} uit data/wiki/."""
    lengtes = {}
    for pad in WIKI.glob("*.json"):
        artikel = json.loads(pad.read_text(encoding="utf-8"))
        lengtes[unquote(artikel["url"]).lower()] = len(artikel["tekst"])
    return lengtes


def bekendheid(G, q):
    """Hoe bekend is een persoon? De lengte van zijn of haar Wikipedia-artikel (0 zonder artikel)."""
    return _artikellengtes().get(unquote(G.nodes[q].get("wiki") or "").lower(), 0)


def zoek(G, tekst):
    """Alle personen met een score > 0, best passend eerst; bij gelijke score de bekendste eerst.

    Staat er een geboortejaar in de tekst ("prins Boudewijn (1869)"), dan tellen enkel de
    personen die in dat jaar geboren zijn. Geeft (lijst, scores) terug.
    """
    jaren = {int(j) for j in JAAR.findall(tekst)}
    tekst = JAAR.sub(" ", tekst)
    zoekwoorden, met_titels = woorden(tekst), woorden(tekst, titels=True)
    scores = {q: score(G, zoekwoorden, q, met_titels) for q in G}
    if jaren:
        scores = {q: (s if G.nodes[q].get("geboren") in jaren else 0) for q, s in scores.items()}
    return sorted((q for q, s in scores.items() if s > 0),
                  key=lambda q: (-scores[q], -bekendheid(G, q),
                                 G.nodes[q].get("geboren") or 9999)), scores


def kies_uit(G, gevonden, scores):
    """Kiest uit de zoekresultaten. Geeft (gekozen id of None, lijst van even goede kandidaten).

    Eén beste kandidaat: die. Meerdere even goede: de enige "van België" als er precies één is
    (dit is een chatbot over de Belgische familie: "Leopold II" is de koning, niet de keizer),
    anders de bekendste als die duidelijk bekender is (DUIDELIJK_BEKENDER), anders None
    (dan moet er gevraagd worden wie bedoeld wordt).
    """
    beste = [q for q in gevonden if scores[q] == scores[gevonden[0]]] if gevonden else []
    if len(beste) == 1:
        return beste[0], beste
    belgen = [q for q in beste if belgisch(G, q)]
    if len(belgen) == 1:
        return belgen[0], beste
    if len(beste) > 1 and bekendheid(G, beste[0]) >= DUIDELIJK_BEKENDER * max(bekendheid(G, beste[1]), 1):
        return beste[0], beste
    return None, beste


def belgisch(G, q):
    return "belgie" in woorden(G.nodes[q]["naam"])


def opmerking_keuze(G, gekozen, beste, tekst):
    """De uitleg bij een gekozen persoon als er nog andere kandidaten waren, anders None."""
    andere = [q for q in beste if q != gekozen]
    if not andere:
        return None
    namen = ", ".join(f"{G.nodes[q]['naam']} ({G.nodes[q].get('geboren') or '?'})" for q in andere[:3])
    reden = ("de enige van België met die naam" if [q for q in beste if belgisch(G, q)] == [gekozen]
             else "de bekendste met die naam")
    return (f"'{tekst}' is opgevat als {G.nodes[gekozen]['naam']} ({G.nodes[gekozen].get('geboren') or '?'}), "
            f"{reden}. Er is ook: {namen}.")


def kies_persoon(G, id_of_naam):
    """Zet een Wikidata-ID of een naam om naar een ID.

    Geeft (id, None, opmerking) terug, of (None, foutmelding met de kandidaten, None).
    opmerking is niet None als er meerdere personen met die naam zijn en de bekendste
    gekozen werd ("'Boudewijn' is opgevat als Boudewijn I van België ...").
    """
    tekst = id_of_naam.strip()
    if re.fullmatch(r"Q\d+", tekst):
        if tekst in G:
            return tekst, None, None
        return None, {"fout": f"Geen persoon met ID {tekst} in de stamboom. "
                              "Gebruik zoek_persoon om de juiste ID te vinden."}, None
    gevonden, scores = zoek(G, tekst)
    if not gevonden:
        return None, {"fout": f"Niemand gevonden voor '{tekst}': deze persoon zit niet in de stamboom."}, None
    gekozen, beste = kies_uit(G, gevonden, scores)
    if gekozen:
        return gekozen, None, opmerking_keuze(G, gekozen, beste, tekst)
    # Een kant-en-klare terugvraag: een klein taalmodel neemt die betrouwbaar over, terwijl
    # het bij "vraag wie bedoeld wordt" zelf gegevens over de kandidaten begon te verzinnen.
    opties = [f"{G.nodes[q]['naam']} ({G.nodes[q].get('geboren') or '?'})" for q in beste[:4]]
    keuzes = ", ".join(opties[:-1]) + f" of {opties[-1]}"
    return None, {"fout": f"'{tekst}' is geen eenduidige persoon.",
                  "vraag_aan_gebruiker": f"Welke {tekst} bedoel je: {keuzes}?",
                  "kandidaten": [kort(G, q) for q in gevonden[:10]]}, None
