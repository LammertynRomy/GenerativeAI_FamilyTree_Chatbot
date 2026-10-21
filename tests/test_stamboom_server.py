"""Tests voor de stamboom-MCP-server (stap 3).

De tools zijn gewone Python-functies (@mcp.tool() geeft de functie ongewijzigd terug),
dus we kunnen ze hier rechtstreeks aanroepen, zonder MCP en zonder taalmodel.

Draaien:  docker compose run --rm stamboom pytest -v
"""
import server

BOUDEWIJN, LEOPOLD_III, ALBERT_II = "Q12976", "Q12973", "Q3911"
ASTRID, FABIOLA, ALEXANDER = "Q230238", "Q231171", "Q2525208"


def ids(lijst):
    return [p["id"] for p in lijst]


def test_zoek_dubbelzinnig():
    uit = server.zoek_persoon("Boudewijn")
    assert BOUDEWIJN in ids(uit["kandidaten"])
    assert len(uit["kandidaten"]) >= 2
    assert uit["dubbelzinnig"] is True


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


def test_onbekende_id():
    assert "fout" in server.ouders("Q0")
    assert "kandidaten" in server.ouders("Boudewijn")  # dubbelzinnig: lijst teruggeven
