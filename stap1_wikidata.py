"""Stap 1: de Belgische koninklijke familie ophalen uit Wikidata.

Werkwijze:
1. Vertrek van de koningen op https://nl.wikipedia.org/wiki/Belgische_monarchie.
   Via de Wikipedia-API zoeken we per koning zijn Wikidata-ID (Q-code).
2. Vanuit die koningen springen we over ouders, kinderen en partners,
   maximaal MAX_SPRONGEN ver.
3. Enkel personen die leefden tussen PERIODE_START en PERIODE_EIND springen verder.
   Personen daarbuiten (bv. Leopold I) worden wel bewaard, als verbinding,
   maar niet verder uitgebreid.
4. Alles komt in data/personen.json.

Gebruik:  python stamboom/stap1_wikidata.py
"""
import json
import time
from pathlib import Path

import requests

# ---------- instellingen ----------
KONINGEN = [  # titels van de Nederlandstalige Wikipedia-artikels
    "Leopold II van België",
    "Albert I van België",
    "Leopold III van België",
    "Boudewijn van België",
    "Albert II van België",
    "Filip van België",
]
MAX_SPRONGEN = 3          # 3 = ouders, broers/zussen, ooms/tantes, neven/nichten, schoonfamilie
PERIODE_START = 1790      # wie overleed voor dit jaar, springt niet verder
PERIODE_EIND = 2023       # wie geboren is na dit jaar, springt niet verder
UITVOER = Path("data/personen.json")

HEADERS = {"User-Agent": "StamboomChatbot/0.1 (studentenproject Howest)"}
SPARQL = "https://query.wikidata.org/sparql"
WIKI_API = "https://nl.wikipedia.org/w/api.php"
PER_KEER = 50             # zoveel personen per Wikidata-vraag
WACHT = 1.0               # seconden tussen vragen


# ---------- hulpfuncties ----------
def wikipedia_naar_qid(titels):
    """Zoekt voor elke Wikipedia-titel de bijhorende Wikidata-ID."""
    r = requests.get(WIKI_API, headers=HEADERS, params={
        "action": "query", "prop": "pageprops", "ppprop": "wikibase_item",
        "titles": "|".join(titels), "redirects": 1, "format": "json"})
    r.raise_for_status()
    qids = {}
    for pagina in r.json()["query"]["pages"].values():
        qid = pagina.get("pageprops", {}).get("wikibase_item")
        if qid:
            qids[pagina["title"]] = qid
        else:
            print(f"Geen Wikidata-ID gevonden voor: {pagina.get('title')}")
    return qids


def sparql(query):
    time.sleep(WACHT)
    r = requests.get(SPARQL, headers=HEADERS, params={"query": query, "format": "json"})
    r.raise_for_status()
    return r.json()["results"]["bindings"]


def qid(uri):
    return uri.rsplit("/", 1)[-1]


def jaar(waarde):
    try:
        return int(waarde[:5].lstrip("+")[:4]) if waarde else None
    except ValueError:
        return None


def haal_basis(qids):
    """Naam, geslacht, geboorte, overlijden en Wikipedia-link per persoon."""
    values = " ".join(f"wd:{q}" for q in qids)
    rijen = sparql(f"""
    SELECT ?p ?pLabel ?geslachtLabel ?geboren ?overleden ?artikel WHERE {{
      VALUES ?p {{ {values} }}
      OPTIONAL {{ ?p wdt:P21 ?geslacht }}
      OPTIONAL {{ ?p wdt:P569 ?geboren }}
      OPTIONAL {{ ?p wdt:P570 ?overleden }}
      OPTIONAL {{ ?artikel schema:about ?p ; schema:isPartOf <https://nl.wikipedia.org/> }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "nl,en". }}
    }}""")
    uit = {}
    for r in rijen:
        q = qid(r["p"]["value"])
        if q in uit:  # bij meerdere datums houden we de eerste
            continue
        uit[q] = {
            "id": q,
            "naam": r.get("pLabel", {}).get("value", q),
            "geslacht": r.get("geslachtLabel", {}).get("value"),
            "geboren": jaar(r.get("geboren", {}).get("value")),
            "overleden": jaar(r.get("overleden", {}).get("value")),
            "wiki": r.get("artikel", {}).get("value"),
        }
    return uit


def haal_relaties(qids):
    """Ouders, kinderen en partners, in beide richtingen
    (Wikidata noteert een relatie soms maar bij een van de twee personen)."""
    values = " ".join(f"wd:{q}" for q in qids)
    rijen = sparql(f"""
    SELECT ?p ?soort ?ander WHERE {{
      VALUES ?p {{ {values} }}
      {{ ?p wdt:P22|wdt:P25 ?ander . BIND("ouder" AS ?soort) }}
      UNION {{ ?ander wdt:P22|wdt:P25 ?p . BIND("kind" AS ?soort) }}
      UNION {{ ?p wdt:P40 ?ander . BIND("kind" AS ?soort) }}
      UNION {{ ?ander wdt:P40 ?p . BIND("ouder" AS ?soort) }}
      UNION {{ ?p wdt:P26 ?ander . BIND("partner" AS ?soort) }}
      UNION {{ ?ander wdt:P26 ?p . BIND("partner" AS ?soort) }}
    }}""")
    rel = {q: {"ouders": set(), "kinderen": set(), "partners": set()} for q in qids}
    sleutel = {"ouder": "ouders", "kind": "kinderen", "partner": "partners"}
    for r in rijen:
        rel[qid(r["p"]["value"])][sleutel[r["soort"]["value"]]].add(qid(r["ander"]["value"]))
    return rel


def in_periode(p):
    geboren_ok = p["geboren"] is None or p["geboren"] <= PERIODE_EIND
    overleden_ok = p["overleden"] is None or p["overleden"] >= PERIODE_START
    return geboren_ok and overleden_ok


# ---------- hoofdprogramma ----------
def main():
    start = wikipedia_naar_qid(KONINGEN)
    print("Startpersonen:", start)

    personen = {}
    afstand = {q: 0 for q in start.values()}
    te_doen = list(start.values())

    for sprong in range(MAX_SPRONGEN + 1):
        if not te_doen:
            break
        print(f"Sprong {sprong}: {len(te_doen)} personen ophalen")
        volgende = []
        for i in range(0, len(te_doen), PER_KEER):
            groep = te_doen[i:i + PER_KEER]
            basis = haal_basis(groep)
            relaties = haal_relaties(groep)
            for q in groep:
                p = basis.get(q, {"id": q, "naam": q, "geslacht": None,
                                  "geboren": None, "overleden": None, "wiki": None})
                p.update({k: sorted(v) for k, v in relaties[q].items()})
                p["afstand"] = afstand[q]
                p["in_periode"] = in_periode(p)
                personen[q] = p
                # enkel personen uit de periode springen verder
                if p["in_periode"] and sprong < MAX_SPRONGEN:
                    for ander in p["ouders"] + p["kinderen"] + p["partners"]:
                        if ander not in afstand:
                            afstand[ander] = sprong + 1
                            volgende.append(ander)
        te_doen = volgende

    # relaties naar mensen buiten de verzameling weglaten
    for p in personen.values():
        for k in ("ouders", "kinderen", "partners"):
            p[k] = [q for q in p[k] if q in personen]

    UITVOER.parent.mkdir(parents=True, exist_ok=True)
    UITVOER.write_text(json.dumps(list(personen.values()), ensure_ascii=False, indent=2),
                       encoding="utf-8")
    print(f"{len(personen)} personen opgeslagen in {UITVOER}")


if __name__ == "__main__":
    main()
