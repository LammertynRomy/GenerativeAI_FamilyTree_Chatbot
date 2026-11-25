"""Punt 1 (extern): de wikidata-MCP-server, met trouwdata en ambten (opvolging) uit Wikidata.

Deze server is zelf een MCP-CLIENT van een externe MCP-server: de officiële Wikidata-MCP
van Wikimedia Deutschland (https://wd-mcp.wmcloud.org/mcp/, zie
https://www.wikidata.org/wiki/Wikidata:MCP). Zo gebruiken we een MCP-server van iemand anders.

    agent ──► wikidata-MCP (deze server, 4 tools) ──► Wikidata-MCP van Wikimedia (extern)

Waarom niet de agent rechtstreeks met de externe server laten praten? Die heeft algemene
tools (search_items, execute_sparql ...): het model moet dan zelf Wikidata-ID's, P-codes
en SPARQL kiezen. Een klein model (qwen3:8b) doet dat onbetrouwbaar. Hier kiezen wij de
vragen vast (P26 huwelijkspartner, P39 ambt, P97 adellijke titel, P69 opleiding en P106
beroep met get_statement_values, en één vaste SPARQL-vraag met execute_sparql) met de ID's
uit de stamboom, en het model krijgt enkel een kant-en-klare zin terug.

Wat de stamboom niet heeft en Wikidata wel:
- partners(persoon): met wie, wanneer en waar iemand trouwde, in welke volgorde, tot wanneer.
  Zo is "de eerste vrouw van Leopold I" niet langer een gok op geboortejaar.
- ambten(persoon): koning, hertog van Brabant ... met begin, einde, voorganger en opvolger.
  Zo kan de agent "wie werd koning na Boudewijn?" beantwoorden.
- koningen(): de rij koningen der Belgen, voor "wie was de eerste koning?".
- opleiding_en_beroep(persoon): scholen, studies en diploma's (P69) en beroepen (P106),
  voor "wat heeft X gestudeerd?".

Guardrail: enkel personen uit de stamboom (naam of ID via dezelfde naamlogica als de
andere servers). Andere Wikidata-items kan de agent via deze server niet opvragen.

Cache: elk antwoord van de externe server wordt bewaard in data/wikidata_cache.json.
Eerst kijken we in de cache (meteen klaar); enkel wat er niet in staat, vragen we live op
(1 tot 3 s) en komt er daarna bij. Zo werkt het ook zonder wifi tijdens de demo.
Met WIKIDATA_MODUS=cache wordt de externe server nooit aangesproken (herhaalbare evaluatie).
De cache vullen of bijwerken met de nieuwste gegevens van Wikidata, voor alle personen:
    docker compose run --rm wikidata python wikidata/server.py --cache-vullen

De server luistert op poort 8002 (endpoint /mcp); andere containers bereiken hem via
http://wikidata:8002/mcp.
"""
import asyncio
import json
import logging
import os
import re
import sys
from datetime import date
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp import FastMCP

HOOFDMAP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOOFDMAP / "stamboom"))  # personen.py: namen opzoeken

from personen import kies_persoon, laad_graaf  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("wikidata")

EXTERN = os.getenv("WIKIDATA_MCP_URL", "https://wd-mcp.wmcloud.org/mcp/")
MODUS = os.getenv("WIKIDATA_MODUS", "live")      # "live" (eerst de cache, wat ontbreekt live) of "cache"
TIJDSLIMIET = 15                                   # seconden voor de externe server
CACHE = HOOFDMAP / "data" / "wikidata_cache.json"

G, _ = laad_graaf()
mcp = FastMCP("wikidata", host="0.0.0.0", port=8002)


# ---------- de externe Wikidata-MCP aanspreken ----------
def lees_cache():
    return json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}


def schrijf_cache(cache):
    CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")


def bijwerken(cache, nieuw):
    """Zet de nieuwe teksten {sleutel: tekst} in de cache. Enkel wat echt veranderd is (of
    nieuw is) krijgt de datum van vandaag: "opgehaald" betekent dus "laatst gewijzigd".
    Geeft True terug als er iets veranderd is, zodat het bestand anders onaangeroerd blijft."""
    veranderd = {s: t for s, t in nieuw.items() if cache.get(s, {}).get("tekst") != t}
    cache.update({s: {"tekst": t, "opgehaald": date.today().isoformat()} for s, t in veranderd.items()})
    return bool(veranderd)


