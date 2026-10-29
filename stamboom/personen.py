"""De stamboomgraaf inladen en personen op naam zoeken.

Gedeeld door de stamboomserver (stap 3) en de verhalenserver (stap 6), zodat een naam
als "Astrid" of "Boudewijn I" in beide servers op dezelfde manier wordt opgelost.
"""
import difflib
import json
import os
import re
import unicodedata
from pathlib import Path

import networkx as nx

PAD = Path(__file__).resolve().parent.parent / "data" / "stamboom.json"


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


def score(G, zoekwoorden, q):
    """Hoe goed past persoon q bij de zoekwoorden? 0 = niet, 100 = exact.

    - 100: precies dezelfde woorden.
    - 80 (+10 als ook het rangnummer klopt): alle naamwoorden komen voor.
      "Boudewijn" past zo op elke Boudewijn; "Boudewijn I" krijgt bij
      Boudewijn I een bonus en komt dus bovenaan.
    - tot 60: schrijffouten. Per zoekwoord het best gelijkende woord in de naam
      (difflib). Elk zoekwoord moet minstens 0,75 gelijken, anders telt de persoon
      niet mee: zo vindt "Napoleon van België" niet zomaar iedereen die Napoleon heet.
    """
    naamwoorden = woorden(G.nodes[q]["naam"])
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


def zoek(G, tekst):
    """Alle personen met een score > 0, best passend eerst. Geeft (lijst, scores) terug."""
    zoekwoorden = woorden(tekst)
    scores = {q: score(G, zoekwoorden, q) for q in G}
    return sorted((q for q, s in scores.items() if s > 0),
                  key=lambda q: (-scores[q], G.nodes[q].get("geboren") or 9999)), scores


def kies_persoon(G, id_of_naam):
    """Zet een Wikidata-ID (of een naam die op precies één persoon past) om naar een ID.

    Geeft (id, None) terug, of (None, foutmelding met de kandidaten). Het model hoort
    eerst zoek_persoon te gebruiken, maar een klein model geeft soms toch een naam door.
    """
    tekst = id_of_naam.strip()
    if re.fullmatch(r"Q\d+", tekst):
        if tekst in G:
            return tekst, None
        return None, {"fout": f"Geen persoon met ID {tekst} in de stamboom. "
                              "Gebruik zoek_persoon om de juiste ID te vinden."}
    gevonden, scores = zoek(G, tekst)
    beste = [q for q in gevonden if scores[q] == scores[gevonden[0]]] if gevonden else []
    if len(beste) == 1:
        return beste[0], None
    if not gevonden:
        return None, {"fout": f"Niemand gevonden voor '{tekst}': deze persoon zit niet in de stamboom."}
    return None, {"fout": f"'{tekst}' is geen eenduidige persoon. Kies een van de kandidaten "
                          "en geef de ID (bv. Q12976) door.",
                  "kandidaten": [kort(G, q) for q in gevonden[:10]]}
