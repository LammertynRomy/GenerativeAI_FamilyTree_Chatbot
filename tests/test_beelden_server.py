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

BOUDEWIJN = "Q12976"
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

    async def nep_portret_bestand(q):
        return "King Baudouin of Belgium.jpg" if q == BOUDEWIJN else None

    async def nep_verhalen(vraag):
        return {"stukken": STUKKEN} if "Astrid" in vraag else {"stukken": [], "melding": "Niets gevonden."}

    async def nep_beschrijving(gebeurtenis, stukken):
        return "A car on a lakeside road in Switzerland, 1935."

    monkeypatch.setattr(bd, "flux", nep_flux)
    monkeypatch.setattr(bd, "portret_bestand", nep_portret_bestand)
    monkeypatch.setattr(bd, "download_portret", lambda q, bestand: tmp_path / f"{q}.jpg")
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


# ---------- illustratie ----------
def test_illustratie_uit_de_bronnen(nep):
    uit = run(bd.illustratie("het ongeval van koningin Astrid", "aquarel"))
    assert uit["bron"] == ["https://nl.wikipedia.org/wiki/Astrid_van_Zweden"]
    assert "watercolor" in uit["prompt"] and "1935" in uit["prompt"]
    assert nep[0][1] is None                           # text-to-image


def test_illustratie_zonder_bronnen(nep):
    uit = run(bd.illustratie("de maanlanding van Leopold II"))
    assert "niets bruikbaars" in uit["fout"] and nep == []