def uitspraak_aanroep(q, p):
    """De aanroep van de externe tool get_statement_values voor persoon q en eigenschap p."""
    return f"{q}/{p}", "get_statement_values", {"entity_id": q, "property_id": p, "lang": "nl"}


async def _live(aanroepen):
    """Doet meerdere aanroepen [(sleutel, tool, argumenten)] in één verbinding met de externe
    server. Geeft {sleutel: tekst} terug.

    "No statement found ..." (Wikidata weet er niets over) bewaren we als lege tekst: ook dat
    is een antwoord, zodat de server offline "geen huwelijk" kan zeggen in plaats van een fout.
    """
    uit = {}
    async with streamablehttp_client(EXTERN, timeout=TIJDSLIMIET) as (lees, schrijf, _):
        async with ClientSession(lees, schrijf) as sessie:
            await sessie.initialize()
            for sleutel, tool, argumenten in aanroepen:
                res = await sessie.call_tool(tool, argumenten)
                tekst = "".join(getattr(b, "text", "") for b in res.content)
                if res.isError:
                    raise RuntimeError(tekst[:200])
                uit[sleutel] = "" if tekst.startswith("No statement found") else tekst
    return uit


async def opvragen(aanroepen):
    """De teksten van de externe server: eerst uit de cache, enkel wat ontbreekt live.

    Een live aanroep kost 1 tot 3 seconden (een nieuwe verbinding met Wikimedia); de cache is
    meteen klaar. Wat al in de cache staat, vragen we dus niet opnieuw op. Nieuwere gegevens
    van Wikidata komen erbij met --cache-vullen (zie bovenaan).

    aanroepen: [(sleutel, tool, argumenten)]. Geeft ({sleutel: tekst}, herkomst) terug;
    herkomst is "live" (iets moest live opgevraagd worden) of "cache" (alles uit de cache).
    """
    cache = lees_cache()
    ontbreekt = [a for a in aanroepen if a[0] not in cache]
    if not ontbreekt:
        return {s: cache[s]["tekst"] for s, _, _ in aanroepen}, "cache"
    if MODUS == "cache":
        raise ConnectionError("Deze gegevens staan niet in de cache (WIKIDATA_MODUS=cache: niet live opgevraagd).")
    try:
        nieuw = await asyncio.wait_for(_live(ontbreekt), TIJDSLIMIET + 5)
    except Exception as e:  # geen internet, server traag of tijdelijk weg
        log.warning("Externe Wikidata-MCP niet bereikbaar (%s)", e)
        raise ConnectionError("De externe Wikidata-MCP is niet bereikbaar en deze gegevens staan "
                              "niet in de cache.") from e
    if bijwerken(cache, nieuw):
        schrijf_cache(cache)
    return {s: cache[s]["tekst"] for s, _, _ in aanroepen}, "live"


async def uitspraken(q, eigenschappen):
    """De teksten van de externe server voor persoon q, per eigenschap: ({P-code: tekst}, herkomst)."""
    teksten, herkomst = await opvragen([uitspraak_aanroep(q, p) for p in eigenschappen])
    return {p: teksten[f"{q}/{p}"] for p in eigenschappen}, herkomst


# ---------- de tekst van de externe server ontleden ----------
# Zo ziet een antwoord eruit (één blok per uitspraak, blokken gescheiden door een lege regel):
#   Leopold I van België (Q12971): huwelijkspartner (P26): Charlotte Augusta van Wales (Q132440)
#     Rank: normal
#     Qualifier:
#       - volgnummer (P1545): 1
#       - begindatum (P580): 2 mei 1816
#     Reference 1:
#       - vermeld in (P248): Kindred Britain (Q75653886)
KOP = re.compile(r"^(.*?) \((Q\d+)\): (.*?) \((P\d+)\): (.*)$")
KWALIFICATIE = re.compile(r"^- (.*?) \((P\d+)\): (.*)$")


def waarde(tekst):
    """'Albert II van België (Q3911)' -> {"label": ..., "id": "Q3911"}; 'None' -> None."""
    tekst = tekst.strip()
    if tekst in ("None", ""):
        return None
    m = re.fullmatch(r"(.*) \((Q\d+)\)", tekst)
    return {"label": m.group(1), "id": m.group(2)} if m else {"label": tekst, "id": None}


