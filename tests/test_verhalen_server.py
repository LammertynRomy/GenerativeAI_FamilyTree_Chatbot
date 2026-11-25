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


# ---------- eigen bronnen eerst, Wikipedia enkel via zoek_op_wikipedia ----------
def test_drie_tools():
    tools = asyncio.run(verhalen.mcp.list_tools())
    assert sorted(t.name for t in tools) == ["lees_artikel", "zoek_in_verhalen", "zoek_op_wikipedia"]


def test_lees_artikel_titel_zonder_hoofdletters():
    assert verhalen.lees_artikel("leopold iii van belgië")["titel"] == "Leopold III van België"


def test_lees_artikel_buiten_de_bronnen():
    # bestaat op Wikipedia, maar zit niet in data/wiki/: wordt niet live opgehaald
    assert "fout" in verhalen.lees_artikel("Ronde van Frankrijk 1969")


# ---------- zoek_op_wikipedia (zonder internet: wikipedia_live wordt nagebootst) ----------
wl = verhalen.wikipedia_live
LAURENT = "Q700152"


def stuk(taal, score, tekst="tekst"):
    return {"titel": f"Artikel ({taal})", "sectie": "Inleiding", "tekst": tekst,
            "url": f"https://{taal}.wikipedia.org/wiki/Artikel", "taal": taal, "rerank_score": score}


def test_wikipedia_gemarkeerd_als_internet(monkeypatch):
    async def nep(vraag, q, onderwerp, overslaan):
        assert q == LAURENT
        return [stuk("en", 0.99, "He was educated at the Royal Military Academy.")], True
    monkeypatch.setattr(wl, "AAN", True)
    monkeypatch.setattr(wl, "zoek", nep)
    uit = asyncio.run(verhalen.zoek_op_wikipedia("Wat heeft Laurent gestudeerd?", persoon="Laurent"))
    assert "Live van Wikipedia" in uit["herkomst"]
    assert uit["stukken"][0]["taal"] == "en" and uit["stukken"][0]["relevantie"] == 0.99
    assert uit["bron"] == ["https://en.wikipedia.org/wiki/Artikel"]
    assert "melding" not in uit


def test_wikipedia_niet_goed_genoeg(monkeypatch):
    async def nep(vraag, q, onderwerp, overslaan):
        return [stuk("fr", 0.2)], False
    monkeypatch.setattr(wl, "AAN", True)
    monkeypatch.setattr(wl, "zoek", nep)
    uit = asyncio.run(verhalen.zoek_op_wikipedia("Welke kleur?", onderwerp="Koninklijke Schenking"))
    assert "niet weet" in uit["melding"]


def test_wikipedia_onbereikbaar(monkeypatch):
    async def nep(*args, **kwargs):
        raise OSError("geen internet")
    monkeypatch.setattr(wl, "AAN", True)
    monkeypatch.setattr(wl, "zoek", nep)
    assert "niet bereikbaar" in asyncio.run(verhalen.zoek_op_wikipedia("vraag", persoon="Laurent"))["fout"]


def test_wikipedia_uitgeschakeld(monkeypatch):
    monkeypatch.setattr(wl, "AAN", False)
    assert "staat uit" in asyncio.run(verhalen.zoek_op_wikipedia("vraag", persoon="Laurent"))["fout"]


def test_wikipedia_onbekende_persoon(monkeypatch):
    monkeypatch.setattr(wl, "AAN", True)
    assert "fout" in asyncio.run(verhalen.zoek_op_wikipedia("vraag", persoon="Napoleon van België"))


def test_wikipedia_zonder_persoon_haalt_naam_uit_de_vraag(monkeypatch):
    """Zo riep het model de tool echt aan: zonder persoon en zonder onderwerp."""
    gevraagd = []

    async def nep(vraag, q, onderwerp, overslaan):
        gevraagd.append((q, onderwerp))
        return [stuk("en", 0.99)], True
    monkeypatch.setattr(wl, "AAN", True)
    monkeypatch.setattr(wl, "zoek", nep)
    uit = asyncio.run(verhalen.zoek_op_wikipedia(
        "Jeugd van Astrid van Zweden in Zweden, kindertijd, opgroeien"))
    assert gevraagd == [(ASTRID, "")] and uit["persoon"]["id"] == ASTRID
    asyncio.run(verhalen.zoek_op_wikipedia("Wat is de Koninklijke Schenking?"))
    assert gevraagd[-1] == (None, "Wat is de Koninklijke Schenking?")


def test_persoon_in_tekst_langste_naam():
    assert verhalen.persoon_in_tekst("Hoe sprak Astrid van Zweden?") == ASTRID
    assert verhalen.persoon_in_tekst("Hoe groot is de Koninklijke Schenking?") is None


def test_wikipedia_taal_per_taal_en_stoppen_als_het_goed_is(monkeypatch):
    """nl past niet goed, en wel: fr wordt dan niet meer bekeken."""
    async def nep_artikels(q, onderwerp, overslaan):
        return {t: [(f"Artikel ({t})", f"https://{t}.wikipedia.org/wiki/A", "Tekst.")] for t in wl.TALEN}
    bekeken = []

    def nep_beste(vraag, stukken):
        taal = stukken[0]["taal"]
        bekeken.append(taal)
        return [stuk(taal, {"nl": 0.3, "en": 0.95, "fr": 0.99}[taal])]
    monkeypatch.setattr(wl, "artikels", nep_artikels)
    monkeypatch.setattr(wl, "beste_stukken", nep_beste)
    stukken, goed = asyncio.run(wl.zoek("vraag", LAURENT))
    assert bekeken == ["nl", "en"] and goed and stukken[0]["taal"] == "en"


def test_wikipedia_niets_goed_geeft_het_beste(monkeypatch):
    async def nep_artikels(q, onderwerp, overslaan):
        return {t: [(f"Artikel ({t})", f"https://{t}.wikipedia.org/wiki/A", "Tekst.")] for t in wl.TALEN}
    monkeypatch.setattr(wl, "artikels", nep_artikels)
    monkeypatch.setattr(wl, "beste_stukken",
                        lambda vraag, stukken: [stuk(stukken[0]["taal"], {"nl": 0.3, "en": 0.5, "fr": 0.1}[stukken[0]["taal"]])])
    stukken, goed = asyncio.run(wl.zoek("vraag", LAURENT))
    assert not goed and stukken[0]["taal"] == "en"


def test_engelse_bronsecties_overgeslagen():
    tekst = "Intro.\n== Early life ==\nHe studied.\n== References ==\nBoek.\n== See also ==\nX."
    assert [s for s, _ in verhalen.rag.secties(tekst)] == ["Inleiding", "Early life"]
