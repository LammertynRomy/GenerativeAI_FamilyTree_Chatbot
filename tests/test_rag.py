"""Tests voor het opknippen van de Wikipedia-tekst (stap 5c).

Zonder database en zonder embeddingmodel. Het zoeken zelf test je met
de testvragen:  docker compose run --rm stamboom python verhalen/rag.py --test

Draaien:  docker compose run --rm stamboom pytest -v
"""
from rag import STUK_TEKENS, knip, secties

ARTIKEL = """Inleidende zin.

== Leven ==
Over het leven.

=== Jeugd ===
Over de jeugd.

== Referenties ==
Een bron.

=== Nog bronnen ===
Nog een bron.

== Nalatenschap ==
Wat bleef."""


def test_secties_met_pad():
    namen = [naam for naam, _ in secties(ARTIKEL)]
    assert namen == ["Inleiding", "Leven", "Leven > Jeugd", "Nalatenschap"]


def test_bronnen_en_subsecties_overgeslagen():
    tekst = " ".join(t for _, t in secties(ARTIKEL))
    assert "bron" not in tekst
    assert "Wat bleef." in tekst


def test_knip_houdt_alle_tekst_en_respecteert_grootte():
    zinnen = [f"Dit is zin nummer {i} over de koning." for i in range(200)]
    tekst = "\n".join(" ".join(zinnen[i:i + 10]) for i in range(0, 200, 10))
    stukken = knip(tekst)
    assert len(stukken) > 1
    # een klein restje mag bij het laatste stuk komen, dus iets ruimer dan STUK_TEKENS
    assert all(len(s) <= STUK_TEKENS * 1.25 for s in stukken)
    assert " ".join(stukken).split() == tekst.split()


def test_lange_alinea_op_zinsgrenzen():
    alinea = " ".join(f"Zin {i} eindigt hier." for i in range(150))
    for stuk in knip(alinea):
        assert stuk.endswith("hier.")