def ontleed(tekst):
    """Maakt van de tekst een lijst uitspraken: {"eigenschap", "waarde", "rang", "kwalificaties"}.

    kwalificaties: {P-code: [waarden]}. Bronvermeldingen (Reference) laten we weg.
    """
    uit = []
    for blok in re.split(r"\n\s*\n", tekst.strip()):
        regels = [r.strip() for r in blok.splitlines() if r.strip()]
        kop = KOP.match(regels[0]) if regels else None
        if not kop:
            continue
        uitspraak = {"eigenschap": kop.group(4), "waarde": waarde(kop.group(5)),
                     "rang": "normal", "kwalificaties": {}}
        in_kwalificaties = False
        for r in regels[1:]:
            if r.startswith("Rank:"):
                uitspraak["rang"] = r.split(":", 1)[1].strip()
            elif r.startswith("Qualifier"):
                in_kwalificaties = True
            elif r.startswith("Reference"):
                in_kwalificaties = False
            elif in_kwalificaties and (m := KWALIFICATIE.match(r)):
                uitspraak["kwalificaties"].setdefault(m.group(2), []).append(waarde(m.group(3)))
        uit.append(uitspraak)
    return [u for u in uit if u["rang"] != "deprecated" and u["waarde"]]


MAANDEN = {"jan": 1, "feb": 2, "maa": 3, "mrt": 3, "apr": 4, "mei": 5, "jun": 6,
           "jul": 7, "aug": 8, "sep": 9, "okt": 10, "nov": 11, "dec": 12}


def datum_sleutel(tekst):
    """'2 mei 1816' -> (1816, 5, 2), '1994' -> (1994, 0, 0), None -> (9999, 0, 0), om te sorteren."""
    if not tekst:
        return (9999, 0, 0)
    jaren = re.findall(r"\d{3,4}", tekst)
    jaar = int(jaren[-1]) if jaren else 9999
    dag = re.match(r"(\d{1,2}) ", tekst)
    maand = next((n for k, n in MAANDEN.items() if re.search(rf"\b{k}", tekst.lower())), 0)
    return (jaar, maand, int(dag.group(1)) if dag else 0)


# Heeft een item geen Nederlandse naam, dan geeft Wikidata een naam in een andere taal
# ("Duc en Saxònia", "princ sasko-kobursko-saalfeldský"). Letters die in het Nederlands niet
# voorkomen, verraden dat; zo'n titel laten we weg.
NIET_NEDERLANDS = re.compile(r"[^\w\s'’().,-]|[òùìýřšžčćłąęőűåøæñ]", re.IGNORECASE)


def nederlands(label):
    return not NIET_NEDERLANDS.search(label)


def kwal(uitspraak, p):
    """De eerste waarde van kwalificatie p als tekst, of None."""
    w = (uitspraak["kwalificaties"].get(p) or [None])[0]
    return w["label"] if w else None


def kwal_persoon(uitspraak, p):
    """De persoon in kwalificatie p (bv. voorganger), met de naam uit de stamboom als die er is."""
    w = (uitspraak["kwalificaties"].get(p) or [None])[0]
    return persoon_van(w) if w else None


def persoon_van(w):
    if w["id"] in G:
        return {"id": w["id"], "naam": G.nodes[w["id"]]["naam"]}
    return {"id": w["id"], "naam": w["label"], "niet_in_stamboom": True}


def naam(q):
    return G.nodes[q]["naam"]


def einde_door(uitspraak, q, partner):
    """Waardoor het huwelijk eindigde. Wikidata zegt "dood van echtgenoot" zonder te zeggen
    wie van de twee stierf; dat leiden we af uit de sterfjaren in de stamboom."""
    reden = kwal(uitspraak, "P1534")
    if not reden or not re.search(r"dood|overl", reden.lower()):
        return reden
    jaar = datum_sleutel(kwal(uitspraak, "P582"))[0]
    gestorven = [n for n, i in ((partner["naam"], partner["id"]), (naam(q), q))
                 if i in G and G.nodes[i].get("overleden") == jaar]
    return f"overlijden van {gestorven[0]}" if len(gestorven) == 1 else "overlijden van een van beiden"


def bron(q, p, herkomst):
    wanneer = "live opgevraagd" if herkomst == "live" else "uit de cache, eerder opgehaald"
    return f"Wikidata via de Wikidata-MCP van Wikimedia ({wanneer}): https://www.wikidata.org/wiki/{q}#{p}"


def met_opmerking(uit, opmerking):
    return {"opmerking": opmerking, **uit} if opmerking else uit


