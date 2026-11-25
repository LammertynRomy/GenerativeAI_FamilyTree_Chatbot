"""Stap 5c: opknippen, embeddings en hybride zoeken.

Opbouwen (zonder argumenten):
    1. elk artikel uit data/wiki/ per sectie opknippen in stukken van ongeveer
       STUK_TEKENS tekens (op alinea's en zinnen, nooit midden in een woord);
    2. per stuk een embedding maken met multilingual-e5-small (384 getallen);
    3. alles in de tabel stukken zetten (die wordt eerst leeggemaakt).

Zoeken (met een vraag): hybride, in één SQL-query (zie ZOEK_SQL):
    - op betekenis: de 20 stukken waarvan de embedding het dichtst bij die van de vraag ligt;
    - op woorden:   de 20 stukken met de meeste woorden uit de vraag (Nederlandse woordstammen);
    - Reciprocal Rank Fusion (RRF) voegt beide lijsten samen: hoog in één lijst telt,
      hoog in allebei telt het meest.
Daarna herrangschikken (reranker): de beste RERANK_KANDIDATEN stukken van RRF gaan naar een
cross-encoder, die vraag en stuk SAMEN leest en per paar een score geeft. Dat is nauwkeuriger
dan embeddings vergelijken, maar te traag voor alle stukken: daarom pas na het hybride zoeken.

Gebruik:
    docker compose run --rm stamboom python verhalen/rag.py                 # opbouwen
    docker compose run --rm stamboom python verhalen/rag.py "Waarom deed Leopold III troonsafstand?"
    docker compose run --rm stamboom python verhalen/rag.py --test          # testvragen
"""
import csv
import json
import os
import re
import sys
from functools import cache
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector

# ---------- instellingen ----------
HOOFDMAP = Path(__file__).resolve().parent.parent
WIKI = HOOFDMAP / "data" / "wiki"
SCHEMA = HOOFDMAP / "db" / "schema.sql"
TESTVRAGEN = HOOFDMAP / "tests" / "rag_vragen.csv"
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://stamboom:stamboom@localhost:5432/stamboom")

MODEL = "intfloat/multilingual-e5-small"
STUK_TEKENS = 800         # streefgrootte van een stuk
KANDIDATEN = 20           # zoveel stukken per zoekmethode gaan naar de samenvoeging
RRF_K = 60                # gebruikelijke constante voor Reciprocal Rank Fusion
TOP = 4                   # zoveel stukken geeft zoek() terug

# Reranker: meertalige cross-encoder. Uitzetten met RERANKER=uit (bv. in compose.yml).
# Gemeten op tests/rag_vragen.csv (20 vragen, 10 kandidaten, op de CPU van de laptop):
#   zonder reranker                          18/20 in de top 4
#   BAAI/bge-reranker-v2-m3 (568M)           20/20, 5,6 s per zoekvraag (de eerste keuze)
#   cross-encoder/mmarco-mMiniLMv2-L12 (118M) 19/20, 0,5 s per zoekvraag (nu)
# De grote reranker was de traagste stap van heel RoyalBot (99 % van de tijd van
# zoek_in_verhalen). De kleine is 12 keer sneller voor één vraag minder.
RERANKER = os.getenv("RERANKER", "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1")
RERANK_AAN = RERANKER.lower() not in ("", "uit", "0", "false")
# Adaptief: eerst RERANK_KANDIDATEN stukken. Is het beste stuk dan nog onzeker (score <
# RERANK_DREMPEL), dan telkens RERANK_KANDIDATEN extra, tot RERANK_MAX.
# Zo kost een makkelijke vraag weinig tijd, en wordt een moeilijke toch gevonden.
RERANK_KANDIDATEN = 10
RERANK_MAX = 30
# Scores van 0 tot 1 (sigmoid). Gemeten met de kleine reranker (20 vragen, ook in kleine
# letters): gevonden telkens 0,82 of hoger; 12 vragen waarvan het antwoord niet in de bronnen
# staat meestal veel lager (0,00 tot 0,70), maar twee toch 0,81 en 0,91. De drempel vangt dus
# enkel de duidelijke gevallen; voor de rest beoordeelt het model zelf of het antwoord in de
# stukken staat (en zoekt het anders op Wikipedia, zie zoek_op_wikipedia in server.py).
# Met de grote reranker lag de grens lager: RERANK_DREMPEL=0.5.
DREMPELS = {"cross-encoder/mmarco-mMiniLMv2-L12-H384-v1": 0.8, "BAAI/bge-reranker-v2-m3": 0.5}
RERANK_DREMPEL = float(os.getenv("RERANK_DREMPEL", DREMPELS.get(RERANKER, 0.5)))

