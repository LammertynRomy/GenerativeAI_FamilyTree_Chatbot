"""Tests voor de beelden-MCP-server (portretten en illustraties met een diffusiemodel).

Zonder Azure, Wikidata of de verhalen-server: die vervangen we door nep-functies. Zo testen we
de guardrails (stijlen, personen, bronnen) en de cache, zonder dat een test geld kost.

Draaien:  docker compose run --rm beelden pytest tests/test_beelden_server.py -v
"""
import asyncio
import importlib.util
from pathlib import Path

import pytest

PAD = Path(__file__).resolve().parent.parent / "beelden" / "server.py"
spec = importlib.util.spec_from_file_location("beelden_server", PAD)
bd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bd)

BOUDEWIJN, ALBERT_II, LEOPOLD_II = "Q12976", "Q3911", "Q12967"
STUKKEN = [{"titel": "Astrid van Zweden", "sectie": "Overlijden", "bron": "https://nl.wikipedia.org/wiki/Astrid_van_Zweden",
            "tekst": "Op 29 augustus 1935 kwam Astrid om het leven bij een auto-ongeval in Küssnacht."}]


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def nep(monkeypatch, tmp_path):
    """Alles wat naar buiten gaat, vervangen. Geeft een lijst terug met elke aanroep van FLUX."""
    monkeypatch.setattr(bd, "MAP", tmp_path)
    monkeypatch.setattr(bd, "ENDPOINT", "https://nep.services.ai.azure.com")
    monkeypatch.setattr(bd, "SLEUTEL", "nep")
    aanroepen = []

    def nep_flux(prompt, startbeeld=None):
        aanroepen.append((prompt, startbeeld))
        return b"PNG"

    async def nep_portret_bestanden(q):
        fotos = {BOUDEWIJN: [{"bestand": "King Baudouin of Belgium.jpg", "jaar": "1960"}],
                 ALBERT_II: [{"bestand": "Albert II of Belgium at the EEC-ACP Joint Assembly.jpg", "jaar": "1993"},
                             {"bestand": "Albert II, King of Belgium.jpg", "jaar": "2010"}],
                 LEOPOLD_II: [{"bestand": "Leopold ii garter knight.jpg", "jaar": None},
                              {"bestand": "Leopold II van België.jpg", "jaar": None}]}.get(q, [])
        return [{**f, "label": f["jaar"] or bd.korte_naam(f["bestand"])} for f in fotos]

    async def nep_verhalen(vraag):
        return {"stukken": STUKKEN} if "Astrid" in vraag else {"stukken": [], "melding": "Niets gevonden."}

    async def nep_beschrijving(gebeurtenis, stukken):
        return "A car on a lakeside road in Switzerland, 1935."

    monkeypatch.setattr(bd, "flux", nep_flux)
    monkeypatch.setattr(bd, "portret_bestanden", nep_portret_bestanden)
    monkeypatch.setattr(bd, "download_portret", lambda q, bestand: tmp_path / bestand)
    monkeypatch.setattr(bd, "download_voorbeeld", lambda bestand: f"data/beelden/keuze/{bestand}")
    monkeypatch.setattr(bd, "zoek_verhalen", nep_verhalen)
    monkeypatch.setattr(bd, "beeldbeschrijving", nep_beschrijving)
    return aanroepen


# ---------- stijlen ----------
def test_stijl_herkennen():
    assert bd.kies_stijl("als stripfiguur") == "strip"
    assert bd.kies_stijl("Aquarel") == "aquarel"
    assert bd.kies_stijl("houtskooltekening") == "houtskooltekening"   # niet "potloodtekening"
    assert bd.kies_stijl("") == bd.STANDAARD_STIJL


def test_geen_fotorealisme(nep):
    uit = run(bd.portret("Boudewijn", "fotorealistisch"))
    assert "fout" in uit and "vraag_aan_gebruiker" in uit
    assert nep == []


# ---------- portret ----------
def test_portret_van_echt_portret(nep):
    uit = run(bd.portret("Boudewijn", "strip"))
    assert uit["beeld"].startswith("data/beelden/") and uit["persoon"]["id"] == BOUDEWIJN
    assert "AI-illustratie" in uit["label"] and "Geen echte foto" in uit["label"]
    assert any("commons.wikimedia.org" in b for b in uit["bron"])
    assert nep[0][1] is not None                       # image-to-image: met het echte portret als startbeeld
    assert "comic" in nep[0][0]


