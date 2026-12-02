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
# FLUX.2 [pro] enkel voor groepsportretten (meerdere referentiebeelden). Leeg = niet gedeployed:
# dan maakt onze code een collage van de portretten en gaat die naar FLUX.1 Kontext.
DEPLOYMENT2 = os.getenv("AZURE_BEELD2_DEPLOYMENT", "").strip()
MODELNAAM2 = "FLUX.2 [pro]"
MAX_GROEP = 6                   # meer personen: de gezichten worden te klein
TIJDSLIMIET = 120               # seconden voor FLUX.1 Kontext (één beeld)
# FLUX.2 met meerdere referentiebeelden doet er langer over: een eigen, ruimere tijdslimiet.
TIJDSLIMIET2 = int(os.getenv("AZURE_BEELD2_TIJDSLIMIET", "240"))   # onder de 300 s van de app en de MCP-client
MAX_ZIJDE = 1024                # referentiebeelden verkleinen tot zo groot (sneller en goedkoper)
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


@mcp.tool()
def stijlen() -> dict:
    """De stijlen waarin RoyalBot een portret of illustratie kan maken.

    Gebruik dit als de gebruiker vraagt welke stijlen er zijn of welke stijl hij kan kiezen
    (bv. "Welke stijlen zijn er?", "Welke andere stijlen naast strip?"). Maakt geen beeld.
    """
    lijst = list(STIJLEN)
    return {"stijlen": lijst, "standaard": STANDAARD_STIJL,
            "samenvatting": f"RoyalBot kan portretten en illustraties maken in deze stijlen: "
                            f"{', '.join(lijst[:-1])} en {lijst[-1]}. Zonder stijl wordt het een "
                            f"{STANDAARD_STIJL}. Fotorealistische beelden maakt RoyalBot niet."}


# ---------- het beeldmodel (FLUX.1 Kontext op Azure AI Foundry) ----------
def bfl_urls(modelpad="flux-kontext-pro"):
    """De adressen van de Black Forest Labs-route van Azure voor een FLUX-model.

    De OpenAI-route (/openai/v1/images/edits) weigert Kontext ("Model not supported with
    Responses API"), dus gebruiken we de eigen route van Black Forest Labs. Microsoft noemt
    daarvoor de host <naam>.api.cognitive.microsoft.com; we proberen ook het ingevulde endpoint.
    """
    pad = f"/providers/blackforestlabs/v1/{modelpad}?api-version=preview"
    urls = [ENDPOINT + pad]
    naam = re.match(r"https://([^.]+)\.", ENDPOINT)
    if naam:
        urls.append(f"https://{naam.group(1)}.api.cognitive.microsoft.com{pad}")
    return list(dict.fromkeys(urls))


def download_url(url):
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
                return download_url(k[veld])
    return None


class RouteNietGevonden(RuntimeError):
    """De BFL-route van dit model bestaat niet op de resource (niet gedeployed)."""


def bfl(modelpad, body, modelnaam, tijdslimiet=TIJDSLIMIET):
    """Stuurt één aanvraag naar de BFL-route van Azure en geeft de bytes van het beeld terug."""
    hoofding = {"Content-Type": "application/json", "Authorization": f"Bearer {SLEUTEL}", "api-key": SLEUTEL}
    for url in bfl_urls(modelpad):
        r = requests.post(url, headers=hoofding, json=body, timeout=tijdslimiet)
        if r.status_code == 404:          # deze host kent de route niet: probeer de volgende
            log.info("BFL-route %s niet gevonden op %s", modelpad, url.split("/providers")[0])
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
    raise RouteNietGevonden(f"De BFL-route voor {modelnaam} is op geen enkele host gevonden (404).")


def base64_van(pad, max_zijde=MAX_ZIJDE):
    """Het beeld als base64, verkleind tot hoogstens max_zijde pixels. Commons geeft soms een
    groter beeld dan gevraagd (tot 1280x1920); het model rekent ook de pixels van de invoer, dus
    een groot referentiebeeld maakt de aanvraag trager en duurder zonder beter resultaat."""
    import io
    from PIL import Image
    beeld = Image.open(pad).convert("RGB")
    beeld.thumbnail((max_zijde, max_zijde))
    buffer = io.BytesIO()
    beeld.save(buffer, format="JPEG", quality=90)
    return base64.b64encode(buffer.getvalue()).decode()


