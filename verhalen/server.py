"""Stap 6: de verhalen-MCP-server (Wikipedia).

Net zoals de stamboomserver biedt deze server tools aan, maar dan voor de verhalen:
wat iemand deed, hoe iemand stierf, wat de Koningskwestie was ...

Drie tools:
- zoek_in_verhalen(vraag, persoon): RAG, hybride zoeken in Postgres met reranker (stap 5).
  Geeft enkel de paar stukken tekst die bij de vraag passen.
- zoek_op_wikipedia(vraag, persoon, onderwerp): als het antwoord niet in de eigen bronnen
  staat, live zoeken op Wikipedia (nl, en, fr), zie wikipedia_live.py.
- lees_artikel(titel, sectie): leest de inleiding of één sectie van een artikel, voor als
  een stuk te weinig context geeft. Een volledig artikel past niet in het geheugen
  (contextvenster) van een klein taalmodel.

Eerst de eigen bronnen: zoek_in_verhalen en lees_artikel gebruiken enkel de artikels in
data/wiki/ (opgehaald in stap 5b). Die werken offline en geven reproduceerbare resultaten.
Staat het antwoord daar niet in, dan zoekt zoek_op_wikipedia live, maar enkel op Wikipedia
(geen willekeurige websites in de prompt) en duidelijk gemarkeerd als "live van Wikipedia".
Uitzetten (bv. voor de evaluatie): VERHALEN_INTERNET=uit.

Elk resultaat heeft een "bron" met de Wikipedia-URL.

De server luistert op poort 8001 (endpoint /mcp); andere containers bereiken hem
via http://verhalen:8001/mcp.

Gebruik:
    docker compose up                       # alle servers + MCP Inspector
"""
import json
import logging
import os
import sys
from pathlib import Path

import psycopg
from mcp.server.fastmcp import FastMCP

HOOFDMAP = Path(__file__).resolve().parent.parent
# personen.py (namen opzoeken) en naar_postgres.py staan in de map stamboom/
sys.path.insert(0, str(HOOFDMAP / "stamboom"))

import rag  # noqa: E402
import wikipedia_live  # noqa: E402
from personen import kies_persoon, kort, laad_graaf, woorden  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("verhalen")

# De stamboom is enkel nodig om een naam ("Astrid") om te zetten naar een persoon-ID.
G, _ = laad_graaf()

mcp = FastMCP("verhalen", host="0.0.0.0", port=8001)

MAX_TEKENS = 4000          # zoveel tekst geeft lees_artikel hoogstens terug

# Wat het model moet doen als de eigen bronnen het antwoord niet hebben.
VERDER = ("Zoek het op met zoek_op_wikipedia." if wikipedia_live.AAN
          else "Zeg eerlijk dat je het niet weet.")


# ---------- hulpfuncties (geen tools) ----------
def persoon_in_tekst(tekst):
    """De persoon uit de stamboom wiens volledige naam in de tekst staat (de langste naam als
    er meerdere passen, bv. "Astrid van Zweden" eerder dan "Astrid"), of None.

    Voor als het model zoek_op_wikipedia aanroept zonder persoon: de naam staat dan meestal
    toch in de vraag."""
    tekst_woorden = f" {' '.join(woorden(tekst))} "
    passend = [(len(w), q) for q in G if (w := woorden(G.nodes[q]["naam"]))
               and len(w) >= 2 and f" {' '.join(w)} " in tekst_woorden]
    return max(passend)[1] if passend else None


def gelijk(a, b):
    return a.strip().lower() == b.strip().lower()


def artikel_index():
    """{titel in kleine letters: pad} voor alle artikels in data/wiki/.

    Op de echte titel uit het bestand én op de bestandsnaam, want de agent geeft de titel
    door die hij in zoek_in_verhalen zag, en die kan na een doorverwijzing verschillen.
    """
    index = {}
    for pad in rag.WIKI.glob("*.json"):
        index[pad.stem.replace("_", " ").lower()] = pad
        index[json.loads(pad.read_text(encoding="utf-8"))["titel"].lower()] = pad
    return index


ARTIKELS = artikel_index()
log.info("%d artikels in %s", len({*ARTIKELS.values()}), rag.WIKI)


