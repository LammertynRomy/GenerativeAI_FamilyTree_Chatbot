"""De beelden-MCP-server: illustraties met een diffusiemodel (FLUX.1 Kontext [pro] op Azure AI Foundry).

RoyalBot verzint niets, ook geen gezichten. Daarom maakt het diffusiemodel nooit "zomaar" een beeld:
- portret(persoon, stijl): het ECHTE portret uit Wikidata (P18, een bestand op Wikimedia Commons) is
  het startbeeld. FLUX.1 Kontext verandert enkel de stijl (image-to-image); gezicht, houding en
  kledij blijven die van het echte portret.
- illustratie(gebeurtenis, stijl): de beschrijving van het beeld komt uit de Wikipedia-stukken die
  de verhalen-server vindt (RAG). gpt-4.1-mini zet die stukken om naar een Engelse beeldprompt,
  met enkel details uit de tekst; FLUX maakt er een beeld van (text-to-image).

    agent ──► beelden-MCP (deze server)
                ├─ portret:     P18 via de wikidata-module (externe Wikidata-MCP, met cache)
                │               → foto van Wikimedia Commons → FLUX met input_image
                └─ illustratie: zoek_in_verhalen op de verhalen-MCP (server naar server)
                                → beeldprompt (gpt-4.1-mini) → FLUX enkel met tekst

FLUX gebruiken we via de route van Black Forest Labs op Azure
(/providers/blackforestlabs/v1/flux-kontext-pro): de OpenAI-route weigert Kontext.

Guardrails:
- enkel personen uit de stamboom (zelfde naamzoeker als de andere servers);
- enkel stijlen uit STIJLEN: allemaal duidelijk kunst, geen fotorealisme. Zo kan er ook van wie
  nog leeft nooit een "echte foto" (deepfake) gemaakt worden;
- elk resultaat heeft een "label" (AI-illustratie) en een "bron" (het echte portret of de artikels).

Cache: elk beeld komt in data/beelden/ (niet in Git), met de gegevens ernaast in een .json.
Dezelfde vraag (persoon of gebeurtenis + stijl) geeft meteen het bewaarde beeld: dat kost niets
(~$0,04 per nieuw beeld) en maakt de demo herhaalbaar.

Nodig in .env: AZURE_BEELD_ENDPOINT, AZURE_BEELD_API_KEY, AZURE_BEELD_DEPLOYMENT (zie .env.example).
De server luistert op poort 8003 (endpoint /mcp); andere containers: http://beelden:8003/mcp.
"""
import asyncio
import base64
import hashlib
import importlib.util
import json
import logging
import os
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import quote

import requests
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp import FastMCP

HOOFDMAP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOOFDMAP / "stamboom"))  # personen.py: namen opzoeken

from personen import kies_persoon, kort  # noqa: E402

# wikidata/server.py inladen via zijn pad ("import server" zou ook stamboom/server.py kunnen zijn):
# zo gebruiken we dezelfde externe Wikidata-MCP, dezelfde cache en dezelfde graaf.
_spec = importlib.util.spec_from_file_location("wikidata_server", HOOFDMAP / "wikidata" / "server.py")
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)
G = wd.G

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("beelden")

VERHALEN_URL = os.getenv("VERHALEN_URL", "http://localhost:8001/mcp")
ENDPOINT = os.getenv("AZURE_BEELD_ENDPOINT", "").rstrip("/")
SLEUTEL = os.getenv("AZURE_BEELD_API_KEY", "")
DEPLOYMENT = os.getenv("AZURE_BEELD_DEPLOYMENT", "FLUX.1-Kontext-pro")
MODELNAAM = "FLUX.1 Kontext"
TIJDSLIMIET = 120               # seconden voor het beeldmodel
MAP = HOOFDMAP / "data" / "beelden"
# Wikimedia vraagt een User-Agent die zegt wie de aanvraag doet (zonder persoonsgegevens).
USER_AGENT = "RoyalBot/1.0 (studentenproject; Belgische koninklijke familie)"

mcp = FastMCP("beelden", host="0.0.0.0", port=8003)


