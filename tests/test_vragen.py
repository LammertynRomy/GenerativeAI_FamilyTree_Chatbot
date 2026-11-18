"""Kijkt de relatie- en strikvragen uit tests/vragen.csv na met de stamboomtools (stap 4).

De verwachte antwoorden in vragen.csv komen uit kennis over de familie, niet uit de tools.
Een fout hier betekent dus: de data (Wikidata) of het algoritme klopt niet.

Kolommen: x en y zijn Wikidata-ID's, term is wat y is voor x.
Bijzondere termen: "bestaat niet" (x is een naam die niet in de stamboom mag zitten),
"geen kinderen" (x heeft geen kinderen), "dubbelzinnig" (x is een naam waarbij de agent
moet terugvragen wie bedoeld wordt) en "N kinderen samen" (x en y hebben N kinderen samen).

De kolom probleem beschrijft wat er bij het testen van de agent (stap 7) misliep met die
vraag en hoe het opgelost werd, of "(open)" als het nog niet opgelost is: voor het verslag.

De andere soorten (verhaal, wikidata, agent, vervolgvraag, buiten onderwerp) hangen af van het
taalmodel; die worden in stap 8 met de agent beoordeeld en hier overgeslagen.
"""
import csv
from pathlib import Path

import pytest

import server

VRAGEN = list(csv.DictReader((Path(__file__).parent / "vragen.csv").open(encoding="utf-8")))
TE_CONTROLEREN = [v for v in VRAGEN if v["type"] in ("relatie", "strikvraag", "kinderen")]


@pytest.mark.parametrize("v", TE_CONTROLEREN, ids=[v["vraag"] for v in TE_CONTROLEREN])
def test_vraag(v):
    if v["term"] == "bestaat niet":
        assert server.zoek_persoon(v["x"])["kandidaten"] == []
    elif v["term"] == "geen kinderen":
        assert server.kinderen(v["x"])["kinderen"] == []
    elif v["term"] == "dubbelzinnig":
        assert "vraag_aan_gebruiker" in server.ouders(v["x"])
    elif v["term"].endswith("kinderen samen"):
        uit = server.kinderen(v["x"], met=v["y"])
        assert len(uit["kinderen"]) == int(v["term"].split()[0]), uit["samenvatting"]
    else:
        uit = server.vind_relatie(v["x"], v["y"])
        assert uit["relatie"]["term"] == v["term"], uit["relatie"]["zin"]
