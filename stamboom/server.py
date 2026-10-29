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
import logging
import os

from mcp.server.fastmcp import FastMCP

from personen import kies_persoon, kies_uit, laad_graaf, opmerking_keuze, zoek
from relaties import bepaal_relatie
from stap2_graaf import kinderen as _kinderen, ouders as _ouders, partners as _partners

# ---------- graaf inladen (één keer, bij het opstarten) ----------
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stamboom")

# uit data/stamboom.json, of met STAMBOOM_BRON=db uit Postgres (stap 5)
G, BRON = laad_graaf()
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


def _persoon(id_of_naam):
    """Naam of Q-ID -> (id, None, opmerking), of (None, foutmelding, None). Zie personen.py."""
    return kies_persoon(G, id_of_naam)


def met_opmerking(uit, *opmerkingen):
    """Voegt de opmerking(en) over een gekozen persoon toe ("'Boudewijn' is opgevat als ...")."""
    opmerkingen = [o for o in opmerkingen if o]
    if opmerkingen:
        uit["opmerking"] = " ".join(opmerkingen)
    return uit


# ---------- tools ----------
# De docstring van elke tool is de handleiding voor het taalmodel: het leest die tekst
# om te beslissen welke tool het aanroept en wat het moet meegeven.

@mcp.tool()
def zoek_persoon(naam: str) -> dict:
    """Zoekt een persoon in de stamboom op naam. Enkel nodig als je wilt weten wie er met een
    naam bedoeld kan worden; de andere tools aanvaarden zelf ook een naam.

    Werkt ook met een deel van de naam, zonder rangnummer of met kleine schrijffouten.
    Is "dubbelzinnig" true, dan passen meerdere personen even goed: vraag de gebruiker wie
    bedoeld wordt. Is er een "opmerking", vermeld die dan in je antwoord.
    """
    gevonden, scores = zoek(G, naam)
    if not gevonden:
        return {"kandidaten": [], "dubbelzinnig": False,
                "melding": f"Niemand gevonden voor '{naam}'. Deze persoon zit niet in de stamboom.",
                "bron": WIKIDATA}
    gekozen, beste = kies_uit(G, gevonden, scores)
    uit = {"kandidaten": [{**info(q), "score": scores[q]} for q in gevonden[:10]],
           "dubbelzinnig": gekozen is None, "bron": WIKIDATA}
    return met_opmerking(uit, gekozen and opmerking_keuze(G, gekozen, beste, naam))


@mcp.tool()
def ouders(persoon: str) -> dict:
    """Geeft de vader en moeder van een persoon.

    persoon: een naam zoals in de vraag (bv. "Filip", "koning Boudewijn") of een ID
    (bv. "Q12976"). Geef de naam letterlijk door: vul hem niet zelf aan.
    """
    q, fout, opm = _persoon(persoon)
    if fout:
        return fout
    lijst = _ouders(G, q)
    return met_opmerking({"persoon": info(q, wiki=True),
                          "ouders": [{**info(o), "rol": rol(o, "vader", "moeder", "ouder")} for o in lijst],
                          "bron": [f"{naam(o)} is ouder van {naam(q)} ({WIKIDATA})" for o in lijst]}, opm)


@mcp.tool()
def kinderen(persoon: str) -> dict:
    """Geeft alle kinderen (zonen en dochters) van een persoon, van oud naar jong.

    persoon: een naam zoals in de vraag (bv. "Filip", "koning Boudewijn") of een ID
    (bv. "Q12976"). Geef de naam letterlijk door: vul hem niet zelf aan.
    """
    q, fout, opm = _persoon(persoon)
    if fout:
        return fout
    lijst = op_leeftijd(_kinderen(G, q))
    return met_opmerking({"persoon": info(q, wiki=True),
                          "kinderen": [{**info(k), "rol": rol(k, "zoon", "dochter", "kind")} for k in lijst],
                          "bron": [f"{naam(q)} is ouder van {naam(k)} ({WIKIDATA})" for k in lijst]}, opm)


