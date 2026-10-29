"""Tests voor de verhalen-MCP-server (stap 6).

Er bestaan twee bestanden server.py (stamboom/ en verhalen/), dus we laden deze
via zijn pad onder de naam verhalen_server, anders zou "import server" de verkeerde nemen.

- lees_artikel en de naamcontrole werken met de lokale bestanden in data/wiki/.
- zoek_in_verhalen heeft de gevulde database nodig (stap 5), anders worden die tests overgeslagen.

Draaien:  docker compose run --rm verhalen pytest tests/test_verhalen_server.py -v
"""
import importlib.util
from pathlib import Path

import asyncio

import psycopg
import pytest

PAD = Path(__file__).resolve().parent.parent / "verhalen" / "server.py"
spec = importlib.util.spec_from_file_location("verhalen_server", PAD)
verhalen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verhalen)

ASTRID = "Q230238"


def database_gevuld():
    try:
        with psycopg.connect(verhalen.rag.DATABASE_URL, connect_timeout=3) as conn:
            return conn.execute("SELECT count(*) FROM stukken").fetchone()[0] > 0
    except psycopg.Error:
        return False


met_database = pytest.mark.skipif(not database_gevuld(),
                                  reason="database niet bereikbaar of leeg (draai stap 5)")


# ---------- lees_artikel (lokaal) ----------
def test_lees_artikel_inleiding_en_secties():
    uit = verhalen.lees_artikel("Leopold III van België")
    assert uit["sectie"] == "Inleiding"
    assert "Koningskwestie" in uit["secties"]
    assert uit["bron"].startswith("https://nl.wikipedia.org/wiki/")


def test_lees_artikel_sectie_met_subsecties():
    # "Koningskwestie" heeft zelf geen tekst, enkel subsecties: die komen allemaal mee
    uit = verhalen.lees_artikel("Leopold III van België", "koningskwestie")
    assert uit["sectie"] == "Koningskwestie"
    assert uit["tekst"].startswith("== Koningskwestie > Deportatie ==")
    # te lang: ingekort, met de subsecties die je apart kunt opvragen
    assert uit["ingekort"] is True
    assert "Troonsafstand" in uit["melding"]


def test_lees_artikel_kleinere_subsectie():
    uit = verhalen.lees_artikel("Leopold III van België", "Troonsafstand")
    assert uit["sectie"] == "Koningskwestie > Troonsafstand"
    assert uit["ingekort"] is False


def test_lees_artikel_subsectie_op_naam():
    assert verhalen.lees_artikel("Leopold III van België", "Capitulatie")["sectie"] == \
        "Tweede Wereldoorlog > Capitulatie"


def test_lees_artikel_wordt_ingekort():
    uit = verhalen.lees_artikel("Leopold III van België", "Tweede Wereldoorlog")
    assert uit["ingekort"] is True
    assert len(uit["tekst"]) <= verhalen.MAX_TEKENS + 10


def test_lees_artikel_onbekende_sectie():
    uit = verhalen.lees_artikel("Leopold III van België", "Ruimtevaart")
    assert "fout" in uit and uit["secties"]


# ---------- naam van de persoon ----------
# Een persoon die niet (eenduidig) gevonden wordt, geeft geen fout: dan wordt er in alle
# bronnen gezocht, met een opmerking. Die tests hebben de database nodig.
@met_database
def test_dubbelzinnige_persoon_zoekt_overal():
    uit = verhalen.zoek_in_verhalen("Hoe is ze gestorven?", persoon="Astrid")
    assert uit["persoon"] is None
    assert "gezocht in alle bronnen" in uit["opmerking"]


@met_database
def test_onbekende_persoon_zoekt_overal():
    # "Mathilde van Belgie" bestaat niet zo in de stamboom (ze heet Mathilde d'Udekem d'Acoz)
    uit = verhalen.zoek_in_verhalen("Wat heeft koningin Mathilde gestudeerd?", persoon="Mathilde van Belgie")
    assert "gezocht in alle bronnen" in uit["opmerking"]
    assert "studeerde" in uit["stukken"][0]["tekst"]


# ---------- zoek_in_verhalen (database) ----------
@met_database
def test_zoek_in_verhalen():
    uit = verhalen.zoek_in_verhalen("Waarom deed Leopold III troonsafstand?")
    assert uit["stukken"]
    assert all(s["bron"].startswith("https://nl.wikipedia.org/wiki/") for s in uit["stukken"])
    assert any(s["titel"] in ("Leopold III van België", "Koningskwestie") for s in uit["stukken"])


@met_database
def test_zoek_in_verhalen_over_een_persoon():
    uit = verhalen.zoek_in_verhalen("Hoe is ze gestorven?", persoon="Astrid van Zweden")
    assert uit["persoon"]["id"] == ASTRID
    assert uit["stukken"]
    assert {s["titel"] for s in uit["stukken"]} == {"Astrid van Zweden"}


# ---------- gesloten verzameling ----------
def test_enkel_twee_tools():
    tools = asyncio.run(verhalen.mcp.list_tools())
    assert sorted(t.name for t in tools) == ["lees_artikel", "zoek_in_verhalen"]


def test_lees_artikel_titel_zonder_hoofdletters():
    assert verhalen.lees_artikel("leopold iii van belgië")["titel"] == "Leopold III van België"


def test_lees_artikel_buiten_de_bronnen():
    # bestaat op Wikipedia, maar zit niet in data/wiki/: wordt niet live opgehaald
    assert "fout" in verhalen.lees_artikel("Ronde van Frankrijk 1969")