def test_portret_uit_cache(nep):
    run(bd.portret("Boudewijn", "aquarel"))
    tweede = run(bd.portret(BOUDEWIJN, "waterverf"))  # zelfde persoon, zelfde stijl
    assert tweede["uit_cache"] and len(nep) == 1      # geen tweede aanroep van het beeldmodel


def test_portret_zonder_foto_in_wikidata(nep):
    uit = run(bd.portret("Leopold I"))
    assert "geen portret" in uit["fout"] and nep == []


def test_portret_dubbelzinnige_naam(nep):
    assert "vraag_aan_gebruiker" in run(bd.portret("Astrid", "aquarel"))


def test_portret_onbekende_persoon(nep):
    assert "fout" in run(bd.portret("Napoleon van België"))


def test_zonder_beeldmodel(nep, monkeypatch):
    monkeypatch.setattr(bd, "ENDPOINT", "")
    assert "niet bereikbaar" in run(bd.portret("Boudewijn"))["fout"]


# ---------- meerdere foto's: de gebruiker kiest ----------
def test_meerdere_fotos_vraagt_welke(nep):
    uit = run(bd.portret("Albert II", "strip"))
    assert "de foto uit 1993 of de foto uit 2010" in uit["vraag_aan_gebruiker"]
    assert [f["label"] for f in uit["fotokeuze"]] == ["1993", "2010"]
    assert all(f["voorbeeld"] for f in uit["fotokeuze"])
    assert nep == []                                   # nog geen beeld gemaakt


def test_gekozen_foto_wordt_gebruikt(nep):
    uit = run(bd.portret("Albert II", "strip", foto="die uit 2010"))
    assert nep[0][1].name == "Albert II, King of Belgium.jpg"
    assert "de foto uit 2010" in uit["samenvatting"]


def test_andere_foto_ander_beeld(nep):
    run(bd.portret("Albert II", "strip", foto="2010"))
    run(bd.portret("Albert II", "strip", foto="1993"))
    assert len(nep) == 2                               # elke foto zijn eigen beeld in de cache


def test_zonder_jaartal_kiezen_op_naam_of_volgorde(nep):
    uit = run(bd.portret("Leopold II"))
    assert '"Leopold ii garter knight"' in uit["vraag_aan_gebruiker"]
    run(bd.portret("Leopold II", foto="garter knight"))
    run(bd.portret("Leopold II", foto="de tweede"))
    assert [p[1].name for p in nep] == ["Leopold ii garter knight.jpg", "Leopold II van België.jpg"]


def test_keuze_past_bij_geen_foto(nep):
    uit = run(bd.portret("Albert II", foto="1950"))
    assert uit["vraag_aan_gebruiker"].startswith("'1950' past bij geen enkele foto") and nep == []


def test_een_foto_vraagt_niets(nep):
    assert "vraag_aan_gebruiker" not in run(bd.portret("Boudewijn", "strip"))


def test_labels_uit_wikidata():
    fotos = [{"jaar": "2010", "bestand": "a.jpg"}, {"jaar": "2010", "bestand": "Albert_II_in_Brussel.jpg"}]
    assert bd.korte_naam("Albert_II_in_Brussel.jpg") == "Albert II in Brussel"
    assert bd.kies_foto([{**f, "label": f["jaar"]} for f in fotos[:1]], "uit 2010")["bestand"] == "a.jpg"


# ---------- illustratie ----------
def test_illustratie_uit_de_bronnen(nep):
    uit = run(bd.illustratie("het ongeval van koningin Astrid", "aquarel"))
    assert uit["bron"] == ["https://nl.wikipedia.org/wiki/Astrid_van_Zweden"]
    assert "watercolor" in uit["prompt"] and "1935" in uit["prompt"]
    assert nep[0][1] is None                           # text-to-image


def test_illustratie_zonder_bronnen(nep):
    uit = run(bd.illustratie("de maanlanding van Leopold II"))
    assert "niets bruikbaars" in uit["fout"] and nep == []
