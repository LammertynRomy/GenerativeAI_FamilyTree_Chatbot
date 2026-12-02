"""Tests voor de stamboom-MCP-server (stap 3).

De tools zijn gewone Python-functies (@mcp.tool() geeft de functie ongewijzigd terug),
dus we kunnen ze hier rechtstreeks aanroepen, zonder MCP en zonder taalmodel.

Draaien:  docker compose run --rm stamboom pytest -v
"""
import pytest

import server

BOUDEWIJN, LEOPOLD_III, ALBERT_II = "Q12976", "Q12973", "Q3911"
ASTRID, FABIOLA, ALEXANDER = "Q230238", "Q231171", "Q2525208"


def ids(lijst):
    return [p["id"] for p in lijst]


def test_zoek_bekendste_bij_gelijke_naam():
    # twee Boudewijns, maar de koning is veel bekender (artikel 8x langer): die wordt gekozen
    uit = server.zoek_persoon("Boudewijn")
    assert uit["kandidaten"][0]["id"] == BOUDEWIJN
    assert len(uit["kandidaten"]) >= 2
    assert uit["dubbelzinnig"] is False
    assert "Boudewijn van België" in uit["opmerking"]


def test_zoek_dubbelzinnig():
    # meerdere Astrids, geen enkele duidelijk bekender: de agent moet vragen wie bedoeld wordt
    uit = server.zoek_persoon("Astrid")
    assert "Q230238" in ids(uit["kandidaten"])
    assert uit["dubbelzinnig"] is True
    assert "opmerking" not in uit


def test_zoek_met_rangnummer():
    uit = server.zoek_persoon("koning Boudewijn I")
    assert uit["kandidaten"][0]["id"] == BOUDEWIJN
    assert uit["dubbelzinnig"] is False


def test_zoek_schrijffout():
    assert FABIOLA in ids(server.zoek_persoon("Fabiolla")["kandidaten"])


def test_zoek_onbestaand():
    assert server.zoek_persoon("Napoleon van België")["kandidaten"] == []


def test_ouders():
    uit = server.ouders(BOUDEWIJN)
    rollen = {p["id"]: p["rol"] for p in uit["ouders"]}
    assert rollen == {LEOPOLD_III: "vader", ASTRID: "moeder"}
    assert uit["bron"]


def test_kinderen():
    uit = server.kinderen(LEOPOLD_III)
    assert {BOUDEWIJN, ALBERT_II} <= set(ids(uit["kinderen"]))


def test_partner():
    uit = server.partner(BOUDEWIJN)
    assert ids(uit["partners"]) == [FABIOLA]
    assert uit["partners"][0]["rol"] == "echtgenote"


def test_broers_zussen_vol_en_half():
    per_id = {p["id"]: p for p in server.broers_zussen(BOUDEWIJN)["broers_zussen"]}
    assert per_id[ALBERT_II]["soort"] == "vol"
    assert per_id[ALBERT_II]["rol"] == "broer"
    assert per_id[ALEXANDER]["soort"] == "half"
    assert per_id[ALEXANDER]["rol"] == "halfbroer"
    assert BOUDEWIJN not in per_id


def test_naam_in_plaats_van_id():
    # Een eenduidige naam mag ook, voor een taalmodel dat zoek_persoon overslaat.
    assert ids(server.partner("Boudewijn I")["partners"]) == [FABIOLA]


FILIP, PAOLA, LILIAN = "Q155004", "Q31129", "Q81179"


@pytest.mark.parametrize("x, y, term, omgekeerd", [
    (FILIP, BOUDEWIJN, "oom", "neef"),
    (FILIP, LEOPOLD_III, "grootvader", "kleinzoon"),
    (BOUDEWIJN, ALBERT_II, "broer", "broer"),
    (BOUDEWIJN, ALEXANDER, "halfbroer", "halfbroer"),
    (BOUDEWIJN, PAOLA, "schoonzus", "schoonbroer"),
    (BOUDEWIJN, LILIAN, "stiefmoeder", "stiefzoon"),
    (BOUDEWIJN, FABIOLA, "echtgenote", "echtgenoot"),
])
def test_vind_relatie(x, y, term, omgekeerd):
    uit = server.vind_relatie(x, y)
    assert uit["relatie"]["term"] == term
    assert uit["omgekeerd"]["term"] == omgekeerd
    assert uit["pad"][0]["id"] == x and uit["pad"][-1]["id"] == y
    assert uit["bron"]


def test_vind_relatie_neef_toelichting():
    uit = server.vind_relatie(BOUDEWIJN, FILIP)
    assert uit["relatie"]["zin"].startswith("Filip van België is de neef van Boudewijn I van België")
    assert "toelichting" in uit


