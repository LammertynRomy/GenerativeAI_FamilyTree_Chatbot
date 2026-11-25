"""Tests voor de wikidata-MCP-server (trouwdata, ambten en opvolging).

Zonder internet: in plaats van de externe Wikidata-MCP aan te spreken, geven we de tools
echte antwoorden van die server die we vooraf bewaard hebben (VOORBEELDEN hieronder).

Draaien:  docker compose run --rm wikidata pytest tests/test_wikidata_server.py -v
"""
import asyncio
import importlib.util
from pathlib import Path

import pytest

PAD = Path(__file__).resolve().parent.parent / "wikidata" / "server.py"
spec = importlib.util.spec_from_file_location("wikidata_server", PAD)
wd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wd)

LEOPOLD_I, BOUDEWIJN, ASTRID_VAN_ZWEDEN = "Q12971", "Q12976", "Q230238"

# echte antwoorden van get_statement_values (ingekort: zonder de meeste bronvermeldingen)
VOORBEELDEN = {
    f"{BOUDEWIJN}/P69": """Boudewijn I van België (Q12976): opleiding gevolgd aan (P69): Koninklijke Militaire School (Q1515214)
  Rank: normal
  Qualifier:
    - begindatum (P580): 1950
    - einddatum (P582): 1951
    - studierichting (P812): krijgskunde (Q1)
  Reference 1:
    - vermeld in (P248): iets (Q2)

Boudewijn I van België (Q12976): opleiding gevolgd aan (P69): Collège Saint-Michel (Q2983669)
  Rank: normal""",
    f"{BOUDEWIJN}/P106": """Boudewijn I van België (Q12976): beroep (P106): monarch (Q116)
  Rank: normal""",
    f"{LEOPOLD_I}/P69": "",
    f"{LEOPOLD_I}/P106": "",
    f"{LEOPOLD_I}/P26": """Leopold I van België (Q12971): huwelijkspartner (P26): Louise Marie van Orléans (Q72795)
  Rank: normal
  Qualifier:
    - volgnummer (P1545): 2
    - begindatum (P580): 9 aug 1832
    - huwelijkslocatie (P2842): Compiègne (Q180871)
    - einddatum (P582): 11 okt 1850
    - oorzaak van einde (P1534): dood van echtgenoot (Q24037741)
  Reference 1:
    - vermeld in (P248): Kindred Britain (Q75653886)

Leopold I van België (Q12971): huwelijkspartner (P26): Charlotte Augusta van Wales (Q132440)
  Rank: normal
  Qualifier:
    - volgnummer (P1545): 1
    - begindatum (P580): 2 mei 1816
    - huwelijkslocatie (P2842): Carlton House (Q1043440)
    - einddatum (P582): 6 nov 1817
    - oorzaak van einde (P1534): dood van echtgenoot (Q24037741)""",
    f"{BOUDEWIJN}/P39": """Boudewijn I van België (Q12976): ambt (P39): Koning der Belgen (Q13592862)
  Rank: normal
  Qualifier:
    - begindatum (P580): 17 jul 1951
    - einddatum (P582): 31 jul 1993
    - vervangt (P1365): Leopold III van België (Q12973)
    - vervangen door (P1366): Albert II van België (Q3911)""",
    f"{BOUDEWIJN}/P97": """Boudewijn I van België (Q12976): adellijke titel (P97): Hertog van Brabant (Q2058509)
  Rank: normal
  Qualifier:
    - begindatum (P580): 23 feb 1934
    - einddatum (P582): 17 jul 1951

Boudewijn I van België (Q12976): adellijke titel (P97): Koning der Belgen (Q13592862)
  Rank: normal
  Qualifier:
    - begindatum (P580): 17 jul 1951

Boudewijn I van België (Q12976): adellijke titel (P97): Duc en Saxònia (Q122601037)
  Rank: normal""",
    f"{LEOPOLD_I}/P39": """Leopold I van België (Q12971): ambt (P39): Koning der Belgen (Q13592862)
  Rank: normal
  Qualifier:
    - begindatum (P580): 21 jul 1831
    - einddatum (P582): 10 dec 1865
    - vervangt (P1365): None
    - vervangen door (P1366): Leopold II van België (Q12967)""",
    f"{LEOPOLD_I}/P97": "",                       # "No statement found": als lege tekst bewaard
    "koningen": """;persoon;persoonLabel;begin;einde
0;Q12971;Leopold I van België;1831-07-21T00:00:00Z;1865-12-10T00:00:00Z
1;Q12967;Leopold II van België;1865-12-17T00:00:00Z;1909-12-17T00:00:00Z
2;Q55008046;Albert I van België;1909-12-23T00:00:00Z;1934-02-17T00:00:00Z
3;Q12973;Leopold III van België;1934-02-23T00:00:00Z;1951-07-16T00:00:00Z
4;Q12976;Boudewijn I van België;1951-07-17T00:00:00Z;1993-07-31T00:00:00Z
5;Q3911;Albert II van België;1993-08-09T00:00:00Z;2013-07-21T00:00:00Z
6;Q155004;Filip van België;2013-07-21T00:00:00Z;""",
}


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """De externe server is 'niet bereikbaar'; de cache bevat de voorbeelden."""
    async def geen_internet(aanroepen):
        raise OSError("geen internet")
    monkeypatch.setattr(wd, "_live", geen_internet)
    monkeypatch.setattr(wd, "CACHE", tmp_path / "cache.json")
    wd.schrijf_cache({s: {"tekst": t, "opgehaald": "2026-11-18"} for s, t in VOORBEELDEN.items()})