@mcp.tool()
def partner(persoon: str) -> dict:
    """Geeft de echtgeno(o)t(e) of partner(s) van een persoon.

    persoon: een naam zoals in de vraag (bv. "Filip", "koning Boudewijn") of een ID
    (bv. "Q12976"). Geef de naam letterlijk door: vul hem niet zelf aan.
    """
    q, fout, opm = _persoon(persoon)
    if fout:
        return fout
    lijst = op_leeftijd(_partners(G, q))
    return met_opmerking({"persoon": info(q, wiki=True),
                          "partners": [{**info(p), "rol": rol(p, "echtgenoot", "echtgenote", "partner")}
                                       for p in lijst],
                          "bron": [f"{naam(q)} is partner van {naam(p)} ({WIKIDATA})" for p in lijst]}, opm)


@mcp.tool()
def broers_zussen(persoon: str) -> dict:
    """Geeft alle broers en zussen van een persoon: iedereen met minstens één gedeelde ouder.

    Per broer of zus staat erbij of het een volle broer/zus is (beide ouders gedeeld)
    of een halfbroer/halfzus (één ouder gedeeld).

    persoon: een naam zoals in de vraag (bv. "Filip", "koning Boudewijn") of een ID
    (bv. "Q12976"). Geef de naam letterlijk door: vul hem niet zelf aan.
    """
    q, fout, opm = _persoon(persoon)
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
    return met_opmerking({"persoon": info(q, wiki=True), "broers_zussen": lijst, "bron": bron}, opm)


@mcp.tool()
def vind_relatie(persoon_x: str, persoon_y: str) -> dict:
    """Bepaalt hoe twee personen familie van elkaar zijn, ook bij verre of aangetrouwde familie.

    Gebruik dit voor vragen als "Hoe is X familie van Y?", "Wat is X voor Y?", "Is X de oom
    van Y?", of voor relaties als grootvader, neef, oudoom, schoonzus, stiefmoeder.

    "antwoorden" bevat twee vragen met hun antwoord, één per richting. Kies de vraag die
    het best lijkt op de vraag van de gebruiker en neem dat antwoord over.
    (Ook in detail: "relatie" = wat persoon_y is voor persoon_x, "omgekeerd" = wat persoon_x
    is voor persoon_y.) "andere_relaties" bevat extra manieren waarop ze familie zijn, en
    "pad" de personen ertussen. Vermeld de "toelichting" als die er is.

    persoon_x, persoon_y: namen zoals in de vraag (bv. "Filip", "Boudewijn") of ID's.
    Geef de namen letterlijk door: vul ze niet zelf aan.
    """
    x, fout, opm_x = _persoon(persoon_x)
    if fout:
        return fout
    y, fout, opm_y = _persoon(persoon_y)
    if fout:
        return fout
    uit = bepaal_relatie(G, x, y)
    if "relatie" in uit:
        # Beide richtingen als vraag en antwoord: een klein model haalt "relatie" en
        # "omgekeerd" makkelijk door elkaar, maar kan wel de vraag kiezen die op die van
        # de gebruiker lijkt.
        uit = {"antwoorden": {
            f"Wat is {naam(y)} voor {naam(x)}? / Hoe is {naam(y)} familie van {naam(x)}?":
                uit["relatie"]["zin"],
            f"Wat is {naam(x)} voor {naam(y)}? / Hoe is {naam(x)} familie van {naam(y)}?":
                uit["omgekeerd"]["zin"]},
            **uit}
    uit["x"], uit["y"] = info(x, wiki=True), info(y, wiki=True)
    uit["bron"] = [f"{regel} ({WIKIDATA})" for regel in uit.get("bron", [])]
    return met_opmerking(uit, opm_x, opm_y)


if __name__ == "__main__":
    mcp.run(transport=os.getenv("MCP_TRANSPORT", "streamable-http"))