# ---------- stijlen ----------
# Nederlandse naam -> (Engelse beschrijving voor het model, andere namen die de gebruiker kan gebruiken).
# Bewust geen enkele fotorealistische stijl: een beeld is altijd herkenbaar als kunstwerk.
STIJLEN = {
    "olieverfschilderij": ("a classical oil painting with visible brushstrokes, like a 19th-century royal portrait",
                           ["olieverf", "schilderij", "klassiek"]),
    "aquarel": ("a soft watercolor painting on textured paper", ["waterverf"]),
    "potloodtekening": ("a detailed graphite pencil drawing on white paper", ["potlood", "tekening", "schets"]),
    "houtskooltekening": ("an expressive charcoal drawing on paper", ["houtskool"]),
    "strip": ("a Belgian ligne claire comic book illustration with clean outlines and flat colors",
              ["stripverhaal", "stripfiguur", "cartoon", "ligne claire"]),
    "pop-art": ("a pop art print with bold flat colors and halftone dots", ["popart"]),
    "art nouveau": ("an Art Nouveau poster with flowing decorative lines and ornamental borders",
                    ["jugendstil"]),
    "glas-in-lood": ("a stained glass window with dark lead lines and luminous colors", ["glasraam"]),
    "postzegel": ("a vintage engraved postage stamp illustration, without any text or numbers", ["zegel"]),
    "Japanse houtsnede": ("a Japanese ukiyo-e woodblock print", ["ukiyo-e", "houtsnede"]),
    "mozaïek": ("an ancient mosaic made of small stone tiles", []),
    "kinderboek": ("a gentle, colorful children's book illustration", ["kinderboekillustratie"]),
}
STANDAARD_STIJL = "olieverfschilderij"


def normaal(tekst):
    """Kleine letters, zonder accenten."""
    tekst = unicodedata.normalize("NFKD", tekst.lower())
    return "".join(c for c in tekst if not unicodedata.combining(c))


def _stijlnamen():
    """[(genormaliseerde naam, stijl)], langste eerst: "houtskooltekening" vóór "tekening"."""
    namen = [(normaal(s), s) for s in STIJLEN] + [(normaal(a), s) for s, (_, andere) in STIJLEN.items()
                                                   for a in andere]
    return sorted(namen, key=lambda x: -len(x[0]))


def kies_stijl(gevraagd):
    """'als stripfiguur' -> 'strip'. Leeg -> de standaardstijl. Onbekend -> None."""
    tekst = normaal(gevraagd or "").strip()
    if not tekst:
        return STANDAARD_STIJL
    return next((s for naam, s in _stijlnamen() if naam in tekst), None)


def stijl_fout(gevraagd):
    return {"fout": f"De stijl '{gevraagd}' kan niet. RoyalBot maakt enkel duidelijk artistieke beelden, "
                    f"nooit fotorealistische. Kies een van: {', '.join(STIJLEN)}.",
            "vraag_aan_gebruiker": f"In welke stijl wil je het beeld: {', '.join(STIJLEN)}?"}


# ---------- het beeldmodel (FLUX.1 Kontext op Azure AI Foundry) ----------
def bfl_urls():
    """De adressen van de Black Forest Labs-route van Azure voor FLUX.1 Kontext.

    De OpenAI-route (/openai/v1/images/edits) weigert Kontext ("Model not supported with
    Responses API"), dus gebruiken we de eigen route van Black Forest Labs. Microsoft noemt
    daarvoor de host <naam>.api.cognitive.microsoft.com; we proberen ook het ingevulde endpoint.
    """
    pad = "/providers/blackforestlabs/v1/flux-kontext-pro?api-version=preview"
    urls = [ENDPOINT + pad]
    naam = re.match(r"https://([^.]+)\.", ENDPOINT)
    if naam:
        urls.append(f"https://{naam.group(1)}.api.cognitive.microsoft.com{pad}")
    return list(dict.fromkeys(urls))


def download(url):
    antwoord = requests.get(url, timeout=60)
    antwoord.raise_for_status()
    return antwoord.content


def beeld_uit(antwoord):
    """Haalt het beeld uit het antwoord van de BFL-route. De documentatie noemt enkel "een URL
    of base64", dus we aanvaarden de gangbare vormen (Azure: data[0], BFL: result.sample)."""
    kandidaten = []
    if isinstance(antwoord.get("data"), list) and antwoord["data"]:
        kandidaten.append(antwoord["data"][0])
    kandidaten += [antwoord.get("result") or {}, antwoord]
    for k in kandidaten:
        if not isinstance(k, dict):
            continue
        for veld in ("b64_json", "image", "base64"):
            if isinstance(k.get(veld), str) and not k[veld].startswith("http"):
                return base64.b64decode(k[veld])
        for veld in ("url", "sample", "image"):
            if isinstance(k.get(veld), str) and k[veld].startswith("http"):
                return download(k[veld])
    return None