# ---------- tools ----------
@mcp.tool()
async def partners(persoon: str) -> dict:
    """Met wie, wanneer en waar iemand trouwde, en in welke volgorde (eerste, tweede ... huwelijk).

    Gebruik dit voor: "wie is de partner (echtgenoot, echtgenote, man, vrouw) van X",
    "met wie was X getrouwd", trouwdatum, "wanneer trouwde X", "waar trouwde X",
    "de eerste/tweede vrouw (of man) van X", "hoeveel keer was X getrouwd".
    Gegevens uit Wikidata (via de externe Wikidata-MCP), niet uit de stamboom.

    persoon: de naam zoals in de vraag (geef ze letterlijk door) of een Wikidata-ID.
    """
    q, fout, opm = kies_persoon(G, persoon)
    if fout:
        return fout
    try:
        teksten, herkomst = await uitspraken(q, ["P26"])
    except ConnectionError as e:
        return {"fout": str(e)}
    lijst = []
    for u in ontleed(teksten["P26"]):
        partner = persoon_van(u["waarde"])
        lijst.append({"partner": partner, "getrouwd_op": kwal(u, "P580"), "plaats": kwal(u, "P2842"),
                      "einde": kwal(u, "P582"), "einde_door": einde_door(u, q, partner),
                      "volgnummer": kwal(u, "P1545")})
    lijst.sort(key=lambda h: (datum_sleutel(h["getrouwd_op"]), h["volgnummer"] or "9"))
    for i, h in enumerate(lijst, 1):
        h["huwelijk"] = i

    def zin(h):
        stukken = [h["partner"]["naam"]]
        if h["getrouwd_op"]:
            stukken.append(f"op {h['getrouwd_op']}")
        if h["plaats"]:
            stukken.append(f"in {h['plaats']}")
        if h["einde"]:
            stukken.append(f"(tot {h['einde']}" + (f", {h['einde_door']})" if h["einde_door"] else ")"))
        return " ".join(stukken)

    if not lijst:
        samenvatting = f"Wikidata vermeldt geen huwelijk van {naam(q)}."
    elif len(lijst) == 1:
        samenvatting = f"{naam(q)} trouwde met {zin(lijst[0])}."
    else:
        rangwoord = ["eerste", "tweede", "derde", "vierde", "vijfde"]
        delen = [f"{rangwoord[i] if i < 5 else str(i + 1) + 'e'} huwelijk met {zin(h)}"
                 for i, h in enumerate(lijst)]
        samenvatting = f"{naam(q)} trouwde {len(lijst)} keer: " + "; ".join(delen) + "."
    if any(not h["getrouwd_op"] for h in lijst):
        samenvatting += " Van sommige huwelijken staat geen datum in Wikidata."
    uit = {"persoon": {"id": q, "naam": naam(q)}, "samenvatting": samenvatting,
           "huwelijken": lijst, "bron": bron(q, "P26", herkomst)}
    return met_opmerking(uit, opm)


@mcp.tool()
async def ambten(persoon: str) -> dict:
    """De ambten en titels van iemand (bv. Koning der Belgen, Hertog van Brabant), met
    begin- en einddatum, voorganger en opvolger.

    Gebruik dit voor: "wanneer werd X koning", "hoelang was X koning", "wie volgde X op",
    "wie was koning voor/na X", "was X hertog van Brabant", "welke titels had X".
    Gegevens uit Wikidata (via de externe Wikidata-MCP), niet uit de stamboom.

    persoon: de naam zoals in de vraag (geef ze letterlijk door) of een Wikidata-ID.
    """
    q, fout, opm = kies_persoon(G, persoon)
    if fout:
        return fout
    try:
        teksten, herkomst = await uitspraken(q, ["P39", "P97"])
    except ConnectionError as e:
        return {"fout": str(e)}
    per_ambt = {}  # zelfde ambt als ambt (P39) én als titel (P97): samenvoegen
    for p in ("P39", "P97"):
        for u in ontleed(teksten[p]):
            if not nederlands(u["waarde"]["label"]):
                continue
            sleutel = (u["waarde"]["label"].lower(), kwal(u, "P580"))
            nieuw = {"ambt": u["waarde"]["label"], "van": kwal(u, "P580"), "tot": kwal(u, "P582"),
                     "voorganger": kwal_persoon(u, "P1365"), "opvolger": kwal_persoon(u, "P1366"),
                     "geen_voorganger": "P1365" in u["kwalificaties"] and not kwal(u, "P1365")}
            oud = per_ambt.setdefault(sleutel, nieuw)
            for veld, w in nieuw.items():
                oud[veld] = oud[veld] or w
    lijst = sorted(per_ambt.values(), key=lambda a: datum_sleutel(a["van"]))

    def zin(a):
        z = a["ambt"]
        if a["van"] and a["tot"]:
            z += f" van {a['van']} tot {a['tot']}"
        elif a["van"]:
            z += f" vanaf {a['van']}"
        elif a["tot"]:
            z += f" tot {a['tot']}"
        if a["voorganger"]:
            z += f"; voorganger: {a['voorganger']['naam']}"
        elif a["geen_voorganger"]:
            z += "; geen voorganger (de eerste)"
        if a["opvolger"]:
            z += f"; opvolger: {a['opvolger']['naam']}"
        return z

    if lijst:
        samenvatting = f"Ambten en titels van {naam(q)} volgens Wikidata: " + ". ".join(map(zin, lijst)) + "."
    else:
        samenvatting = f"Wikidata vermeldt geen ambten of titels van {naam(q)}."
    for a in lijst:
        del a["geen_voorganger"]
    uit = {"persoon": {"id": q, "naam": naam(q)}, "samenvatting": samenvatting, "ambten": lijst,
           "bron": [bron(q, "P39", herkomst), bron(q, "P97", herkomst)]}
    return met_opmerking(uit, opm)


