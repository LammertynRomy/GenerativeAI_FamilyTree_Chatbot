"""Tests voor vind_relatie (stap 4) op een kleine, verzonnen familie.

Een verzonnen familie heeft twee voordelen: we weten precies wat het juiste antwoord
is, en de tests blijven kloppen als de Wikidata-gegevens veranderen.

    OGV + OGM                                  (overgrootouders van X)
    ├── GV + GM                                (grootouders)
    │   ├── V + M          V + M2              (vader, moeder; tweede partner van V)
    │   │   ├── X + P      └── HZ              (X en zijn partner; halfzus)
    │   │   │   └── K + KP                     (zoon, schoondochter)
    │   │   │       └── KK                     (kleindochter)
    │   │   └── B + BP                         (broer, schoonzus)
    │   │       └── BK + N                     (nicht = kind van broer; gehuwd met neef N)
    │   │           └── BKK                    (achterneef)
    │   ├── O + OP                             (oom, aangetrouwde tante)
    │   │   └── N ── NK                        (neef = kind van oom; zijn dochter)
    │   └── T                                  (tante)
    └── OO ── OOK ── OOKK                      (oudoom, zijn zoon, zijn kleindochter)
    SV + SM ── P, PB                           (schoonouders, schoonbroer)
"""
import networkx as nx
import pytest

from relaties import bepaal_relatie, bloedterm

MAN = ["OGV", "GV", "OO", "OOK", "V", "O", "X", "B", "N", "BKK", "SV", "PB", "K"]
VROUW = ["OGM", "GM", "OOKK", "M", "M2", "T", "OP", "HZ", "BK", "BP", "NK", "P", "SM", "KP", "KK"]
OUDERS = {
    "GV": ["OGV", "OGM"], "OO": ["OGV", "OGM"],
    "V": ["GV", "GM"], "O": ["GV", "GM"], "T": ["GV", "GM"],
    "X": ["V", "M"], "B": ["V", "M"], "HZ": ["V", "M2"],
    "N": ["O", "OP"], "NK": ["N"], "BK": ["B", "BP"], "BKK": ["BK"],
    "OOK": ["OO"], "OOKK": ["OOK"],
    "P": ["SV", "SM"], "PB": ["SV", "SM"],
    "K": ["X", "P"], "KK": ["K", "KP"],
}
PARTNERS = [("OGV", "OGM"), ("GV", "GM"), ("V", "M"), ("V", "M2"), ("O", "OP"), ("X", "P"),
            ("B", "BP"), ("SV", "SM"), ("K", "KP"), ("N", "BK")]


@pytest.fixture(scope="module")
def G():
    g = nx.DiGraph()
    for q in MAN:
        g.add_node(q, naam=q, geslacht="mannelijk")
    for q in VROUW:
        g.add_node(q, naam=q, geslacht="vrouwelijk")
    for kind, ouders in OUDERS.items():
        for ouder in ouders:
            g.add_edge(ouder, kind, type="ouder")
    for a, b in PARTNERS:
        g.add_edge(a, b, type="partner")
        g.add_edge(b, a, type="partner")
    return g


# Elke rij van de tabel uit het plan (stap 4), plus de uitbreidingen van het algemene algoritme.
@pytest.mark.parametrize("y, stappen, term", [
    # de tabel uit het plan
    ("V", "o", "vader"),
    ("M", "o", "moeder"),
    ("K", "n", "zoon"),
    ("P", "p", "echtgenote"),
    ("B", "on", "broer"),
    ("HZ", "on", "halfzus"),
    ("GV", "oo", "grootvader"),
    ("KK", "nn", "kleindochter"),
    ("OGV", "ooo", "overgrootvader"),
    ("O", "oon", "oom"),
    ("T", "oon", "tante"),
    ("BK", "onn", "nicht"),
    ("NK", "oonnn", "achternicht"),
    ("SV", "po", "schoonvader"),
    ("SM", "po", "schoonmoeder"),
    ("KP", "np", "schoondochter"),
    ("BP", "onp", "schoonzus"),
    ("PB", "pon", "schoonbroer"),
    ("OP", "oonp", "aangetrouwde tante"),
    # uitbreidingen
    ("OO", "ooon", "oudoom"),
    ("BKK", "onnn", "achterneef"),
    ("OOK", "ooonn", "achteroom"),
    ("OOKK", "ooonnn", "achternicht"),
    ("M2", "op", "stiefmoeder"),
])
def test_term(G, y, stappen, term):
    r = bepaal_relatie(G, "X", y)["relatie"]
    assert r["stappen"] == stappen
    assert r["term"] == term


def test_neef_kind_van_oom(G):
    r = bepaal_relatie(G, "X", "N")
    assert r["relatie"]["term"] == "neef"
    assert r["relatie"]["uitleg"] == "kind van een oom of tante"
    assert "toelichting" in r


def test_omgekeerd(G):
    r = bepaal_relatie(G, "X", "O")
    assert r["relatie"]["term"] == "oom"
    assert r["omgekeerd"]["term"] == "neef"
    assert r["omgekeerd"]["zin"].startswith("X is de neef van O")


def test_stiefzoon(G):
    assert bepaal_relatie(G, "M2", "X")["relatie"]["term"] == "stiefzoon"


def test_andere_relaties(G):
    # N is de neef van X (kind van oom O) én de man van BK, de nicht van X
    r = bepaal_relatie(G, "X", "N")
    assert r["relatie"]["term"] == "neef"
    assert "aangetrouwde neef" in [a["term"] for a in r["andere_relaties"]]


def test_gemeenschappelijke_voorouders(G):
    r = bepaal_relatie(G, "X", "O")["relatie"]
    assert {v["id"] for v in r["gemeenschappelijke_voorouders"]} == {"GV", "GM"}


def test_omschrijving(G):
    r = bepaal_relatie(G, "X", "NK")["relatie"]
    assert r["omschrijving"] == "de dochter van de zoon van de broer van de vader van X"


def test_bron_en_pad(G):
    r = bepaal_relatie(G, "X", "B")
    assert [p["id"] for p in r["pad"]][0] == "X" and r["pad"][-1]["id"] == "B"
    assert len(r["bron"]) == len(r["pad"]) - 1


def test_dezelfde_persoon(G):
    assert "melding" in bepaal_relatie(G, "X", "X")


def test_geen_band(G):
    G.add_node("VREEMD", naam="Vreemde", geslacht="mannelijk")
    assert "melding" in bepaal_relatie(G, "X", "VREEMD")
    G.remove_node("VREEMD")


def test_bloedterm_zonder_woord():
    assert bloedterm(6, 1) is None


def test_verre_verwant():
    man, vrouw, uitleg = bloedterm(5, 2)
    assert man == "verre verwant"
    assert uitleg == "neef of nicht in de eerste graad, 3 generaties ouder"
