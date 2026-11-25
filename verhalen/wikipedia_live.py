"""Live zoeken op Wikipedia, als het antwoord niet in de eigen bronnen (data/wiki/) staat.

Gebruikt door de tool zoek_op_wikipedia in server.py. Zo werkt het:
1. Welke artikels? Bij een persoon: zijn of haar artikel in het Nederlands, Engels en Frans
   (via de "sitelinks" van Wikidata, met de ID uit de stamboom). Zonder persoon: de eerste
   zoekresultaten voor een kort onderwerp (bv. "Koninklijke Schenking"). Zoeken op de hele
   vraag werkt niet: "Welke sport doet prins Emmanuel?" gaf o.a. een artikel over Harry Potter.
2. Alle artikels tegelijk ophalen (TextExtracts-API, zoals wikipedia_ophalen.py).
3. Per taal, in de volgorde van TALEN: opknippen zoals de eigen bronnen (rag.secties en
   rag.knip), de KANDIDATEN stukken die qua betekenis het dichtst bij de vraag liggen
   (embeddings) laten beoordelen door de reranker. Past een stuk goed (score >= drempel),
   dan stoppen we: de volgende taal is dan niet nodig.

Enkel *.wikipedia.org en wikidata.org: geen willekeurige websites in de prompt.
Uitzetten (bv. voor de evaluatie): VERHALEN_INTERNET=uit.
"""
import asyncio
import os

import httpx
import numpy as np

import rag
from wikipedia_ophalen import HEADERS   # Wikimedia vraagt een User-Agent met contactgegevens

AAN = os.getenv("VERHALEN_INTERNET", "aan").lower() not in ("uit", "0", "false", "nee")
TALEN = ["nl", "en", "fr"]       # in deze volgorde: Nederlands eerst
TIJDSLIMIET = 10                 # seconden per aanvraag naar Wikipedia
ZOEKRESULTATEN = 2               # zonder persoon: zoveel artikels per taal
MAX_STUKKEN = 60                 # per artikel (een lang artikel heeft er 100+; embeddings kosten tijd)
KANDIDATEN = 10                  # zoveel stukken per taal naar de reranker (~0,5 s)


def api(taal):
    return f"https://{taal}.wikipedia.org/w/api.php"


async def titels_van_persoon(client, q):
    """{taal: titel} van het Wikipedia-artikel over persoon q, via de sitelinks van Wikidata."""
    r = await client.get("https://www.wikidata.org/w/api.php", params={
        "action": "wbgetentities", "ids": q, "props": "sitelinks",
        "sitefilter": "|".join(f"{t}wiki" for t in TALEN), "format": "json"})
    r.raise_for_status()
    links = r.json().get("entities", {}).get(q, {}).get("sitelinks", {})
    return {t: links[f"{t}wiki"]["title"] for t in TALEN if f"{t}wiki" in links}


async def zoek_titels(client, taal, onderwerp):
    r = await client.get(api(taal), params={
        "action": "query", "list": "search", "srsearch": onderwerp, "srlimit": ZOEKRESULTATEN,
        "format": "json", "formatversion": 2})
    r.raise_for_status()
    return [x["title"] for x in r.json().get("query", {}).get("search", [])]


async def haal_tekst(client, taal, titel):
    """(echte titel, url, tekst) of None. De koppen blijven staan als "== Sectie ==", zodat
    rag.secties per sectie kan knippen, net als bij de eigen bronnen."""
    r = await client.get(api(taal), params={
        "action": "query", "prop": "extracts|info", "inprop": "url", "explaintext": 1,
        "exsectionformat": "wiki", "titles": titel, "redirects": 1, "format": "json",
        "formatversion": 2})
    r.raise_for_status()
    pagina = r.json()["query"]["pages"][0]
    if pagina.get("missing") or not pagina.get("extract"):
        return None
    return pagina["title"], pagina["fullurl"], pagina["extract"]


async def artikels(q=None, onderwerp="", overslaan=()):
    """{taal: [(titel, url, tekst)]}, alles tegelijk opgehaald.

    q: persoon-ID (of None); onderwerp: zoekterm als er geen persoon is.
    overslaan: Nederlandse titels die al in de eigen bronnen staan (die hielpen niet).
    """
    async with httpx.AsyncClient(headers=HEADERS, timeout=TIJDSLIMIET,
                                 follow_redirects=True) as client:
        gekozen = {t: [] for t in TALEN}
        if q:
            for taal, titel in (await titels_van_persoon(client, q)).items():
                gekozen[taal].append(titel)
        if onderwerp.strip():
            resultaten = await asyncio.gather(*(zoek_titels(client, t, onderwerp) for t in TALEN),
                                              return_exceptions=True)
            for taal, titels in zip(TALEN, resultaten):
                if not isinstance(titels, Exception):
                    gekozen[taal] += [t for t in titels if t not in gekozen[taal]]
        gekozen["nl"] = [t for t in gekozen["nl"] if t.lower() not in overslaan]
        taken = [(taal, titel) for taal in TALEN for titel in gekozen[taal]]
        teksten = await asyncio.gather(*(haal_tekst(client, taal, titel) for taal, titel in taken),
                                       return_exceptions=True)
    uit = {t: [] for t in TALEN}
    for (taal, _), tekst in zip(taken, teksten):
        if tekst and not isinstance(tekst, Exception):
            uit[taal].append(tekst)
    return uit


def stukken_van(taal, artikels_):
    for titel, url, tekst in artikels_:
        stukken = [{"titel": titel, "sectie": sectie, "tekst": stuk, "url": url, "taal": taal}
                   for sectie, inhoud in rag.secties(tekst) for stuk in rag.knip(inhoud)]
        yield from stukken[:MAX_STUKKEN]


def beste_stukken(vraag, stukken, top=rag.TOP):
    """De stukken met de beste rerankerscore: eerst de KANDIDATEN die qua betekenis het dichtst
    bij de vraag liggen (embeddings, zoals in de eigen bronnen), dan de reranker."""
    if not stukken:
        return []
    vectoren = rag.embed([rag.passage(s) for s in stukken], "passage")
    gelijkenis = vectoren @ rag.embed([vraag], "query")[0]
    kandidaten = [stukken[i] for i in np.argsort(-gelijkenis)[:KANDIDATEN]]
    if not rag.RERANK_AAN:
        return kandidaten[:top]
    scores = rag.reranker().predict([(vraag, rag.passage(s)) for s in kandidaten],
                                    batch_size=len(kandidaten))
    for s, score in zip(kandidaten, scores):
        s["rerank_score"] = float(score)
    return sorted(kandidaten, key=lambda s: -s["rerank_score"])[:top]


async def zoek(vraag, q=None, onderwerp="", overslaan=()):
    """De beste stukken van Wikipedia voor een vraag, taal per taal (TALEN).

    Geeft (stukken, goed) terug: goed = het beste stuk haalt de drempel van de reranker.
    """
    per_taal = await artikels(q, onderwerp, overslaan)
    beste = []
    for taal in TALEN:
        stukken = list(stukken_van(taal, per_taal[taal]))
        if not stukken:
            continue
        # rekenwerk (embeddings, reranker) in een thread: de server blijft bereikbaar
        gevonden = await asyncio.to_thread(beste_stukken, vraag, stukken)
        if not beste or gevonden[0].get("rerank_score", 0) > beste[0].get("rerank_score", 0):
            beste = gevonden
        if gevonden and gevonden[0].get("rerank_score", 1) >= rag.RERANK_DREMPEL:
            return gevonden, True
    return beste, False