def flux(prompt, startbeeld=None):
    """Vraagt één beeld aan FLUX.1 Kontext. Met startbeeld: image-to-image (het startbeeld gaat
    mee als base64 in input_image), zonder: text-to-image. Geeft de bytes van het beeld terug."""
    body = {"model": DEPLOYMENT, "prompt": prompt, "output_format": "png"}
    if startbeeld:
        body["input_image"] = base64_van(startbeeld)
    else:
        body["aspect_ratio"] = "1:1"
    return bfl("flux-kontext-pro", body, MODELNAAM)


def flux2(prompt, startbeelden):
    """Vraagt één beeld aan FLUX.2 [pro] met meerdere referentiebeelden (input_image,
    input_image_2, ...): enkel voor groepsportretten. Liggend formaat, plaats voor iedereen."""
    body = {"model": DEPLOYMENT2, "prompt": prompt, "output_format": "png", "width": 1536, "height": 1024}
    for i, pad in enumerate(startbeelden, 1):
        body["input_image" if i == 1 else f"input_image_{i}"] = base64_van(pad)
    return bfl("flux-2-pro", body, MODELNAAM2, TIJDSLIMIET2)


def collage(paden):
    """Zet de portretten even hoog naast elkaar in één beeld (voor FLUX.1 Kontext, dat maar
    één startbeeld aanvaardt). Geeft het pad van de collage terug."""
    from PIL import Image
    hoogte = 768
    beelden = []
    for pad in paden:
        b = Image.open(pad).convert("RGB")
        beelden.append(b.resize((max(1, round(b.width * hoogte / b.height)), hoogte)))
    doek = Image.new("RGB", (sum(b.width for b in beelden), hoogte), "white")
    x = 0
    for b in beelden:
        doek.paste(b, (x, 0))
        x += b.width
    doel = MAP / "bron" / ("collage_" + hashlib.sha1("|".join(map(str, paden)).encode()).hexdigest()[:10] + ".jpg")
    doel.parent.mkdir(parents=True, exist_ok=True)
    doek.save(doel, quality=90)
    return doel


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
JAAR = re.compile(r"\b(1\d{3}|20\d{2})\b")


def korte_naam(bestand, lengte=60):
    """'Leopold_ii_garter_knight.jpg' -> 'Leopold ii garter knight' (ingekort als hij lang is)."""
    tekst = Path(bestand).stem.replace("_", " ").strip()
    return tekst if len(tekst) <= lengte else tekst[:lengte].rsplit(" ", 1)[0] + " ..."


async def portret_bestanden(q):
    """Alle portretten van persoon q in Wikidata (P18, bestanden op Wikimedia Commons).

    Geeft een lijst [{"bestand", "jaar", "label"}]: het jaartal komt uit de kwalificatie
    "tijdstip" (P585). label is waarmee de gebruiker de foto kan kiezen: het jaartal, of zonder
    jaartal (of als twee foto's hetzelfde jaartal hebben) een korte versie van de bestandsnaam.
    Het beeld met rang "preferred" staat eerst (dat is de standaard bij één foto)."""
    teksten, _ = await wd.uitspraken(q, ["P18"])
    uitspraken = [u for u in wd.ontleed(teksten["P18"]) if u["rang"] != "deprecated" and u["waarde"]]
    uitspraken.sort(key=lambda u: u["rang"] != "preferred")
    fotos = []
    for u in uitspraken:
        tijdstip = " ".join(w["label"] for w in u["kwalificaties"].get("P585", []))
        jaar = (JAAR.search(tijdstip) or [None])[0]
        fotos.append({"bestand": u["waarde"]["label"], "jaar": jaar})
    jaren = [f["jaar"] for f in fotos]
    for f in fotos:
        dubbel = jaren.count(f["jaar"]) > 1
        f["label"] = f["jaar"] if f["jaar"] and not dubbel else korte_naam(f["bestand"])
    return fotos


def kies_foto(fotos, gevraagd):
    """De foto die bij de keuze van de gebruiker past ("2010", "die uit 1993", "de tweede",
    een stuk van de bestandsnaam), of None."""
    tekst = normaal(gevraagd or "").strip()
    if not tekst:
        return None
    jaren = JAAR.findall(tekst)
    for f in fotos:                                     # een jaartal
        if f["jaar"] and f["jaar"] in jaren:
            return f
    for f in fotos:                                     # (een stuk van) de bestandsnaam
        naam = normaal(korte_naam(f["bestand"], 200))
        if tekst in naam or normaal(f["label"]) in tekst:
            return f
    rangen = {"1": 0, "eerste": 0, "2": 1, "tweede": 1, "3": 2, "derde": 2, "4": 3, "vierde": 3}
    for woord, i in rangen.items():                     # "de eerste", "foto 2"
        if re.search(rf"\b{woord}\b", tekst) and i < len(fotos):
            return fotos[i]
    return None