def test_vind_relatie_fouten():
    assert "melding" in server.vind_relatie(BOUDEWIJN, BOUDEWIJN)
    assert "fout" in server.vind_relatie(BOUDEWIJN, "Q0")


def test_onbekende_id():
    assert "fout" in server.ouders("Q0")
    assert "kandidaten" in server.ouders("Astrid")  # dubbelzinnig: lijst teruggeven


def test_naam_met_gekozen_persoon():
    # een tool met een naam die de bekendste kiest, zegt dat erbij
    uit = server.ouders("koning Boudewijn")
    assert uit["persoon"]["id"] == BOUDEWIJN
    assert "opgevat als Boudewijn I van België" in uit["opmerking"]


def test_vind_relatie_met_namen():
    uit = server.vind_relatie("Filip", "Boudewijn")
    assert uit["relatie"]["term"] == "oom"
    assert "opmerking" in uit


@pytest.mark.parametrize("persoon, soort, verwacht", [
    ("Boudewijn", "grootouders", {"Q55008046", "Q235186"}),     # Albert I en Elisabeth (o.a.)
    ("Mathilde", "schoonouders", {"Q3911", "Q31129"}),           # Albert II en Paola
    ("Filip", "ooms en tantes", {BOUDEWIJN, FABIOLA}),           # oom en aangetrouwde tante
])
def test_familieleden(persoon, soort, verwacht):
    uit = server.familieleden(persoon, soort)
    assert verwacht <= set(ids(uit["familieleden"]))
    assert uit["samenvatting"].startswith(uit["persoon"]["naam"])


def test_samenvatting_met_juiste_rollen():
    zin = server.broers_zussen("Filip")["samenvatting"]
    assert "Astrid van Saksen-Coburg (zus" in zin and "Delphine van Saksen-Coburg (halfzus" in zin
    assert "voor de trouwdata" in server.partner("Leopold I")["samenvatting"]


def test_kinderen_met_andere_ouder():
    # "Louise Marie" past op 4 personen, maar op maar één partner van Leopold I
    uit = server.kinderen("Leopold I", met="Louise Marie")
    assert len(uit["kinderen"]) == 4
    assert uit["samenvatting"].startswith("Leopold I van België en Louise Marie van Orléans hebben 4 kinderen")


def test_kinderen_met_onbekende_ouder_geeft_alle_kinderen():
    uit = server.kinderen("Leopold I", met="Georg en Arthur")
    assert len(uit["kinderen"]) == 7
    assert "Arcadie Claret" in uit["samenvatting"]
    assert "geen andere ouder" in uit["opmerking"]


# ---------- naamzoeker: titels, "van België" en geboortejaar ----------
def test_leopold_ii_is_de_koning_niet_de_keizer():
    # "keizer" is een titel: "Keizer Leopold II" mag niet exact zijn voor "Leopold II"
    uit = server.zoek_persoon("Leopold II")
    assert uit["kandidaten"][0]["id"] == "Q12967"
    assert server.ouders("Leopold II")["persoon"]["id"] == "Q12967"
    assert "enige van België" in server.ouders("Leopold II")["opmerking"]


def test_wie_de_titel_noemt_krijgt_de_keizer():
    assert server.ouders("keizer Leopold II")["persoon"]["naam"] == "Keizer Leopold II"


def test_titel_groothertog():
    assert server.ouders("groothertog Henri van Luxemburg")["persoon"]["id"] == "Q16004"


def test_geboortejaar_tussen_haakjes():
    assert server.ouders("prins Boudewijn (1869)")["persoon"]["id"] == "Q635716"
    assert server.ouders("Boudewijn")["persoon"]["id"] == "Q12976"  # zonder jaar: de koning


def test_prinses_elisabeth_van_belgie():
    assert server.ouders("Elisabeth van België")["persoon"]["id"] == "Q830697"


# ---------- leeftijd (op de jaartallen) ----------
def test_leeftijd_overleden():
    uit = server.leeftijd("Boudewijn")
    assert uit["leeftijd"] == 63 and uit["samenvatting"].endswith("werd 63 jaar (1930–1993).")


def test_leeftijd_levend(monkeypatch):
    class Vast(server.date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 2)
    monkeypatch.setattr(server, "date", Vast)
    uit = server.leeftijd("Albert II")
    assert uit["leeftijd"] == 92 and uit["samenvatting"] == "Albert II van België is 92 jaar (geboren in 1934)."


def test_leeftijd_in_een_jaar():
    assert server.leeftijd("Boudewijn", 1951)["samenvatting"].startswith("In 1951 was Boudewijn I van België 21 jaar")
    assert "nog niet geboren" in server.leeftijd("Boudewijn", 1920)["samenvatting"]
    assert "leefde Boudewijn I van België niet meer" in server.leeftijd("Boudewijn", 2000)["samenvatting"]