@mcp.tool()
async def opleiding_en_beroep(persoon: str) -> dict:
    """Waar iemand naar school ging of studeerde (school, hogeschool, universiteit, militaire
    school, met studierichting, diploma en jaren) en welke beroepen iemand had.

    Gebruik dit voor: "wat heeft X gestudeerd", "welke studies/opleiding deed X", "naar welke
    school ging X", "welk diploma heeft X", "wat was het beroep van X", "wat deed X voor werk".
    Gegevens uit Wikidata (via de externe Wikidata-MCP). Wikidata is niet altijd volledig:
    zoek voor meer uitleg ook in de verhalen.

    persoon: de naam zoals in de vraag (geef ze letterlijk door) of een Wikidata-ID.
    """
    q, fout, opm = kies_persoon(G, persoon)
    if fout:
        return fout
    try:
        teksten, herkomst = await uitspraken(q, ["P69", "P106"])
    except ConnectionError as e:
        return {"fout": str(e)}
    opleidingen = []
    for u in ontleed(teksten["P69"]):
        opleidingen.append({"instelling": u["waarde"]["label"], "studierichting": kwal(u, "P812"),
                            "diploma": kwal(u, "P512"), "van": kwal(u, "P580"), "tot": kwal(u, "P582")})
    opleidingen.sort(key=lambda o: datum_sleutel(o["van"] or o["tot"]))
    beroepen = [{"beroep": u["waarde"]["label"], "van": kwal(u, "P580"), "tot": kwal(u, "P582")}
                for u in ontleed(teksten["P106"]) if nederlands(u["waarde"]["label"])]

    def zin_opleiding(o):
        z = o["instelling"]
        extra = [w for w in (o["studierichting"], o["diploma"]) if w]
        if extra:
            z += f" ({', '.join(extra)})"
        if o["van"] and o["tot"]:
            z += f" van {o['van']} tot {o['tot']}"
        elif o["tot"]:
            z += f" tot {o['tot']}"
        elif o["van"]:
            z += f" vanaf {o['van']}"
        return z

    delen = []
    if opleidingen:
        delen.append(f"Opleiding van {naam(q)} volgens Wikidata: "
                     + "; ".join(map(zin_opleiding, opleidingen)) + ".")
    else:
        delen.append(f"Wikidata vermeldt geen opleiding van {naam(q)}.")
    if beroepen:
        delen.append("Beroepen: " + ", ".join(
            b["beroep"] + (f" ({b['van']} tot {b['tot']})" if b["van"] and b["tot"] else "")
            for b in beroepen) + ".")
    uit = {"persoon": {"id": q, "naam": naam(q)}, "samenvatting": " ".join(delen),
           "opleidingen": opleidingen, "beroepen": beroepen,
           "bron": [bron(q, "P69", herkomst), bron(q, "P106", herkomst)]}
    return met_opmerking(uit, opm)