# Secties zonder lopende tekst (lijsten met bronnen, links ...): niet opnemen.
OVERSLAAN = {"referenties", "bronnen", "noten", "externe links", "externe link", "zie ook",
             "literatuur", "voetnoten", "bibliografie", "bronvermelding", "noten en referenties",
             "verder lezen", "stamboom", "galerij", "afbeeldingen", "kwartierstaat",
             "voorouders", "titels", "titulatuur", "onderscheidingen", "wapen",
             # Engels en Frans, voor artikels die live van Wikipedia komen (wikipedia_live.py)
             "references", "notes", "see also", "external links", "further reading",
             "bibliography", "sources", "titles, styles and honours", "honours", "ancestry",
             "arms", "notes et références", "références", "voir aussi", "liens externes",
             "bibliographie", "articles connexes", "distinctions et décorations", "ascendance",
             "armoiries"}

# ---------- opknippen ----------
KOP = re.compile(r"^(={2,6})\s*(.*?)\s*\1\s*$")


def secties(tekst):
    """Splitst een artikel op zijn koppen. Geeft (sectienaam, tekst) terug.

    Een subsectie krijgt het pad mee ("Koning > Koningskwestie"), zodat een stuk
    ook zonder de rest van het artikel duidelijk blijft.
    """
    pad, regels, uit = ["Inleiding"], [], []
    overslaan_vanaf = None  # niveau van een overgeslagen sectie: ook haar subsecties overslaan

    def bewaar():
        inhoud = "\n".join(regels).strip()
        if inhoud and overslaan_vanaf is None:
            uit.append((" > ".join(pad), inhoud))

    for regel in tekst.splitlines():
        kop = KOP.match(regel)
        if not kop:
            regels.append(regel)
            continue
        bewaar()
        regels = []
        niveau = len(kop.group(1)) - 1          # "== X ==" is niveau 1
        pad = pad[:niveau - 1] + [kop.group(2)]
        if overslaan_vanaf is not None and niveau <= overslaan_vanaf:
            overslaan_vanaf = None
        if overslaan_vanaf is None and kop.group(2).lower() in OVERSLAAN:
            overslaan_vanaf = niveau
    bewaar()
    return uit


def knip(tekst, grootte=STUK_TEKENS):
    """Knipt tekst in stukken van ongeveer `grootte` tekens.

    Alinea's worden samengevoegd zolang het stuk niet te groot wordt; een te lange
    alinea wordt op zinsgrenzen gesplitst.
    """
    delen = []
    for alinea in (a.strip() for a in tekst.split("\n")):
        if len(alinea) <= grootte:
            delen.append(alinea)
        else:
            delen += re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", alinea)

    stukken, huidig = [], ""
    for deel in filter(None, delen):
        if huidig and len(huidig) + 1 + len(deel) > grootte:
            stukken.append(huidig)
            huidig = deel
        else:
            huidig = f"{huidig}\n{deel}" if huidig else deel
    if huidig:
        # een klein restje bij het vorige stuk voegen in plaats van een los mini-stuk
        if stukken and len(huidig) < grootte // 4:
            stukken[-1] += "\n" + huidig
        else:
            stukken.append(huidig)
    return stukken


def stukken_uit_artikel(artikel):
    for sectie, tekst in secties(artikel["tekst"]):
        for stuk in knip(tekst):
            yield {"titel": artikel["titel"], "url": artikel["url"], "sectie": sectie,
                   "persoon_id": artikel.get("persoon_id"), "tekst": stuk}


# ---------- embeddings ----------
@cache
def model():
    # pas hier importeren: laden duurt even en is enkel nodig als we embeddings maken
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(MODEL)


def embed(teksten, soort):
    """E5-modellen verwachten "query: " voor een vraag en "passage: " voor een tekststuk."""
    return model().encode([f"{soort}: {t}" for t in teksten], normalize_embeddings=True,
                          batch_size=32, show_progress_bar=len(teksten) > 100)


def passage(stuk):
    # titel en sectie mee in de embedding: "Hij deed troonsafstand" zegt anders niet wie
    return f"{stuk['titel']} - {stuk['sectie']}\n{stuk['tekst']}"


# ---------- reranker ----------
@cache
def reranker():
    from sentence_transformers import CrossEncoder
    import torch
    # max_length 512 tokens: ruim genoeg voor een vraag plus een stuk van ~800 tekens.
    # Sigmoid: scores van 0 tot 1, ook voor rerankers die zelf ruwe scores geven.
    return CrossEncoder(RERANKER, max_length=512, activation_fn=torch.nn.Sigmoid())


