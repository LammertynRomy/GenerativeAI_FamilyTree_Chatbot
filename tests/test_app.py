"""Tests voor de Streamlit-demo (stap 9).

Zonder taalmodel: de stamboomweergave met de echte graaf (data/stamboom.json), en of de
pagina opent als de MCP-servers niet bereikbaar zijn. De chat zelf test je in de browser:
docker compose up, dan http://localhost:8501

De indeling gebruikt Graphviz ("dot"); dat zit in de Docker-image. Zonder dot worden die
tests overgeslagen.
"""
import re
import shutil
from pathlib import Path

import pytest

from personen import laad_graaf
from stamboom_weergave import (BREEDTE, KLEUREN, MAX_MET_FAMILIE, OPLICHTEN, TUSSEN_NAAST, blokken,
                               indeling, label, personen_uit_bronnen, regels_naam, teken, uitsnede)

G, _ = laad_graaf()
ID = {d["naam"]: q for q, d in G.nodes(data=True)}
FILIP, ALBERT_II, PAOLA = ID["Filip van België"], ID["Albert II van België"], ID["Paola Ruffo di Calabria"]
LEOPOLD_III, BOUDEWIJN, ASTRID = ID["Leopold III van België"], ID["Boudewijn I van België"], ID["Astrid van Zweden"]
LEOPOLD_I = ID["Leopold I van België"]
RELATIE = [FILIP, ALBERT_II, LEOPOLD_III, BOUDEWIJN, ASTRID]   # zoals na "Hoe is Filip familie van Boudewijn?"

met_dot = pytest.mark.skipif(shutil.which("dot") is None, reason="Graphviz (dot) niet geïnstalleerd")


# ---------- welke personen ----------
def test_uitsnede_met_directe_familie():
    namen = {G.nodes[q]["naam"] for q in uitsnede(G, [FILIP])}
    assert {"Filip van België", "Albert II van België", "Paola Ruffo di Calabria",
            "Mathilde d'Udekem d'Acoz", "Elisabeth van België"} <= namen
    assert "Leopold III van België" not in namen        # grootvader: niet meer direct


def test_uitsnede_negeert_onbekende_ids():
    assert uitsnede(G, ["Q1", "geen id"]) == set()


def test_veel_personen_zonder_familie():
    veel = list(G.nodes)[:MAX_MET_FAMILIE + 1]
    assert uitsnede(G, veel) == set(veel)


# ---------- blokken: partners samen op een rij ----------
def test_elke_persoon_in_precies_een_blok():
    rijen, _ = blokken(G, set(G.nodes))
    alle = [q for rij in rijen for q in rij]
    assert sorted(alle) == sorted(G.nodes)


def test_meerdere_partners_aan_weerskanten():
    rijen, koppels = blokken(G, uitsnede(G, [LEOPOLD_I]))
    rij = next(r for r in rijen if LEOPOLD_I in r)
    namen = [G.nodes[q]["naam"] for q in rij]
    assert namen == ["Charlotte Augusta van Wales", "Leopold I van België", "Louise Marie van Orléans"]
    assert frozenset((rij[0], rij[2])) not in koppels   # de twee vrouwen zijn geen koppel


def test_gewoon_koppel_man_links():
    rijen, _ = blokken(G, uitsnede(G, [FILIP]))
    assert [ALBERT_II, PAOLA] in rijen


# ---------- indeling (Graphviz) ----------
@met_dot
def test_partners_naast_elkaar_op_dezelfde_rij():
    plaats, koppels = indeling(G, uitsnede(G, RELATIE))
    for a, b in (tuple(k) for k in koppels):
        assert plaats[a][1] == plaats[b][1]
    (xa, ya), (xb, yb) = plaats[ALBERT_II], plaats[PAOLA]
    assert abs(xa - xb) == pytest.approx(BREEDTE + TUSSEN_NAAST)


@met_dot
def test_generaties_onder_elkaar():
    plaats, _ = indeling(G, uitsnede(G, RELATIE))
    y = {q: plaats[q][1] for q in RELATIE}
    assert y[LEOPOLD_III] < y[ALBERT_II] < y[FILIP]
    assert y[ALBERT_II] == y[BOUDEWIJN]                  # broers op dezelfde rij
    assert y[LEOPOLD_III] == y[ASTRID]


@met_dot
def test_hele_stamboom_lukt():
    plaats, _ = indeling(G, set(G.nodes))
    assert set(G.nodes) <= set(plaats)


# ---------- tekening ----------
def test_label_met_jaartallen():
    assert label({"naam": "X", "geboren": 1930, "overleden": 1993}) == "X\n1930 – 1993"
    assert label({"naam": "X", "geboren": 1960, "overleden": None}) == "X\n° 1960"
    assert label({"naam": "X"}) == "X"


def test_lange_naam_op_hoogstens_twee_regels():
    regels = regels_naam("Augusta van Reuss-Ebersdorf en Lobenstein van ergens heel ver")
    assert len(regels) == 2 and all(len(r) <= 22 for r in regels)
    assert regels_naam("Filip van België") == ["Filip van België"]


@met_dot
def test_tekening_toont_en_licht_op():
    html = teken(G, uitsnede(G, [FILIP]), [FILIP])
    assert "Filip van België" in html and "Paola Ruffo di" in html
    assert html.count(OPLICHTEN[0]) == 1                 # enkel Filip licht op
    assert KLEUREN["mannelijk"][0] in html and KLEUREN["vrouwelijk"][0] in html
    assert "Leopold III" not in html
    assert 'class="partner"' in html and 'class="kind"' in html


@met_dot
def test_tekening_werkt_zonder_internet():
    html = teken(G, uitsnede(G, [FILIP]), [])
    assert not re.search(r'(src|href)="https?://', html)


def test_lege_tekening():
    assert "<svg" in teken(G, set(), [])


# ---------- personen uit de bronnen van de verhalenserver ----------
def test_personen_uit_wikipedia_bronnen():
    # zo geeft de verhalenserver ze terug: niet gecodeerd, terwijl de graaf %C3%AB bevat
    bronnen = ["https://nl.wikipedia.org/wiki/Leopold_III_van_België",
               "https://nl.wikipedia.org/wiki/Boudewijn_van_België",
               "https://nl.wikipedia.org/wiki/Koningskwestie",
               "Albert II is ouder van Filip (Wikidata)"]
    assert personen_uit_bronnen(G, bronnen) == [LEOPOLD_III, BOUDEWIJN]


# ---------- de pagina ----------
@met_dot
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
    assert not at.expander                               # geen blok "Bronnen" meer