def artikel(titel):
    """Het artikel uit data/wiki/, of None als het er niet in staat."""
    pad = ARTIKELS.get(titel.strip().lower())
    return json.loads(pad.read_text(encoding="utf-8")) if pad else None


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

    vraag: de vraag als zoekvraag, met de naam erin én met synoniemen en verwante woorden,
    want de teksten gebruiken niet altijd dezelfde woorden als de gebruiker (bv. "Wat heeft
    prins Laurent gestudeerd? studies, opleiding, school, onderwijs, universiteit, diploma").
    persoon (optioneel): de naam zoals in de vraag (bv. "Mathilde") of een ID, om enkel in het
    artikel over die persoon te zoeken. Laat leeg bij gebeurtenissen of bij twijfel.
    Geeft de best passende stukken tekst terug, elk met de Wikipedia-URL als bron en een
    "relevantie" van 0 tot 1. Staat er een "melding", dan past geen enkel stuk goed.
    Staat het antwoord niet in de stukken, gebruik dan zoek_op_wikipedia.
    """
    persoon_id, info, opmerking = None, None, None
    if persoon.strip():
        persoon_id, fout, opmerking = kies_persoon(G, persoon)
        if fout:
            # Niet eenduidig of onbekend (bv. "Mathilde van Belgie"): dan zoeken we gewoon in
            # alle bronnen. De vraag zelf bevat de naam meestal toch al.
            opmerking = f"'{persoon}' is niet eenduidig gevonden; gezocht in alle bronnen."
        else:
            info = kort(G, persoon_id)
    try:
        stukken = rag.zoek(vraag, persoon_id=persoon_id)
    except psycopg.OperationalError as e:
        log.error("Database niet bereikbaar: %s", e)
        return {"fout": "De database met verhalen is niet bereikbaar. Zeg dat je het nu niet kunt opzoeken."}
    if not stukken:
        over = f" over {info['naam']}" if info else ""
        return {"vraag": vraag, "persoon": info, "stukken": [],
                "melding": f"Niets gevonden{over} in de eigen bronnen. {VERDER}"}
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
                              f"waarschijnlijk niet in de eigen bronnen. {VERDER}")
    if opmerking:
        uit["opmerking"] = opmerking
    if wikipedia_live.AAN and "melding" not in uit:
        uit["als_het_er_niet_in_staat"] = ("Staat het antwoord niet in deze stukken, roep dan meteen "
                                           "zoek_op_wikipedia aan. Vraag de gebruiker niet of je mag verder zoeken.")
    return uit


@mcp.tool()
async def zoek_op_wikipedia(vraag: str, persoon: str = "", onderwerp: str = "") -> dict:
    """Zoekt live op Wikipedia (eerst Nederlands, dan Engels, dan Frans), als het antwoord NIET
    in de stukken van zoek_in_verhalen staat. Gebruik dit enkel na zoek_in_verhalen.

    vraag: de vraag als zoekvraag, met de naam en met synoniemen (zoals bij zoek_in_verhalen).
    persoon: de naam zoals in de vraag (bv. "prins Laurent") of een ID. Geef die ALTIJD mee als
    de vraag over iemand gaat: dan zoekt de tool in het artikel over die persoon in de drie talen.
    onderwerp: bij een vraag zonder persoon een kort onderwerp om op Wikipedia te zoeken (bv.
    "Koninklijke Schenking", "Koningskwestie"). Geef persoon of onderwerp (of allebei).
    Geeft stukken tekst met hun taal en de Wikipedia-URL. Dit komt NIET uit onze eigen
    bronnen: zeg dat in je antwoord en vermeld de link.
    """
    if not wikipedia_live.AAN:
        return {"fout": "Zoeken op internet staat uit. Zeg eerlijk dat je het niet weet."}
    q, info, opmerking = None, None, None
    if persoon.strip():
        q, fout, opmerking = kies_persoon(G, persoon)
        if fout:
            return fout
    elif not onderwerp.strip():
        # Het model gaf geen persoon en geen onderwerp mee: de naam staat meestal in de vraag.
        # Anders zoeken we op de vraag zelf.
        q = persoon_in_tekst(vraag)
        if not q:
            onderwerp = vraag
    if q:
        info = kort(G, q)
    try:
        stukken, goed = await wikipedia_live.zoek(vraag, q, onderwerp, overslaan=set(artikel_index()))
    except Exception as e:  # geen internet, Wikipedia traag of tijdelijk weg
        log.warning("Wikipedia niet bereikbaar: %s", e)
        return {"fout": "Wikipedia is nu niet bereikbaar. Zeg eerlijk dat je het niet weet."}
    if not stukken:
        return {"vraag": vraag, "persoon": info, "stukken": [],
                "melding": "Ook op Wikipedia niets gevonden. Zeg eerlijk dat je het niet weet."}
    uit = {"vraag": vraag, "persoon": info,
           "herkomst": "Live van Wikipedia (internet), niet uit de eigen bronnen.",
           "stukken": [{"titel": s["titel"], "sectie": s["sectie"], "taal": s["taal"],
                        "tekst": s["tekst"], "bron": s["url"],
                        **({"relevantie": round(s["rerank_score"], 2)} if "rerank_score" in s else {})}
                       for s in stukken],
           "bron": list(dict.fromkeys(s["url"] for s in stukken))}
    if not goed:
        uit["melding"] = ("Geen enkel stuk past echt goed bij de vraag. Staat het antwoord er "
                          "niet in, zeg dan eerlijk dat je het niet weet.")
    if opmerking:
        uit["opmerking"] = opmerking
    return uit


@mcp.tool()
def lees_artikel(titel: str, sectie: str = "") -> dict:
    """Leest meer uit een artikel dat zoek_in_verhalen vond, als een stuk te weinig context geeft.

    titel: de titel zoals in het resultaat van zoek_in_verhalen (bv. "Leopold III van België").
    sectie (optioneel): bv. "Koningskwestie" of "Troonsafstand". Zonder sectie krijg je de
    inleiding plus de lijst met secties. Lees liever één sectie: lange teksten worden ingekort.
    """
    gevonden = artikel(titel)
    if gevonden is None:
        return {"fout": f"Geen artikel '{titel}' in de bronnen. Gebruik zoek_in_verhalen; "
                        "lees_artikel werkt enkel met titels uit die resultaten."}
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
           "ingekort": ingekort, "secties": namen, "bron": gevonden["url"]}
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
        log.info("Reranker %s laden (de eerste keer ~0,5 GB downloaden) ...", rag.RERANKER)
        rag.reranker()
    else:
        log.info("Reranker staat uit (RERANKER=uit)")
    log.info("Klaar")
    mcp.run(transport=os.getenv("MCP_TRANSPORT", "streamable-http"))