def herrangschik(vraag, stukken):
    """Geeft de stukken een rerank_score (0 tot 1) en sorteert erop, adaptief.

    De stukken komen binnen in de volgorde van het hybride zoeken (RRF). Eerst worden de
    eerste RERANK_KANDIDATEN gescoord; is het beste stuk onzeker, dan de volgende
    RERANK_KANDIDATEN erbij, tot RERANK_MAX. Enkel de gescoorde stukken komen terug.
    """
    for rang, s in enumerate(stukken, 1):
        s["rang_rrf"] = rang
    gescoord = 0
    while gescoord < min(len(stukken), RERANK_MAX):
        nieuw = stukken[gescoord:gescoord + RERANK_KANDIDATEN]
        scores = reranker().predict([(vraag, passage(s)) for s in nieuw], batch_size=len(nieuw))
        for s, score in zip(nieuw, scores):
            s["rerank_score"] = float(score)
        gescoord += len(nieuw)
        if max(s["rerank_score"] for s in stukken[:gescoord]) >= RERANK_DREMPEL:
            break
    return sorted(stukken[:gescoord], key=lambda s: -s["rerank_score"])


# ---------- database ----------
def verbind():
    conn = psycopg.connect(DATABASE_URL)
    conn.execute(SCHEMA.read_text(encoding="utf-8"))   # maakt ook de vector-extensie aan
    conn.commit()
    register_vector(conn)
    return conn


def bouw():
    artikels = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(WIKI.glob("*.json"))]
    if not artikels:
        sys.exit(f"Geen artikels in {WIKI}. Draai eerst verhalen/wikipedia_ophalen.py.")
    stukken = [s for a in artikels for s in stukken_uit_artikel(a)]
    print(f"{len(artikels)} artikels -> {len(stukken)} stukken "
          f"(gemiddeld {sum(len(s['tekst']) for s in stukken) // len(stukken)} tekens)")

    print(f"Embeddings maken met {MODEL} ...")
    vectoren = embed([passage(s) for s in stukken], "passage")

    with verbind() as conn:
        bekend = {r[0] for r in conn.execute("SELECT id FROM personen")}
        if not bekend:
            print("[!] Tabel personen is leeg: draai eerst stamboom/naar_postgres.py "
                  "om stukken aan personen te koppelen.")
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("TRUNCATE stukken RESTART IDENTITY")
            cur.executemany(
                "INSERT INTO stukken (titel, url, sectie, persoon_id, tekst, embedding) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [(s["titel"], s["url"], s["sectie"],
                  s["persoon_id"] if s["persoon_id"] in bekend else None, s["tekst"], v)
                 for s, v in zip(stukken, vectoren)])
    print(f"{len(stukken)} stukken opgeslagen in de tabel stukken")


# ---------- zoeken ----------
# Woordenzoektocht: plainto_tsquery maakt van de vraag "woord1 & woord2 & ...": een stuk
# moet dan ALLE woorden (stammen, zonder stopwoorden) bevatten. Met WOORDEN_OF = True
# wordt dat "woord1 | woord2 | ...": elk stuk met minstens één woord telt mee.
# Gemeten met --test (20 vragen, zonder reranker): EN 18/20, OF 15/20. EN vindt minder
# stukken, maar wel de juiste, en RRF duwt die dan naar boven. Daarom staat EN standaard.
WOORDEN_OF = False

ZOEK_SQL = """
WITH betekenis AS (   -- de stukken die qua betekenis het dichtst bij de vraag liggen
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(vector)s) AS rang
    FROM stukken
    WHERE %(persoon)s::text IS NULL OR persoon_id = %(persoon)s   -- optioneel: enkel over één persoon
    ORDER BY embedding <=> %(vector)s LIMIT %(kandidaten)s
),
vraag AS (
    SELECT CASE WHEN %(of)s
                THEN replace(plainto_tsquery('dutch', %(vraag)s)::text, '&', '|')::tsquery
                ELSE plainto_tsquery('dutch', %(vraag)s) END AS q
),
woorden AS (          -- de stukken met de meeste woorden uit de vraag (Nederlandse woordstammen)
    SELECT id, row_number() OVER (ORDER BY ts_rank_cd(zoektekst, q) DESC, id) AS rang
    FROM stukken, vraag
    WHERE zoektekst @@ q AND (%(persoon)s::text IS NULL OR persoon_id = %(persoon)s)
    ORDER BY ts_rank_cd(zoektekst, q) DESC, id LIMIT %(kandidaten)s
)
-- Reciprocal Rank Fusion: hoog in één van beide lijsten telt, hoog in allebei telt het meest
SELECT s.id, s.titel, s.sectie, s.url, s.persoon_id, s.tekst, b.rang, w.rang,
       coalesce(1.0 / (%(k)s + b.rang), 0) + coalesce(1.0 / (%(k)s + w.rang), 0) AS score
FROM betekenis b FULL OUTER JOIN woorden w USING (id)
JOIN stukken s USING (id)
ORDER BY score DESC, id LIMIT %(top)s
"""