def fotokeuze(info, fotos, gevraagd=""):
    """Een kant-en-klare terugvraag als er meerdere portretten zijn, met voorbeeldjes."""
    opties = [f"de foto uit {f['label']}" if f["label"] == f["jaar"] else f"de foto \"{f['label']}\""
              for f in fotos]
    keuzes = ", ".join(opties[:-1]) + f" of {opties[-1]}"
    vraag = (f"Van {info['naam']} staan er {len(fotos)} foto's in Wikidata. Van welke foto wil je "
             f"vertrekken: {keuzes}?")
    if gevraagd:
        vraag = f"'{gevraagd}' past bij geen enkele foto. " + vraag
    return {"persoon": info, "vraag_aan_gebruiker": vraag,
            "fotokeuze": [{"label": f["label"], "bestand": f["bestand"], "jaar": f["jaar"],
                           "origineel": commons_url(f["bestand"])} for f in fotos]}


def commons_url(bestand, breedte=None):
    url = f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(bestand.replace(' ', '_'))}"
    return url + (f"?width={breedte}" if breedte else "")


def download_commons(bestand, breedte, map_):
    """Downloadt een bestand van Wikimedia Commons (zo breed) naar data/beelden/<map_>/."""
    code = hashlib.sha1(bestand.encode()).hexdigest()[:10]
    pad = MAP / map_ / f"{code}{Path(bestand).suffix.lower() or '.jpg'}"
    if not pad.exists():
        antwoord = requests.get(commons_url(bestand, breedte), headers={"User-Agent": USER_AGENT}, timeout=30)
        antwoord.raise_for_status()
        pad.parent.mkdir(parents=True, exist_ok=True)
        pad.write_bytes(antwoord.content)
    return pad


def download_portret(q, bestand):
    """Het echte portret, 1024 pixels breed: het startbeeld voor FLUX."""
    return download_commons(bestand, 1024, "bron")


def download_voorbeeld(bestand):
    """Een klein voorbeeldje (240 pixels breed) om in de chat te kiezen. Geeft het pad relatief
    tot de projectmap terug (zoals "beeld"), of None als het niet lukt."""
    try:
        return download_commons(bestand, 240, "keuze").relative_to(HOOFDMAP).as_posix()
    except (requests.RequestException, OSError) as e:
        log.warning("Voorbeeldje downloaden: %s", e)
        return None


PORTRET_PROMPT = ("Restyle this portrait as {stijl}. Keep the person's face, facial features, identity, "
                  "pose, hairstyle and clothing the same. Make it clearly an artwork, not a photograph. "
                  "Do not add any text, letters or watermarks.")


@mcp.tool()
async def portret(persoon: str, stijl: str = "", foto: str = "") -> dict:
    """Maakt een portret van een persoon uit de stamboom in een artistieke stijl, met een diffusiemodel.

    Gebruik dit als de gebruiker een portret, schilderij, tekening of afbeelding van een PERSOON
    vraagt (bv. "Maak een portret van Leopold I als strip", "Teken Boudewijn in aquarel").
    persoon: de naam zoals in de vraag (bv. "Boudewijn") of een ID.
    stijl: de stijl zoals in de vraag; leeg = olieverfschilderij. Mogelijk: olieverfschilderij, aquarel,
    potloodtekening, houtskooltekening, strip, pop-art, art nouveau, glas-in-lood, postzegel,
    Japanse houtsnede, mozaïek, kinderboek (zie ook de tool stijlen).
    foto: welke foto als vertrekpunt, als de gebruiker die gekozen heeft (bv. "2010", "de eerste",
    of een stuk van de naam van de foto). Laat leeg als de gebruiker nog niets koos.
    Het beeld vertrekt van het ECHTE portret uit Wikidata; enkel de stijl verandert.
    Staan er meerdere foto's in Wikidata en is er nog geen keuze, dan geeft de tool een
    "vraag_aan_gebruiker": stel die vraag letterlijk; de voorbeeldjes worden eronder getoond.
    Anders geeft de tool een "samenvatting": neem die over. Het beeld zelf wordt onder het
    antwoord getoond; beschrijf het niet zelf.
    """
    q, fout, opmerking = kies_persoon(G, persoon)
    if fout:
        return fout
    gekozen_stijl = kies_stijl(stijl)
    if gekozen_stijl is None:
        return stijl_fout(stijl)
    info = kort(G, q)
    try:
        fotos = await portret_bestanden(q)
    except ConnectionError:
        return {"fout": "Wikidata is niet bereikbaar, dus het echte portret kan niet opgehaald worden. "
                        "Zeg dat het nu niet lukt."}
    if not fotos:
        return {"fout": f"Er staat geen portret van {info['naam']} in Wikidata, dus RoyalBot kan geen "
                        "beeld maken (we verzinnen geen gezichten). Zeg dat."}
    if len(fotos) == 1:
        gekozen = fotos[0]
        naam = sleutel("portret", q, gekozen_stijl)          # zelfde sleutel als vroeger: cache blijft geldig
    else:
        gekozen = kies_foto(fotos, foto)
        if gekozen is None:                                   # nog niet gekozen, of past bij geen foto
            uit = fotokeuze(info, fotos, foto.strip())
            for f in uit["fotokeuze"]:
                f["voorbeeld"] = await asyncio.to_thread(download_voorbeeld, f["bestand"])
            return met_opmerking(uit, opmerking)
        naam = sleutel("portret", f"{q}|{gekozen['bestand']}", gekozen_stijl)
    bestand = gekozen["bestand"]
    uit = uit_cache(naam)
    if uit is None:
        if not ENDPOINT or not SLEUTEL:
            return beeldmodel_fout()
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
                            f"echte portret uit Wikidata"
                            + (f" (de foto uit {gekozen['label']})" if len(fotos) > 1 and gekozen["label"] == gekozen["jaar"]
                               else f" (de foto \"{gekozen['label']}\")" if len(fotos) > 1 else "") + ".",
        })
    return met_opmerking(uit, opmerking)


