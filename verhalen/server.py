"""Stap 6: de verhalen-MCP-server (Wikipedia).

Net zoals de stamboomserver biedt deze server tools aan, maar dan voor de verhalen:
wat iemand deed, hoe iemand stierf, wat de Koningskwestie was ...

Drie tools, van eerste keus naar vangnet:
- zoek_in_verhalen(vraag, persoon): RAG, hybride zoeken in Postgres (stap 5).
  Snel, werkt offline en geeft enkel de paar stukken tekst die bij de vraag passen.
- zoek_artikel(zoekterm): zoekt live artikeltitels op Wikipedia, voor wat niet in de database zit.
- lees_artikel(titel, sectie): leest een artikel (lokaal uit data/wiki/ als het er staat,
  anders live), maar enkel de inleiding of één sectie: een volledig artikel past niet
  in het geheugen (contextvenster) van een klein taalmodel.

Elk resultaat heeft een "bron" met de Wikipedia-URL.

De server luistert op poort 8001 (endpoint /mcp); andere containers bereiken hem
via http://verhalen:8001/mcp.

Gebruik:
    docker compose up                       # alle servers + MCP Inspector
"""
import json
import logging
import os
import re
import sys
from pathlib import Path

import psycopg
import requests
from mcp.server.fastmcp import FastMCP

HOOFDMAP = Path(__file__).resolve().parent.parent
# personen.py (namen opzoeken) en naar_postgres.py staan in de map stamboom/
sys.path.insert(0, str(HOOFDMAP / "stamboom"))

import rag  # noqa: E402
from personen import kies_persoon, kort, laad_graaf  # noqa: E402
from wikipedia_ophalen import HEADERS, WIKI_API, bestandsnaam, haal_artikel  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("verhalen")

# De stamboom is enkel nodig om een naam ("Astrid") om te zetten naar een persoon-ID.
G, _ = laad_graaf()

mcp = FastMCP("verhalen", host="0.0.0.0", port=8001)

MAX_TEKENS = 4000          # zoveel tekst geeft lees_artikel hoogstens terug
WIKI_URL = "https://nl.wikipedia.org/wiki/"


# ---------- hulpfuncties (geen tools) ----------
def url(titel):
    return WIKI_URL + titel.replace(" ", "_")


def artikel(titel):
    """Haalt een artikel lokaal uit data/wiki/, of anders live van Wikipedia.

    Geeft (artikel, herkomst) terug, of (None, None) als het niet bestaat.
    """
    bestand = rag.WIKI / bestandsnaam(titel)
    if bestand.exists():
        return json.loads(bestand.read_text(encoding="utf-8")), "lokaal (data/wiki)"
    gevonden = haal_artikel(titel)
    if gevonden is None:
        return None, None
    echte_titel, tekst = gevonden
    return {"titel": echte_titel, "url": url(echte_titel), "tekst": tekst}, "live (Wikipedia)"


def gelijk(a, b):
    return a.strip().lower() == b.strip().lower()


def sectienamen(alle):
    """Alle sectienamen, ook die van koppen zonder eigen tekst.

    rag.secties() slaat een kop zonder tekst over: van "== Koningskwestie ==" met enkel
    subsecties blijven alleen "Koningskwestie > Deportatie" enz. over. Hier komt
    "Koningskwestie" er weer bij, zodat je die sectie in haar geheel kunt opvragen.
    """
    namen = []
    for naam, _ in alle:
        delen = naam.split(" > ")
        for i in range(1, len(delen) + 1):
            pad = " > ".join(delen[:i])
            if pad not in namen:
                namen.append(pad)
    return namen


def kies_sectie(alle, gevraagd):
    """Zoekt de gevraagde sectie, met haar subsecties erbij.

    "Capitulatie" vindt ook "Tweede Wereldoorlog > Capitulatie"; "Koningskwestie" geeft
    alle subsecties eronder. Geeft (gevonden naam, lijst van (naam, tekst)) terug,
    of (None, []) als er niets past.
    """
    namen = sectienamen(alle)
    gevonden = (next((n for n in namen if gelijk(n, gevraagd)), None)
                or next((n for n in namen if gelijk(n.split(" > ")[-1], gevraagd)), None)
                or next((n for n in namen if gevraagd.strip().lower() in n.lower()), None))
    if not gevonden:
        return None, []
    return gevonden, [(n, t) for n, t in alle if n == gevonden or n.startswith(gevonden + " > ")]


# ---------- tools ----------
# De docstring van elke tool is de handleiding voor het taalmodel.