def flux(prompt, startbeeld=None):
    """Vraagt één beeld aan FLUX.1 Kontext. Met startbeeld: image-to-image (het startbeeld gaat
    mee als base64 in input_image), zonder: text-to-image. Geeft de bytes van het beeld terug."""
    body = {"model": DEPLOYMENT, "prompt": prompt, "output_format": "png"}
    if startbeeld:
        body["input_image"] = base64.b64encode(Path(startbeeld).read_bytes()).decode()
    else:
        body["aspect_ratio"] = "1:1"
    hoofding = {"Content-Type": "application/json", "Authorization": f"Bearer {SLEUTEL}", "api-key": SLEUTEL}
    for url in bfl_urls():
        r = requests.post(url, headers=hoofding, json=body, timeout=TIJDSLIMIET)
        if r.status_code == 404:          # deze host kent de route niet: probeer de volgende
            log.info("BFL-route niet gevonden op %s", url.split("/providers")[0])
            continue
        if not r.ok:
            raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
        antwoord = r.json()
        # BFL kan ook asynchroon werken: dan krijg je een polling_url en vraag je het resultaat op
        if antwoord.get("polling_url") and not beeld_uit(antwoord):
            antwoord = wacht_op(antwoord["polling_url"], hoofding)
        beeld = beeld_uit(antwoord)
        if beeld is None:
            raise RuntimeError(f"Onverwacht antwoord van het beeldmodel (sleutels: {sorted(antwoord)})")
        return beeld
    raise RuntimeError("De BFL-route voor FLUX.1 Kontext is op geen enkele host gevonden (404).")


def wacht_op(polling_url, hoofding, pogingen=60):
    import time
    for _ in range(pogingen):
        r = requests.get(polling_url, headers=hoofding, timeout=30)
        r.raise_for_status()
        antwoord = r.json()
        if antwoord.get("status") in ("Ready", "succeeded", "completed"):
            return antwoord
        if antwoord.get("status") in ("Error", "Failed", "failed", "Content Moderated", "Request Moderated"):
            raise RuntimeError(f"Beeldmodel: {antwoord.get('status')}")
        time.sleep(1)
    raise TimeoutError("Het beeldmodel deed er te lang over.")


def beeldmodel_fout(e=None):
    if e is not None:
        log.warning("Beeldmodel: %s", e)
    return {"fout": "Het beeldmodel (FLUX.1 Kontext op Azure) is nu niet bereikbaar of weigerde het "
                    "beeld. Zeg dat het maken van een beeld nu niet lukt."}


# ---------- cache ----------
def sleutel(soort, onderwerp, stijl):
    return hashlib.sha1(f"{soort}|{normaal(onderwerp).strip()}|{stijl}|{DEPLOYMENT}".encode()).hexdigest()[:16]


def uit_cache(naam):
    gegevens = MAP / f"{naam}.json"
    if gegevens.exists() and (MAP / f"{naam}.png").exists():
        uit = json.loads(gegevens.read_text(encoding="utf-8"))
        uit["uit_cache"] = True
        return uit
    return None


def bewaar(naam, beeld, uit):
    MAP.mkdir(parents=True, exist_ok=True)
    (MAP / f"{naam}.png").write_bytes(beeld)
    uit["beeld"] = f"data/beelden/{naam}.png"     # relatief tot de projectmap (zelfde in elke container)
    (MAP / f"{naam}.json").write_text(json.dumps(uit, ensure_ascii=False, indent=1), encoding="utf-8")
    return uit


# ---------- portret ----------
async def portret_bestand(q):
    """De bestandsnaam van het portret op Wikimedia Commons (Wikidata P18), of None.
    Bij meerdere beelden: het beeld met rang "preferred", anders het eerste."""
    teksten, _ = await wd.uitspraken(q, ["P18"])
    uitspraken = [u for u in wd.ontleed(teksten["P18"]) if u["rang"] != "deprecated" and u["waarde"]]
    if not uitspraken:
        return None
    gekozen = next((u for u in uitspraken if u["rang"] == "preferred"), uitspraken[0])
    return gekozen["waarde"]["label"]


def commons_url(bestand, breedte=None):
    url = f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(bestand.replace(' ', '_'))}"
    return url + (f"?width={breedte}" if breedte else "")


