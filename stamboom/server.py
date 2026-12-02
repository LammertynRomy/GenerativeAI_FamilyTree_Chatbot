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
from datetime import date
import os
from typing import Literal

from mcp.server.fastmcp import FastMCP

from personen import kies_persoon, kies_uit, laad_graaf, opmerking_keuze, zoek
from relaties import SOORTEN, bepaal_relatie, familieleden as _familieleden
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


def jaren(q):
    # voluit "geboren ..." : met "1960-" las het model het geboortejaar als trouwjaar
    d = G.nodes[q]
    tekst = f"geboren {d['geboren']}" if d.get("geboren") else "geboortejaar onbekend"
    return tekst + (f", overleden {d['overleden']}" if d.get("overleden") else "")


def opsomming(delen):
    """["a", "b", "c"] -> "a, b en c" """
    return delen[0] if len(delen) == 1 else ", ".join(delen[:-1]) + f" en {delen[-1]}"


def lijst_zin(q, wat, personen, rollen):
    """Een kant-en-klare zin, bv. "Filip van België heeft 3 broers en zussen: Astrid (zus, geboren 1962), ..."

    Een klein taalmodel neemt zo'n zin betrouwbaar over, maar haalt de rollen door elkaar
    als het zelf een lijst moet samenstellen (het noemde zus Astrid een broer).
    """
    if not personen:
        return f"Over {naam(q)} staan geen {wat} in de stamboom."
    delen = [f"{naam(p)} ({r}, {jaren(p)})" for p, r in zip(personen, rollen)]
    return f"{naam(q)} heeft {len(personen)} {wat}: {opsomming(delen)}."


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
    rollen = [rol(o, "vader", "moeder", "ouder") for o in lijst]
    return met_opmerking({"samenvatting": lijst_zin(q, "ouders in de stamboom", lijst, rollen),
                          "persoon": info(q, wiki=True),
                          "ouders": [{**info(o), "rol": r} for o, r in zip(lijst, rollen)],
                          "bron": [f"{naam(o)} is ouder van {naam(q)} ({WIKIDATA})" for o in lijst]}, opm)