@pytest.fixture
def live(monkeypatch, tmp_path):
    """De externe server antwoordt met de voorbeelden."""
    async def nep_extern(aanroepen):
        return {sleutel: VOORBEELDEN[sleutel] for sleutel, _, _ in aanroepen}
    monkeypatch.setattr(wd, "_live", nep_extern)
    monkeypatch.setattr(wd, "CACHE", tmp_path / "cache.json")


def run(coro):
    return asyncio.run(coro)


# ---------- ontleden ----------
def test_ontleed_kwalificaties():
    uit = wd.ontleed(VOORBEELDEN[f"{BOUDEWIJN}/P39"])
    assert len(uit) == 1
    assert uit[0]["waarde"] == {"label": "Koning der Belgen", "id": "Q13592862"}
    assert wd.kwal(uit[0], "P580") == "17 jul 1951"
    assert uit[0]["kwalificaties"]["P1366"][0]["id"] == "Q3911"


def test_datum_sleutel():
    assert wd.datum_sleutel("2 mei 1816") == (1816, 5, 2)
    assert wd.datum_sleutel("11 okt 1850") == (1850, 10, 11)
    assert wd.datum_sleutel("1994") == (1994, 0, 0)
    assert wd.datum_sleutel(None) > wd.datum_sleutel("2026")


# ---------- partners ----------
def test_partners_in_volgorde_van_trouwdatum(live):
    uit = run(wd.partners("Leopold I"))
    # in het antwoord van Wikidata staat Louise Marie eerst, maar ze was de tweede vrouw
    assert [h["partner"]["id"] for h in uit["huwelijken"]] == ["Q132440", "Q72795"]
    assert uit["huwelijken"][0]["getrouwd_op"] == "2 mei 1816"
    assert uit["samenvatting"].startswith(
        "Leopold I van België trouwde 2 keer: eerste huwelijk met Charlotte Augusta van Wales op 2 mei 1816")
    assert "live opgevraagd" in uit["bron"]


def test_wie_overleed_er(live):
    # "dood van echtgenoot" zegt niet wie stierf: Charlotte stierf in 1817, Leopold pas in 1865
    uit = run(wd.partners("Leopold I"))
    assert uit["huwelijken"][0]["einde_door"] == "overlijden van Charlotte Augusta van Wales"


def test_partners_uit_cache_zonder_internet(offline):
    uit = run(wd.partners(LEOPOLD_I))
    assert len(uit["huwelijken"]) == 2
    assert "uit de cache" in uit["bron"]


def test_zonder_internet_en_zonder_cache(offline):
    assert "fout" in run(wd.partners(ASTRID_VAN_ZWEDEN))


# ---------- eerst de cache, enkel wat ontbreekt live ----------
def test_cache_eerst_zonder_live_aanroep(live, monkeypatch):
    run(wd.partners(LEOPOLD_I))                          # eerste keer: live, daarna in de cache
    gevraagd = []

    async def tel(aanroepen):
        gevraagd.extend(s for s, _, _ in aanroepen)
        return {s: VOORBEELDEN[s] for s, _, _ in aanroepen}
    monkeypatch.setattr(wd, "_live", tel)
    uit = run(wd.partners(LEOPOLD_I))
    assert gevraagd == []                                # niet opnieuw naar Wikimedia
    assert "uit de cache" in uit["bron"]