def download_portret(q, bestand):
    """Downloadt het echte portret (1024 pixels breed) naar data/beelden/bron/<Q>.jpg."""
    pad = MAP / "bron" / f"{q}{Path(bestand).suffix.lower() or '.jpg'}"
    if not pad.exists():
        antwoord = requests.get(commons_url(bestand, 1024), headers={"User-Agent": USER_AGENT}, timeout=30)
        antwoord.raise_for_status()
        pad.parent.mkdir(parents=True, exist_ok=True)
        pad.write_bytes(antwoord.content)
    return pad


PORTRET_PROMPT = ("Restyle this portrait as {stijl}. Keep the person's face, facial features, identity, "
                  "pose, hairstyle and clothing the same. Make it clearly an artwork, not a photograph. "
                  "Do not add any text, letters or watermarks.")


@mcp.tool()
async def portret(persoon: str, stijl: str = "") -> dict:
    """Maakt een portret van een persoon uit de stamboom in een artistieke stijl, met een diffusiemodel.

    Gebruik dit als de gebruiker een portret, schilderij, tekening of afbeelding van een PERSOON
    vraagt (bv. "Maak een portret van Leopold I als strip", "Teken Boudewijn in aquarel").
    persoon: de naam zoals in de vraag (bv. "Boudewijn") of een ID.
    stijl: de stijl zoals in de vraag (bv. "strip", "aquarel"); leeg = olieverfschilderij.
    Het beeld vertrekt van het ECHTE portret uit Wikidata; enkel de stijl verandert.
    Geeft een "samenvatting" terug: neem die over. Het beeld zelf wordt onder het antwoord getoond;
    beschrijf het niet zelf.
    """
    q, fout, opmerking = kies_persoon(G, persoon)
    if fout:
        return fout
    gekozen_stijl = kies_stijl(stijl)
    if gekozen_stijl is None:
        return stijl_fout(stijl)
    info = kort(G, q)
    naam = sleutel("portret", q, gekozen_stijl)
    uit = uit_cache(naam)
    if uit is None:
        if not ENDPOINT or not SLEUTEL:
            return beeldmodel_fout()
        try:
            bestand = await portret_bestand(q)
        except ConnectionError:
            return {"fout": "Wikidata is niet bereikbaar, dus het echte portret kan niet opgehaald worden. "
                            "Zeg dat het nu niet lukt."}
        if not bestand:
            return {"fout": f"Er staat geen portret van {info['naam']} in Wikidata, dus RoyalBot kan geen "
                            "beeld maken (we verzinnen geen gezichten). Zeg dat."}
        try:
            startbeeld = await asyncio.to_thread(download_portret, q, bestand)
            beeld = await asyncio.to_thread(flux, PORTRET_PROMPT.format(stijl=STIJLEN[gekozen_stijl][0]),
                                            startbeeld)
        except requests.RequestException as e:
            log.warning("Portret downloaden of beeld ophalen: %s", e)
            return {"fout": "Het echte portret of het nieuwe beeld kon niet gedownload worden. "
                            "Zeg dat het nu niet lukt."}
        except Exception as e:   # het beeldmodel: geen verbinding, weigering, verkeerde gegevens
            return beeldmodel_fout(e)
        uit = bewaar(naam, beeld, {
            "soort": "portret", "persoon": info, "stijl": gekozen_stijl,
            "label": f"AI-illustratie ({MODELNAAM}) in de stijl {gekozen_stijl}, gemaakt van het echte "
                     f"portret uit Wikidata. Geen echte foto.",
            "origineel": commons_url(bestand),
            "bron": [commons_url(bestand), f"https://www.wikidata.org/wiki/{q}#P18"],
            "samenvatting": f"Hier is een portret van {info['naam']} als {gekozen_stijl}. Het is een "
                            f"AI-illustratie, gemaakt met het diffusiemodel {MODELNAAM} op basis van het "
                            f"echte portret uit Wikidata.",
        })
    if opmerking:
        uit["opmerking"] = opmerking
    return uit


# ---------- illustratie van een gebeurtenis ----------
async def zoek_verhalen(vraag):
    """Roept zoek_in_verhalen aan op de verhalen-MCP-server (deze server is daar een client van)."""
    async with streamablehttp_client(VERHALEN_URL, timeout=60) as (lees, schrijf, _):
        async with ClientSession(lees, schrijf) as sessie:
            await sessie.initialize()
            res = await sessie.call_tool("zoek_in_verhalen", {"vraag": vraag})
    tekst = "".join(getattr(b, "text", "") for b in res.content)
    if res.isError:
        raise RuntimeError(tekst[:200])
    return json.loads(tekst)