# Alle koningen der Belgen (Q13592862) met begin en einde: een vaste SPARQL-vraag voor de
# externe tool execute_sparql. Het model schrijft zelf geen SPARQL.
KONING_DER_BELGEN = "Q13592862"
KONINGEN_SPARQL = f"""SELECT ?persoon ?persoonLabel ?begin ?einde WHERE {{
  ?persoon p:P39 ?ambt . ?ambt ps:P39 wd:{KONING_DER_BELGEN} .
  OPTIONAL {{ ?ambt pq:P580 ?begin }} OPTIONAL {{ ?ambt pq:P582 ?einde }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "nl,en". }}
}} ORDER BY ?begin"""
MAANDNAMEN = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
              "september", "oktober", "november", "december"]
RANGTELWOORDEN = ["eerste", "tweede", "derde", "vierde", "vijfde", "zesde", "zevende", "achtste",
                  "negende", "tiende"]


def iso_datum(tekst):
    """'1831-07-21T00:00:00Z' -> '21 juli 1831'; leeg -> None."""
    m = re.match(r"(-?\d+)-(\d\d)-(\d\d)", tekst or "")
    return f"{int(m.group(3))} {MAANDNAMEN[int(m.group(2)) - 1]} {int(m.group(1))}" if m else None


def ontleed_tabel(tekst):
    """De uitvoer van execute_sparql (';'-gescheiden, eerste kolom een rijnummer) als lijst dicts."""
    regels = [r for r in tekst.strip().splitlines() if r.strip()]
    if not regels or ";" not in regels[0]:
        return []
    kolommen = regels[0].split(";")
    return [dict(zip(kolommen, r.split(";"))) for r in regels[1:]]


@mcp.tool()
async def koningen() -> dict:
    """De koningen der Belgen in volgorde, met het begin en einde van hun regering.

    Gebruik dit voor vragen over de rij koningen zonder één bepaalde persoon: "wie was de
    eerste (of derde) koning", "hoeveel koningen had België", "welke koningen waren er".
    Gegevens uit Wikidata (via de externe Wikidata-MCP).
    """
    try:
        teksten, herkomst = await opvragen([("koningen", "execute_sparql",
                                              {"sparql": KONINGEN_SPARQL, "K": 30})])
    except ConnectionError as e:
        return {"fout": str(e)}
    lijst = []
    for r in ontleed_tabel(teksten["koningen"]):
        persoon = persoon_van({"id": r.get("persoon"), "label": r.get("persoonLabel")})
        lijst.append({**persoon, "van": iso_datum(r.get("begin")), "tot": iso_datum(r.get("einde"))})
    lijst.sort(key=lambda k: datum_sleutel(k["van"]))

    def zin(i, k):
        rang = RANGTELWOORDEN[i] if i < len(RANGTELWOORDEN) else f"{i + 1}e"
        tijd = f"van {k['van']} tot {k['tot']}" if k["tot"] else f"sinds {k['van']}"
        return f"{rang}: {k['naam']} ({tijd})"

    samenvatting = (f"België had {len(lijst)} koningen: "
                    + "; ".join(zin(i, k) for i, k in enumerate(lijst)) + ".")
    return {"samenvatting": samenvatting,
            "koningen": [{"nummer": i, **k} for i, k in enumerate(lijst, 1)],
            "bron": bron(KONING_DER_BELGEN, "P39", herkomst).replace(
                f"wiki/{KONING_DER_BELGEN}#P39", f"wiki/{KONING_DER_BELGEN}")}


# ---------- de cache vooraf vullen ----------
async def cache_vullen():
    """Haalt P26, P39, P97, P69 en P106 op voor alle personen uit de stamboom, plus de koningen
    (enkele minuten)."""
    cache = lees_cache()
    aanroepen = [uitspraak_aanroep(q, p) for q in G for p in ("P26", "P39", "P97", "P69", "P106")]
    aanroepen.append(("koningen", "execute_sparql", {"sparql": KONINGEN_SPARQL, "K": 30}))
    for i in range(0, len(aanroepen), 30):  # per 30 in één verbinding
        if bijwerken(cache, await _live(aanroepen[i:i + 30])):
            schrijf_cache(cache)
        log.info("%d/%d opgehaald", min(i + 30, len(aanroepen)), len(aanroepen))


if __name__ == "__main__":
    if "--cache-vullen" in sys.argv:
        asyncio.run(cache_vullen())
    else:
        log.info("Extern: %s (modus %s); cache: %d items", EXTERN, MODUS, len(lees_cache()))
        mcp.run(transport="streamable-http")
