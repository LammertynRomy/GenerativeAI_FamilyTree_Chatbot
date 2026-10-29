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


# ---------- adaptieve reranker (met een nep-reranker, zonder model) ----------
import rag  # noqa: E402


class NepReranker:
    """Geeft elk stuk de score uit zijn tekst ("0.9" -> 0.9) en telt hoeveel stukken gescoord werden."""
    def __init__(self):
        self.gescoord = 0

    def predict(self, paren, batch_size=None):
        self.gescoord += len(paren)
        return [float(p[1].split("\n")[1]) for p in paren]


def stukken(scores):
    return [{"titel": "T", "sectie": "S", "tekst": str(s)} for s in scores]


def test_makkelijke_vraag_scoort_enkel_eerste_ronde(monkeypatch):
    nep = NepReranker()
    monkeypatch.setattr(rag, "reranker", lambda: nep)
    uit = rag.herrangschik("vraag", stukken([0.2, 0.95] + [0.1] * 28))
    assert nep.gescoord == rag.RERANK_KANDIDATEN
    assert uit[0]["rerank_score"] == 0.95 and uit[0]["rang_rrf"] == 2


def test_moeilijke_vraag_zoekt_verder(monkeypatch):
    nep = NepReranker()
    monkeypatch.setattr(rag, "reranker", lambda: nep)
    scores = [0.1] * 30
    scores[12] = 0.9                       # het goede stuk staat op plaats 13 na RRF
    uit = rag.herrangschik("vraag", stukken(scores))
    assert nep.gescoord == 2 * rag.RERANK_KANDIDATEN
    assert uit[0]["rang_rrf"] == 13


def test_niets_goed_stopt_bij_maximum(monkeypatch):
    nep = NepReranker()
    monkeypatch.setattr(rag, "reranker", lambda: nep)
    uit = rag.herrangschik("vraag", stukken([0.1] * 40))
    assert nep.gescoord == rag.RERANK_MAX
    assert uit[0]["rerank_score"] < rag.RERANK_DREMPEL