def test_enkel_wat_ontbreekt_live(live, monkeypatch):
    run(wd.partners(LEOPOLD_I))                          # P26 staat nu in de cache, P39/P97 niet
    gevraagd = []

    async def tel(aanroepen):
        gevraagd.extend(s for s, _, _ in aanroepen)
        return {s: VOORBEELDEN[s] for s, _, _ in aanroepen}
    monkeypatch.setattr(wd, "_live", tel)
    teksten, herkomst = run(wd.opvragen([wd.uitspraak_aanroep(LEOPOLD_I, p) for p in ("P26", "P39")]))
    assert gevraagd == [f"{LEOPOLD_I}/P39"]
    assert set(teksten) == {f"{LEOPOLD_I}/P26", f"{LEOPOLD_I}/P39"} and herkomst == "live"


def test_modus_cache_gaat_nooit_live(offline, monkeypatch):
    monkeypatch.setattr(wd, "MODUS", "cache")
    assert "fout" in run(wd.partners(ASTRID_VAN_ZWEDEN))
    assert len(run(wd.partners(LEOPOLD_I))["huwelijken"]) == 2


# ---------- ambten ----------
def test_opvolging(live):
    uit = run(wd.ambten("Boudewijn"))
    koning = next(a for a in uit["ambten"] if a["ambt"] == "Koning der Belgen")
    assert koning["voorganger"] == {"id": "Q12973", "naam": "Leopold III van België"}
    assert koning["opvolger"] == {"id": "Q3911", "naam": "Albert II van België"}
    assert "opvolger: Albert II van België" in uit["samenvatting"]
    assert "opmerking" in uit  # "Boudewijn" -> de koning, want duidelijk de bekendste


def test_zelfde_ambt_als_ambt_en_als_titel_maar_een_keer(live):
    uit = run(wd.ambten(BOUDEWIJN))
    assert [a["ambt"] for a in uit["ambten"]] == ["Hertog van Brabant", "Koning der Belgen"]


def test_anderstalige_titel_weggelaten(live):
    assert "Saxònia" not in run(wd.ambten(BOUDEWIJN))["samenvatting"]


def test_eerste_koning_zonder_voorganger(live):
    assert "geen voorganger (de eerste)" in run(wd.ambten(LEOPOLD_I))["samenvatting"]


# ---------- enkel personen uit de stamboom ----------
def test_onbekende_persoon(live):
    assert "fout" in run(wd.partners("Napoleon van België"))


def test_dubbelzinnige_naam(live):
    assert "vraag_aan_gebruiker" in run(wd.ambten("Astrid"))


# ---------- koningen ----------
def test_koningen_in_volgorde(live):
    uit = run(wd.koningen())
    assert [k["naam"] for k in uit["koningen"]][:2] == ["Leopold I van België", "Leopold II van België"]
    assert uit["koningen"][0]["van"] == "21 juli 1831"
    assert uit["samenvatting"].startswith("België had 7 koningen: eerste: Leopold I van België (van 21 juli 1831")
    assert "zevende: Filip van België (sinds 21 juli 2013)" in uit["samenvatting"]


def test_koningen_zonder_internet(offline):
    assert len(run(wd.koningen())["koningen"]) == 7


def test_geen_gegevens_in_wikidata(live):
    assert run(wd.ambten(LEOPOLD_I))["ambten"][0]["ambt"] == "Koning der Belgen"  # P97 is leeg



# ---------- opleiding en beroep ----------
def test_opleiding_en_beroep(live):
    uit = run(wd.opleiding_en_beroep(BOUDEWIJN))
    assert [o["instelling"] for o in uit["opleidingen"]][0] == "Koninklijke Militaire School"
    assert uit["opleidingen"][0]["studierichting"] == "krijgskunde"
    assert "Koninklijke Militaire School (krijgskunde) van 1950 tot 1951" in uit["samenvatting"]
    assert "Beroepen: monarch." in uit["samenvatting"]


def test_geen_opleiding_in_wikidata(live):
    assert "geen opleiding" in run(wd.opleiding_en_beroep(LEOPOLD_I))["samenvatting"]