def zoek(vraag, top=TOP, conn=None, of=WOORDEN_OF, persoon_id=None, rerank=RERANK_AAN):
    """De `top` beste stukken voor een vraag, met hun plaats in beide zoeklijsten.

    Met persoon_id enkel in de stukken over die persoon (zijn of haar eigen artikel).
    Met rerank haalt het hybride zoeken RERANK_MAX kandidaten op (snel), en kiest de
    reranker daaruit de `top` beste (zie herrangschik: meestal zijn 10 al genoeg).
    """
    aantal = max(top, RERANK_MAX) if rerank else top
    eigen = conn is None
    conn = conn or verbind()
    try:
        # De HNSW-index zoekt eerst de dichtste buren en filtert pas daarna. Met een filter
        # op één persoon blijft er dan soms niets over. Een iteratieve scan (pgvector 0.8)
        # zoekt verder tot er genoeg stukken door de filter komen.
        conn.execute("SET hnsw.iterative_scan = relaxed_order")
        rijen = conn.execute(ZOEK_SQL, {"vector": embed([vraag], "query")[0], "vraag": vraag,
                                        "of": of, "kandidaten": KANDIDATEN, "k": RRF_K,
                                        "top": aantal, "persoon": persoon_id}).fetchall()
    finally:
        if eigen:
            conn.close()
    sleutels = ("id", "titel", "sectie", "url", "persoon_id", "tekst",
                "rang_betekenis", "rang_woorden", "score")
    stukken = [dict(zip(sleutels, r)) for r in rijen]
    if rerank:
        stukken = herrangschik(vraag, stukken)
    return stukken[:top]


def toon(vraag):
    print(f"\nVraag: {vraag}   (reranker: {RERANKER if RERANK_AAN else 'uit'})\n")
    stukken = zoek(vraag)
    if stukken and "rerank_score" in stukken[0]:
        print(f"Beste rerankerscore {stukken[0]['rerank_score']:.3f} (drempel {RERANK_DREMPEL})\n")
    for i, s in enumerate(stukken, 1):
        betekenis = s["rang_betekenis"] or "-"
        woorden = s["rang_woorden"] or "-"
        rerank = (f"reranker {s['rerank_score']:.3f}, plaats na RRF: {s['rang_rrf']}; "
                  if "rerank_score" in s else "")
        print(f"{i}. {s['titel']} > {s['sectie']}   ({rerank}RRF {s['score']:.4f}; "
              f"plaats op betekenis: {betekenis}, op woorden: {woorden})")
        print("   " + s["tekst"][:300].replace("\n", " ") + ("..." if len(s["tekst"]) > 300 else ""))
        print()


# ---------- testvragen ----------
def is_juist(stuk, verwacht):
    """Juist = uit een verwacht artikel (gescheiden door ";") én het sleutelwoord staat in het stuk."""
    return (stuk["titel"] in verwacht["titel"].split(";")
            and verwacht["sleutelwoord"].lower() in stuk["tekst"].lower())


def test():
    with TESTVRAGEN.open(encoding="utf-8") as f:
        vragen = list(csv.DictReader(f))
    opstellingen = [(False, False, "woorden met EN (plainto_tsquery), zonder reranker"),
                    (True, False, "woorden met OF (meeste woorden), zonder reranker")]
    if RERANK_AAN:
        opstellingen.append((False, True, f"woorden met EN, met reranker {RERANKER}"))
    with verbind() as conn:
        for of, rerank, naam in opstellingen:
            print(f"\n=== {naam} ===")
            juist = 0
            for v in vragen:
                top = zoek(v["vraag"], conn=conn, of=of, rerank=rerank)
                plaats = next((i for i, s in enumerate(top, 1) if is_juist(s, v)), None)
                juist += plaats is not None
                print(f"{'OK ' if plaats else 'NEE'} {f'#{plaats}' if plaats else '  '}  {v['vraag']}")
                if not plaats:
                    print("          gevonden: " + " | ".join(f"{s['titel']} > {s['sectie']}" for s in top))
            print(f"--> {juist}/{len(vragen)} met het juiste stuk in de top {TOP}")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        bouw()
    elif sys.argv[1] == "--test":
        test()
    else:
        toon(" ".join(sys.argv[1:]))