@mcp.tool()
def zoek_in_verhalen(vraag: str, persoon: str = "") -> dict:
    """Zoekt het antwoord op een vraag in Wikipedia-teksten over de Belgische koninklijke familie.

    Gebruik dit EERST voor vragen over het leven van personen en over gebeurtenissen
    (bv. "Waarom deed Leopold III troonsafstand?", "Hoe is koningin Astrid gestorven?").
    NIET voor familierelaties: daarvoor zijn de stamboomtools.

    persoon (optioneel): een naam of ID (bv. "Astrid van Zweden" of "Q230238") om enkel
    in het artikel over die persoon te zoeken. Laat leeg bij gebeurtenissen of bij twijfel.
    Geeft de best passende stukken tekst terug, elk met de Wikipedia-URL als bron en een
    "relevantie" van 0 tot 1. Staat er een "melding", dan past geen enkel stuk goed.
    """
    persoon_id, info = None, None
    if persoon.strip():
        persoon_id, fout = kies_persoon(G, persoon)
        if fout:
            return fout
        info = kort(G, persoon_id)
    try:
        stukken = rag.zoek(vraag, persoon_id=persoon_id)
    except psycopg.OperationalError as e:
        log.error("Database niet bereikbaar: %s", e)
        return {"fout": "De database met verhalen is niet bereikbaar. Gebruik zoek_artikel en lees_artikel."}
    if not stukken:
        over = f" over {info['naam']}" if info else ""
        return {"vraag": vraag, "persoon": info, "stukken": [],
                "melding": f"Niets gevonden{over} in de database. "
                           "Probeer zoek_artikel en daarna lees_artikel."}
    uit = {"vraag": vraag, "persoon": info,
           "stukken": [{"titel": s["titel"], "sectie": s["sectie"], "tekst": s["tekst"],
                        "bron": s["url"]} for s in stukken],
           "bron": list(dict.fromkeys(s["url"] for s in stukken))}
    # De reranker zegt hoe goed het beste stuk bij de vraag past (0 tot 1). Is dat zelfs
    # na het uitbreiden laag, dan staat het antwoord er waarschijnlijk niet in.
    if "rerank_score" in stukken[0]:
        for stuk, s in zip(uit["stukken"], stukken):
            stuk["relevantie"] = round(s["rerank_score"], 2)
        if stukken[0]["rerank_score"] < rag.RERANK_DREMPEL:
            uit["melding"] = ("Geen enkel stuk past echt goed bij de vraag: het antwoord staat "
                              "waarschijnlijk niet in de database. Zeg dat eerlijk, of probeer "
                              "zoek_artikel en lees_artikel.")
    return uit


@mcp.tool()
def zoek_artikel(zoekterm: str) -> dict:
    """Zoekt artikeltitels op de Nederlandstalige Wikipedia (live, internet nodig).

    Gebruik dit enkel als zoek_in_verhalen niets bruikbaars vindt, bv. voor een onderwerp
    buiten de familie. Lees daarna het gevonden artikel met lees_artikel.
    """
    try:
        r = requests.get(WIKI_API, headers=HEADERS, timeout=15, params={
            "action": "query", "list": "search", "srsearch": zoekterm, "srlimit": 5,
            "srprop": "snippet", "format": "json", "formatversion": 2})
        r.raise_for_status()
    except requests.RequestException as e:
        log.error("Wikipedia niet bereikbaar: %s", e)
        return {"fout": "Wikipedia is niet bereikbaar (geen internet?)."}
    lokaal = {p.stem for p in rag.WIKI.glob("*.json")}
    resultaten = [{"titel": h["title"],
                   # het fragment bevat HTML-opmaak rond de zoekwoorden: die weghalen
                   "fragment": re.sub(r"<[^>]+>", "", h.get("snippet", "")),
                   "in_database": bestandsnaam(h["title"])[:-5] in lokaal,
                   "bron": url(h["title"])}
                  for h in r.json()["query"]["search"]]
    if not resultaten:
        return {"artikels": [], "melding": f"Geen artikels gevonden voor '{zoekterm}'."}
    return {"artikels": resultaten, "bron": [a["bron"] for a in resultaten]}


@mcp.tool()
def lees_artikel(titel: str, sectie: str = "") -> dict:
    """Leest een Wikipedia-artikel: zonder sectie de inleiding plus de lijst met secties,
    met sectie (bv. "Koningskwestie") enkel die sectie.

    Gebruik eerst zoek_artikel om de juiste titel te vinden. Lees liever één sectie dan
    het hele artikel: lange teksten worden ingekort.
    """
    gevonden, herkomst = artikel(titel)
    if gevonden is None:
        return {"fout": f"Geen artikel '{titel}' gevonden. Zoek de juiste titel met zoek_artikel."}
    alle = rag.secties(gevonden["tekst"])
    namen = sectienamen(alle)

    if sectie.strip():
        gekozen_naam, gekozen = kies_sectie(alle, sectie)
        if not gekozen:
            return {"fout": f"Geen sectie '{sectie}' in '{gevonden['titel']}'.", "secties": namen,
                    "bron": gevonden["url"]}
    else:
        gekozen = [(n, t) for n, t in alle if n == "Inleiding"] or alle[:1]
        gekozen_naam = gekozen[0][0] if gekozen else None

    tekst = "\n\n".join(f"== {n} ==\n{t}" for n, t in gekozen)
    ingekort = len(tekst) > MAX_TEKENS
    uit = {"titel": gevonden["titel"], "sectie": gekozen_naam,
           "tekst": tekst[:MAX_TEKENS] + (" [...]" if ingekort else ""),
           "ingekort": ingekort, "secties": namen, "herkomst": herkomst,
           "bron": gevonden["url"]}
    if ingekort:
        sub = [n.split(" > ")[-1] for n, _ in gekozen if n != gekozen_naam]
        uit["melding"] = ("De tekst is ingekort. Vraag een kleinere sectie op"
                          + (f", bv. een van: {', '.join(sub)}." if sub else "."))
    return uit


if __name__ == "__main__":
    # De modellen meteen laden, anders duurt de eerste zoekvraag lang.
    log.info("Embeddingmodel %s laden ...", rag.MODEL)
    rag.model()
    if rag.RERANK_AAN:
        log.info("Reranker %s laden (de eerste keer ~2 GB downloaden) ...", rag.RERANKER)
        rag.reranker()
    else:
        log.info("Reranker staat uit (RERANKER=uit)")
    log.info("Klaar")
    mcp.run(transport=os.getenv("MCP_TRANSPORT", "streamable-http"))
