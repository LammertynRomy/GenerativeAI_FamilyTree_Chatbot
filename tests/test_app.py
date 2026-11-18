"""Tests voor de Streamlit-demo (stap 9).

Zonder taalmodel: de stamboomweergave met de echte graaf (data/stamboom.json), en of de
pagina opent als de MCP-servers niet bereikbaar zijn. De chat zelf test je in de browser:
docker compose up, dan http://localhost:8501
"""
from pathlib import Path

import pytest

from personen import laad_graaf
from stamboom_weergave import (MAX_MET_FAMILIE, GEWOON, OPLICHTEN, generaties, label, paden,
                               personen_uit_bronnen, teken, uitsnede)

G, _ = laad_graaf()
RIJEN = generaties(G)
FILIP, ALBERT_II = "Q155004", "Q3911"
LEOPOLD_III, BOUDEWIJN, ASTRID = "Q12973", "Q12976", "Q230238"


def test_elke_persoon_heeft_een_rij():
    assert set(RIJEN) == set(G.nodes)
    assert min(RIJEN.values()) == 0


def test_kind_een_rij_onder_ouder_partner_op_dezelfde_rij():
    assert RIJEN[FILIP] == RIJEN[ALBERT_II] + 1
    assert RIJEN[ALBERT_II] == RIJEN[LEOPOLD_III] + 1
    assert RIJEN[LEOPOLD_III] == RIJEN[ASTRID]          # partners
    assert RIJEN[BOUDEWIJN] == RIJEN[ALBERT_II]         # broers


def test_uitsnede_met_directe_familie():
    tonen = uitsnede(G, [FILIP])
    namen = {G.nodes[q]["naam"] for q in tonen}
    assert {"Filip van België", "Albert II van België", "Paola Ruffo di Calabria",
            "Mathilde d'Udekem d'Acoz", "Elisabeth van België"} <= namen
    assert "Leopold III van België" not in namen        # grootvader: niet meer direct


def test_uitsnede_negeert_onbekende_ids():
    assert uitsnede(G, ["Q1", "geen id"]) == set()


def test_veel_personen_zonder_familie():
    veel = list(G.nodes)[:MAX_MET_FAMILIE + 1]
    assert uitsnede(G, veel) == set(veel)


def test_label_met_jaartallen():
    assert label({"naam": "X", "geboren": 1930, "overleden": 1993}) == "X\n1930 - 1993"
    assert label({"naam": "X", "geboren": 1960, "overleden": None}) == "X\n1960"
    assert label({"naam": "X"}) == "X"


def test_tekening_toont_en_licht_op():
    html = teken(G, uitsnede(G, [FILIP]), [FILIP], RIJEN)
    assert "Filip van Belgi" in html and "Paola Ruffo di Calabria" in html
    assert OPLICHTEN in html and GEWOON in html
    assert "Leopold III" not in html


def test_tekening_werkt_zonder_internet():
    html = teken(G, {FILIP}, [], RIJEN)
    assert "bootstrap" not in html
    assert "vis-network" in html                        # vis.js zit in de HTML zelf


def test_personen_uit_wikipedia_bronnen():
    # zo geeft de verhalenserver ze terug: niet gecodeerd, terwijl de graaf %C3%AB bevat
    bronnen = ["https://nl.wikipedia.org/wiki/Leopold_III_van_België",
               "https://nl.wikipedia.org/wiki/Boudewijn_van_België",
               "https://nl.wikipedia.org/wiki/Koningskwestie",
               "Albert II is ouder van Filip (Wikidata)"]
    assert personen_uit_bronnen(G, bronnen) == [LEOPOLD_III, BOUDEWIJN]


def test_pad_uit_vind_relatie():
    tools = [{"tool": "zoek_persoon", "args": {}, "resultaat": {"pad": [{"naam": "niet"}, {"naam": "dit"}]}},
             {"tool": "vind_relatie", "args": {}, "resultaat": {"pad": [
                 {"id": FILIP, "naam": "Filip"}, {"id": ALBERT_II, "naam": "Albert II"},
                 {"id": LEOPOLD_III, "naam": "Leopold III"}, {"id": BOUDEWIJN, "naam": "Boudewijn"}]}},
             {"tool": "vind_relatie", "args": {}, "resultaat": "geen dict"}]
    assert paden(tools) == ["Filip → Albert II → Leopold III → Boudewijn"]


def test_pagina_opent_zonder_servers(monkeypatch):
    """Zonder MCP-servers: een duidelijke foutmelding, maar de stamboom staat er wel."""
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
    monkeypatch.setenv("STAMBOOM_URL", "http://127.0.0.1:9/mcp")   # poort waar niets luistert
    monkeypatch.setenv("VERHALEN_URL", "http://127.0.0.1:9/mcp")
    app = Path(__file__).resolve().parent.parent / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=120).run()
    assert not at.exception
    assert any("niet bereikbaar" in e.value for e in at.error)
    assert all(b.disabled for b in at.button if b.label != "Nieuw gesprek")
    assert any("Koning Filip" in c.value for c in at.caption)
