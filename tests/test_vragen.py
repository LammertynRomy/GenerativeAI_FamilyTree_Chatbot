"""Kijkt de relatie- en strikvragen uit tests/vragen.csv na met de stamboomtools (stap 4).

De verwachte antwoorden in vragen.csv komen uit kennis over de familie, niet uit de tools.
Een fout hier betekent dus: de data (Wikidata) of het algoritme klopt niet.

Kolommen: x en y zijn Wikidata-ID's, term is wat y is voor x.
Bijzondere termen: "bestaat niet" (x is een naam die niet in de stamboom mag zitten)
en "geen kinderen" (x heeft geen kinderen).

De verhaalvragen worden in stap 8 met de hand beoordeeld en worden hier overgeslagen.
"""
import csv
from pathlib import Path

import pytest

import server

VRAGEN = list(csv.DictReader((Path(__file__).parent / "vragen.csv").open(encoding="utf-8")))
TE_CONTROLEREN = [v for v in VRAGEN if v["type"] in ("relatie", "strikvraag")]


@pytest.mark.parametrize("v", TE_CONTROLEREN, ids=[v["vraag"] for v in TE_CONTROLEREN])
def test_vraag(v):
    if v["term"] == "bestaat niet":
        assert server.zoek_persoon(v["x"])["kandidaten"] == []
    elif v["term"] == "geen kinderen":
        assert server.kinderen(v["x"])["kinderen"] == []
    else:
        uit = server.vind_relatie(v["x"], v["y"])
        assert uit["relatie"]["term"] == v["term"], uit["relatie"]["zin"]
