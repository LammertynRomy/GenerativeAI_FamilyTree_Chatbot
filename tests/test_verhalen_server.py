"""Tests voor de verhalen-MCP-server (stap 6).

Er bestaan twee bestanden server.py (stamboom/ en verhalen/), dus we laden deze
via zijn pad onder de naam verhalen_server, anders zou "import server" de verkeerde nemen.

- lees_artikel en de naamcontrole werken met de lokale bestanden in data/wiki/.
- zoek_in_verhalen heeft de gevulde database nodig (stap 5), anders worden die tests overgeslagen.
- zoek_artikel heeft internet nodig, anders wordt die test overgeslagen.

Draaien:  docker compose run --rm verhalen pytest tests/test_verhalen_server.py -v
"""
import importlib.util
from pathlib import Path

import psycopg
import pytest
import requests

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
    assert uit["herkomst"].startswith("lokaal")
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
def test_dubbelzinnige_persoon_geeft_kandidaten():
    uit = verhalen.zoek_in_verhalen("Hoe is ze gestorven?", persoon="Astrid")
    assert ASTRID in [k["id"] for k in uit["kandidaten"]]


def test_onbekende_persoon():
    assert "fout" in verhalen.zoek_in_verhalen("Wie was hij?", persoon="Napoleon van België")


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


# ---------- zoek_artikel (internet) ----------
def test_zoek_artikel():
    try:
        requests.head("https://nl.wikipedia.org", timeout=5)
    except requests.RequestException:
        pytest.skip("geen internet")
    uit = verhalen.zoek_artikel("Verdrag van Versailles")
    assert uit["artikels"]
    assert uit["artikels"][0]["bron"].startswith("https://nl.wikipedia.org/wiki/")
    assert "<" not in uit["artikels"][0]["fragment"]