@mcp.tool()
def kinderen(persoon: str, met: str = "") -> dict:
    """Geeft alle kinderen (zonen en dochters) van een persoon, van oud naar jong, met bij
    elk kind de andere ouder.

    persoon: een naam zoals in de vraag (bv. "Filip", "koning Boudewijn") of een ID
    (bv. "Q12976"). Geef de naam letterlijk door: vul hem niet zelf aan.
    met (optioneel): de andere ouder, voor vragen als "Welke kinderen had Leopold I met
    Louise Marie?". Dan komen enkel hun gemeenschappelijke kinderen terug.
    """
    q, fout, opm = _persoon(persoon)
    if fout:
        return fout
    lijst = op_leeftijd(_kinderen(G, q))
    andere = None
    if met.strip():
        # Eerst zoeken tussen de partners en de andere ouders van zijn of haar kinderen:
        # "Louise Marie" past op 4 personen, maar maar op één partner van Leopold I.
        kring = set(_partners(G, q)) | {o for k in lijst for o in _ouders(G, k)} - {q}
        gevonden, scores = zoek(G, met)
        in_kring = [g for g in gevonden if g in kring]
        if in_kring and sum(scores[g] == scores[in_kring[0]] for g in in_kring) == 1:
            andere, fout, opm_met = in_kring[0], None, None
        else:
            andere, fout, opm_met = _persoon(met)
        if fout or andere not in kring:
            # Geen (eenduidige) andere ouder: dan alle kinderen, met bij elk zijn andere ouder.
            # Een fout teruggeven liet het model besluiten dat er geen kinderen waren.
            opm_met = (f"'{met}' is geen andere ouder van kinderen van {naam(q)}; "
                       "hieronder staan alle kinderen met hun andere ouder.")
            andere = None
        opm = " ".join(o for o in (opm, opm_met) if o) or None
        if andere:
            lijst = [k for k in lijst if andere in _ouders(G, k)]

    def andere_ouder(k):
        return [o for o in _ouders(G, k) if o != q]

    rollen = []
    for k in lijst:
        r = rol(k, "zoon", "dochter", "kind")
        if not andere and andere_ouder(k):
            # "met wie" staat erbij: anders verzon het model de andere ouder
            r += " van " + " en ".join(naam(o) for o in andere_ouder(k))
        rollen.append(r)
    if andere:
        if lijst:
            delen = [f"{naam(k)} ({r}, {jaren(k)})" for k, r in zip(lijst, rollen)]
            zin = (f"{naam(q)} en {naam(andere)} hebben {len(lijst)} kinderen samen: "
                   f"{opsomming(delen)}.")
        else:
            zin = f"{naam(q)} en {naam(andere)} hebben geen gemeenschappelijke kinderen in de stamboom."
    else:
        zin = lijst_zin(q, "kinderen", lijst, rollen)
    return met_opmerking({"samenvatting": zin,
                          "persoon": info(q, wiki=True),
                          "kinderen": [{**info(k), "rol": rol(k, "zoon", "dochter", "kind"),
                                        "andere_ouder": [info(o) for o in andere_ouder(k)]}
                                       for k in lijst],
                          "bron": [f"{naam(o)} is ouder van {naam(k)} ({WIKIDATA})"
                                   for k in lijst for o in _ouders(G, k)]}, opm)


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
    rollen = [rol(p, "echtgenoot", "echtgenote", "partner") for p in lijst]
    zin = lijst_zin(q, "partners", lijst, rollen)
    if len(lijst) > 1:
        zin += (" Volgorde op geboortejaar van de partner, niet op trouwdatum: voor de trouwdata"
                " en de volgorde van de huwelijken is er de tool partners (wikidata-server).")
    return met_opmerking({"samenvatting": zin,
                          "persoon": info(q, wiki=True),
                          "partners": [{**info(p), "rol": r} for p, r in zip(lijst, rollen)],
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
    zin = lijst_zin(q, "broers en zussen", [s["id"] for s in lijst], [s["rol"] for s in lijst])
    return met_opmerking({"samenvatting": zin, "persoon": info(q, wiki=True),
                          "broers_zussen": lijst, "bron": bron}, opm)


Soort = Literal[tuple(SOORTEN)]


@mcp.tool()
def familieleden(persoon: str, soort: Soort) -> dict:
    """Geeft alle familieleden van één soort: grootouders, overgrootouders, kleinkinderen,
    achterkleinkinderen, ooms en tantes, neven en nichten, schoonouders, schoonkinderen,
    schoonbroers en schoonzussen, stiefouders of stiefkinderen.

    Gebruik dit bv. voor "Wie zijn de grootouders van X?" of "Wie is de schoonvader van X?"
    (soort "schoonouders"). Voor ouders, kinderen, partners en broers/zussen zijn er aparte tools.

    persoon: een naam zoals in de vraag (bv. "Filip", "koning Boudewijn") of een ID
    (bv. "Q12976"). Geef de naam letterlijk door: vul hem niet zelf aan.
    """
    q, fout, opm = _persoon(persoon)
    if fout:
        return fout
    gevonden = _familieleden(G, q, soort)
    bron = list(dict.fromkeys(f"{regel} ({WIKIDATA})" for f in gevonden for regel in f["bron"]))
    return met_opmerking({
        "samenvatting": lijst_zin(q, soort, [f["id"] for f in gevonden], [f["term"] for f in gevonden]),
        "persoon": info(q, wiki=True),
        "familieleden": [{**info(f["id"]), "rol": f["term"], "uitleg": f["uitleg"],
                          "via": [p["naam"] for p in f["pad"][1:-1]]} for f in gevonden],
        "bron": bron}, opm)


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


@mcp.tool()
def leeftijd(persoon: str, jaar: int | None = None) -> dict:
    """Berekent hoe oud iemand is, werd of was, op basis van de jaartallen (geboortejaar en
    sterfjaar uit de stamboom). Reken een leeftijd NOOIT zelf uit: gebruik altijd deze tool.

    Gebruik dit voor "Hoe oud is X?", "Hoe oud werd X?", "Op welke leeftijd stierf X?" en
    "Hoe oud was X in 1951?". Voor "hoe oud was X toen ..." zoek je eerst het jaartal op
    (bv. met ambten: wanneer werd X koning) en geef je dat jaar mee.
    persoon: de naam zoals in de vraag of een ID. jaar: optioneel, het jaar waarin; leeg = nu.
    Enkel jaartallen (jaar min geboortejaar), geen exacte datums. Neem de "samenvatting" over.
    """
    q, fout, opm = _persoon(persoon)
    if fout:
        return fout
    d = G.nodes[q]
    geboren, overleden = d.get("geboren"), d.get("overleden")
    if not geboren:
        return {"fout": f"Het geboortejaar van {naam(q)} staat niet in de stamboom, dus de leeftijd "
                        "is niet te berekenen. Zeg dat."}
    hij = rol(q, "hij", "zij", "die persoon")
    nu = date.today().year
    if jaar is None and overleden:
        tekst = f"{naam(q)} werd {overleden - geboren} jaar ({geboren}–{overleden})."
        uit = {"leeftijd": overleden - geboren, "in_jaar": overleden, "overleden": True}
    elif jaar is None:
        tekst = f"{naam(q)} is {nu - geboren} jaar (geboren in {geboren})."
        uit = {"leeftijd": nu - geboren, "in_jaar": nu, "overleden": False}
    elif jaar < geboren:
        tekst = f"In {jaar} was {naam(q)} nog niet geboren ({hij} is geboren in {geboren})."
        uit = {"leeftijd": None, "in_jaar": jaar}
    elif overleden and jaar > overleden:
        tekst = (f"In {jaar} leefde {naam(q)} niet meer: {hij} werd {overleden - geboren} jaar "
                 f"({geboren}–{overleden}).")
        uit = {"leeftijd": None, "in_jaar": jaar, "overleden": True}
    else:
        tekst = f"In {jaar} was {naam(q)} {jaar - geboren} jaar (geboren in {geboren})."
        uit = {"leeftijd": jaar - geboren, "in_jaar": jaar}
    return met_opmerking({"persoon": info(q), **uit, "geboren": geboren, "overleden": overleden,
                          "samenvatting": tekst,
                          "bron": f"Geboorte- en sterfjaar uit de stamboom ({BRON}, uit Wikidata)"}, opm)


if __name__ == "__main__":
    mcp.run(transport=os.getenv("MCP_TRANSPORT", "streamable-http"))