def met_opmerking(uit, opmerking):
    if opmerking:
        uit["opmerking"] = opmerking
    return uit


# ---------- groepsportret ----------
GROEP_PROMPT = ("One group portrait of the {n} people from the reference images, side by side, as {stijl}. "
                "Keep each person's face, facial features, identity, hairstyle and clothing as in their own "
                "reference image. Clearly an artwork, not a photograph. Do not add other people, text, "
                "letters or watermarks.")
COLLAGE_PROMPT = ("This image is a collage of {n} separate portraits. Turn it into one single group portrait "
                  "of these {n} people side by side, as {stijl}, with one shared background. Keep each "
                  "person's face, facial features, identity, hairstyle and clothing. Clearly an artwork, "
                  "not a photograph. Do not add other people, text, letters or watermarks.")


def opsomming(namen):
    return namen[0] if len(namen) == 1 else ", ".join(namen[:-1]) + f" en {namen[-1]}"


@mcp.tool()
async def groepsportret(personen: list[str], stijl: str = "", fotos: dict[str, str] | None = None) -> dict:
    """Maakt één portret van 2 tot 6 personen uit de stamboom SAMEN, in een artistieke stijl.

    Gebruik dit als de gebruiker meerdere personen samen op één beeld vraagt (bv. "Maak een
    portret van Filip en Mathilde samen", "Teken Albert II, Paola en hun kinderen als strip").
    Voor één persoon: gebruik portret.
    personen: de namen zoals in de vraag, elk apart (bv. ["Filip", "Mathilde"]).
    stijl: zoals bij portret; leeg = olieverfschilderij (zie de tool stijlen).
    fotos: per persoon de gekozen foto, als de gebruiker die koos (bv. {"Albert II": "2010"}).
    Elk gezicht komt van het ECHTE portret uit Wikidata. Heeft iemand meerdere foto's en is er
    nog geen keuze, dan geeft de tool een "vraag_aan_gebruiker": stel die letterlijk.
    Anders een "samenvatting": neem die over; het beeld wordt onder het antwoord getoond.
    """
    fotos = fotos or {}
    gevraagd = list(dict.fromkeys(p.strip() for p in personen if p and p.strip()))
    if len(gevraagd) > MAX_GROEP:
        return {"fout": f"Een groepsportret kan met hoogstens {MAX_GROEP} personen (anders worden de "
                        f"gezichten te klein). Zeg dat en vraag welke {MAX_GROEP} personen."}
    gekozen_stijl = kies_stijl(stijl)
    if gekozen_stijl is None:
        return stijl_fout(stijl)
    # naam -> Q-ID; een dubbelzinnige of onbekende naam: meteen de terugvraag of de fout
    ids, opmerkingen = [], []
    for naam in gevraagd:
        q, fout, opmerking = kies_persoon(G, naam)
        if fout:
            return fout
        if q not in ids:
            ids.append(q)
        if opmerking:
            opmerkingen.append(opmerking)
    if len(ids) < 2:
        return await portret(gevraagd[0] if gevraagd else "", stijl, next(iter(fotos.values()), ""))
    keuze = {}
    for naam, foto in fotos.items():                  # {"Albert II": "2010"} -> {"Q3911": "2010"}
        q, _, _ = kies_persoon(G, naam)
        if q:
            keuze[q] = foto
    # per persoon de foto: één foto, of de gekozen foto; anders eerst vragen welke
    gekozen = []
    for q in ids:
        info = kort(G, q)
        try:
            beschikbaar = await portret_bestanden(q)
        except ConnectionError:
            return {"fout": "Wikidata is niet bereikbaar, dus de echte portretten kunnen niet opgehaald "
                            "worden. Zeg dat het nu niet lukt."}
        if not beschikbaar:
            return {"fout": f"Er staat geen portret van {info['naam']} in Wikidata, dus RoyalBot kan geen "
                            "groepsportret met die persoon maken (we verzinnen geen gezichten). Zeg dat."}
        foto = beschikbaar[0] if len(beschikbaar) == 1 else kies_foto(beschikbaar, keuze.get(q, ""))
        if foto is None:
            uit = fotokeuze(info, beschikbaar, keuze.get(q, "").strip())
            uit["vraag_aan_gebruiker"] = "Voor het groepsportret: " + uit["vraag_aan_gebruiker"]
            for f in uit["fotokeuze"]:
                f["voorbeeld"] = await asyncio.to_thread(download_voorbeeld, f["bestand"])
            return uit
        gekozen.append((q, info, foto))
    namen = [info["naam"] for _, info, _ in gekozen]
    stijlbeschrijving = STIJLEN[gekozen_stijl][0]
    naam = sleutel("groep", "|".join(f"{q}:{f['bestand']}" for q, _, f in gekozen), gekozen_stijl)
    uit = uit_cache(naam)
    if uit is None:
        if not ENDPOINT or not SLEUTEL:
            return beeldmodel_fout()
        try:
            paden = [await asyncio.to_thread(download_portret, q, f["bestand"]) for q, _, f in gekozen]
            model = None
            if DEPLOYMENT2:
                try:
                    beeld = await asyncio.to_thread(
                        flux2, GROEP_PROMPT.format(n=len(paden), stijl=stijlbeschrijving), paden)
                    model = MODELNAAM2
                except RouteNietGevonden as e:   # FLUX.2 niet (meer) gedeployed: de collage-reserve
                    log.warning("%s; collage met %s", e, MODELNAAM)
            if model is None:
                beeld = await asyncio.to_thread(
                    flux, COLLAGE_PROMPT.format(n=len(paden), stijl=stijlbeschrijving),
                    await asyncio.to_thread(collage, paden))
                model = MODELNAAM
        except requests.Timeout as e:
            log.warning("Beeldmodel te traag: %s", e)
            return {"fout": f"Het beeldmodel deed er te lang over (meer dan {TIJDSLIMIET2} seconden). Zeg "
                            "dat het groepsportret nu niet lukte en dat het later opnieuw kan, eventueel "
                            "met minder personen."}
        except requests.RequestException as e:
            log.warning("Portret downloaden of beeld ophalen: %s", e)
            return {"fout": "De echte portretten of het nieuwe beeld konden niet gedownload worden. "
                            "Zeg dat het nu niet lukt."}
        except Exception as e:   # het beeldmodel: geen verbinding, weigering, verkeerde gegevens
            return beeldmodel_fout(e)
        uit = bewaar(naam, beeld, {
            "soort": "groepsportret", "personen": [info for _, info, _ in gekozen], "stijl": gekozen_stijl,
            "model": model,
            "label": f"AI-illustratie ({model}) in de stijl {gekozen_stijl}, samengesteld uit de echte "
                     "portretten uit Wikidata. Deze personen stonden nooit zo samen op een foto.",
            "bron": [commons_url(f["bestand"]) for _, _, f in gekozen]
                    + [f"https://www.wikidata.org/wiki/{q}#P18" for q, _, _ in gekozen],
            "samenvatting": f"Hier is een groepsportret van {opsomming(namen)} als {gekozen_stijl}. Het is een "
                            f"AI-illustratie, gemaakt met het diffusiemodel {model} uit hun echte portretten "
                            f"uit Wikidata; zo stonden ze nooit samen op een foto.",
        })
    if opmerkingen:
        uit["opmerking"] = " ".join(opmerkingen)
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
    gebeurtenis: de gebeurtenis zoals in de vraag. stijl: zoals in de vraag; leeg = olieverfschilderij
    (dezelfde stijlen als bij portret, zie de tool stijlen).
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