SCENE = """Je krijgt stukken uit Wikipedia over een gebeurtenis uit de geschiedenis van de Belgische koninklijke familie.
Schrijf in het Engels een beschrijving van ÉÉN beeld van die gebeurtenis, voor een beeldgenerator, hoogstens 80 woorden.
- Gebruik enkel wat in de stukken staat: wie, wat, waar en wanneer. Verzin geen andere personen of details.
- Beschrijf kledij, gebouwen en omgeving zoals ze waren in die tijd.
- Geen tekst, letters of opschriften in het beeld.
- Geen bloed, wonden of geweld in beeld: toon het moment ingetogen.
Geef enkel de beschrijving.

Gebeurtenis: {gebeurtenis}

Stukken:
{stukken}"""


async def beeldbeschrijving(gebeurtenis, stukken):
    """gpt-4.1-mini zet de gevonden stukken om naar een Engelse beeldprompt."""
    from langchain_openai import AzureChatOpenAI
    model = AzureChatOpenAI(azure_deployment=os.getenv("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1-mini"),
                            api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"),
                            temperature=0, max_retries=6)
    tekst = "\n\n".join(f"[{s['titel']} > {s['sectie']}]\n{s['tekst']}" for s in stukken)
    antwoord = await model.ainvoke(SCENE.format(gebeurtenis=gebeurtenis, stukken=tekst))
    return antwoord.content.strip()


@mcp.tool()
async def illustratie(gebeurtenis: str, stijl: str = "") -> dict:
    """Maakt een illustratie van een gebeurtenis uit de geschiedenis van de familie, met een diffusiemodel.

    Gebruik dit als de gebruiker een beeld, illustratie of tekening van een GEBEURTENIS vraagt
    (bv. "Toon de eedaflegging van Leopold I", "Illustreer het ongeval van koningin Astrid als aquarel").
    gebeurtenis: de gebeurtenis zoals in de vraag. stijl: zoals in de vraag; leeg = olieverfschilderij.
    Het beeld is gebaseerd op de Wikipedia-stukken die over de gebeurtenis gevonden worden.
    Geeft een "samenvatting" terug: neem die over. Het beeld zelf wordt onder het antwoord getoond;
    beschrijf het niet zelf.
    """
    gekozen_stijl = kies_stijl(stijl)
    if gekozen_stijl is None:
        return stijl_fout(stijl)
    naam = sleutel("illustratie", gebeurtenis, gekozen_stijl)
    uit = uit_cache(naam)
    if uit is not None:
        return uit
    if not ENDPOINT or not SLEUTEL:
        return beeldmodel_fout()
    try:
        gevonden = await zoek_verhalen(gebeurtenis)
    except Exception as e:
        log.warning("Verhalen-server: %s", e)
        return {"fout": "De verhalen zijn niet bereikbaar, dus er is geen bron voor het beeld. "
                        "Zeg dat het nu niet lukt."}
    if gevonden.get("fout") or gevonden.get("melding") or not gevonden.get("stukken"):
        return {"fout": f"Over '{gebeurtenis}' staat niets bruikbaars in de bronnen, dus RoyalBot maakt "
                        "er geen beeld van (we verzinnen niets). Zeg dat."}
    stukken = gevonden["stukken"][:3]
    try:
        scene = await beeldbeschrijving(gebeurtenis, stukken)
        prompt = (f"{scene} Style: {STIJLEN[gekozen_stijl][0]}. Clearly an artwork, not a photograph. "
                  "No text, letters or watermarks.")
        beeld = await asyncio.to_thread(flux, prompt)
    except Exception as e:
        return beeldmodel_fout(e)
    bronnen = list(dict.fromkeys(s["bron"] for s in stukken))
    return bewaar(naam, beeld, {
        "soort": "illustratie", "gebeurtenis": gebeurtenis, "stijl": gekozen_stijl,
        "label": f"AI-illustratie ({MODELNAAM}) in de stijl {gekozen_stijl}, gebaseerd op Wikipedia. "
                 "Geen echte foto.",
        "prompt": prompt,
        "bron": bronnen,
        "samenvatting": f"Hier is een illustratie van {gebeurtenis} als {gekozen_stijl}. Het is een "
                        f"AI-illustratie, gemaakt met het diffusiemodel {MODELNAAM}; de beschrijving van "
                        f"het beeld komt uit de gevonden Wikipedia-artikels.",
    })


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
