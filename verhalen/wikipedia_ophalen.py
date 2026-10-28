"""Stap 5b: de Wikipedia-artikels ophalen.

Haalt het Nederlandstalige artikel op voor elke persoon in data/stamboom.json met
een Wikipedia-link, plus de artikels in GEBEURTENISSEN. Elk artikel komt als
JSON-bestand in data/wiki/. Wat daar al staat, wordt niet opnieuw opgehaald:
verwijder een bestand (of de hele map) om het te verversen.

De tekst komt van de TextExtracts-API: gewone tekst zonder opmaak, met de koppen
nog als "== Sectie ==", zodat rag.py per sectie kan knippen.

Gebruik:
    docker compose run --rm stamboom python verhalen/wikipedia_ophalen.py
"""
import json
import re
import time
from pathlib import Path
from urllib.parse import unquote

import requests

# ---------- instellingen ----------
# Titels van Nederlandstalige Wikipedia-artikels over gebeurtenissen en achtergrond.
# Vul aan met wat jullie belangrijk vinden; een doorverwijzing (redirect) mag ook.
GEBEURTENISSEN = [
    "Koningskwestie",
    "Onafhankelijke Congostaat",
    "Belgisch-Congo",
    "Belgische monarchie",
    "Lijn van de Belgische troonopvolging",
    "Huis Saksen-Coburg en Gotha",
    "Achttiendaagse Veldtocht",
    "Eerste Wereldoorlog",
    "Koninklijke Schenking",
]

MAP = Path(__file__).resolve().parent.parent / "data" / "wiki"
STAMBOOM = Path(__file__).resolve().parent.parent / "data" / "stamboom.json"
# Wikimedia vraagt contactgegevens in de User-Agent; zonder die gelden strengere limieten.
HEADERS = {"User-Agent": "StamboomChatbot/0.1 (https://github.com/LammertynRomy/GenerativeAI_FamilyTree_Chatbot; studentenproject Howest)"}
WIKI_API = "https://nl.wikipedia.org/w/api.php"
WACHT = 1.0               # seconden tussen vragen
POGINGEN = 5              # bij "te veel vragen" (fout 429) zo vaak opnieuw proberen


def bestandsnaam(titel):
    """'Albert I van België' -> 'Albert_I_van_België.json' (veilig als bestandsnaam)."""
    return re.sub(r'[\\/:*?"<>|\s]+', "_", titel) + ".json"


def titel_uit_url(url):
    """'https://nl.wikipedia.org/wiki/Albert_I_van_Belgi%C3%AB' -> 'Albert I van België'"""
    return unquote(url.rsplit("/wiki/", 1)[1]).replace("_", " ")


def haal_artikel(titel):
    """Geeft (echte titel, tekst) terug, of None als het artikel niet bestaat."""
    for poging in range(1, POGINGEN + 1):
        time.sleep(WACHT)
        r = requests.get(WIKI_API, headers=HEADERS, params={
            "action": "query", "prop": "extracts", "explaintext": 1,
            "exsectionformat": "wiki", "titles": titel, "redirects": 1,
            "format": "json", "formatversion": 2})
        if r.status_code != 429 or poging == POGINGEN:
            break
        # Wikipedia vraagt om trager te gaan: wachten zolang gevraagd (of steeds langer)
        wacht = int(r.headers.get("Retry-After", 0)) or 10 * poging
        print(f"  (te veel vragen, {wacht} s wachten)")
        time.sleep(wacht)
    r.raise_for_status()
    pagina = r.json()["query"]["pages"][0]
    if pagina.get("missing") or not pagina.get("extract"):
        return None
    return pagina["title"], pagina["extract"]


def main():
    G = json.loads(STAMBOOM.read_text(encoding="utf-8"))
    # (titel, persoon_id): personen met een Wikipedia-link, daarna de gebeurtenissen
    te_doen = [(titel_uit_url(p["wiki"]), p["id"]) for p in G["nodes"] if p.get("wiki")]
    te_doen += [(titel, None) for titel in GEBEURTENISSEN]

    MAP.mkdir(parents=True, exist_ok=True)
    nieuw = bestaand = 0
    niet_gevonden = []
    for titel, persoon_id in te_doen:
        if (MAP / bestandsnaam(titel)).exists():
            bestaand += 1
            continue
        artikel = haal_artikel(titel)
        if artikel is None:
            niet_gevonden.append(titel)
            continue
        echte_titel, tekst = artikel
        # bewaren onder de gevraagde titel, zodat een volgende keer "bestaat al" werkt
        (MAP / bestandsnaam(titel)).write_text(json.dumps({
            "titel": echte_titel,
            "url": "https://nl.wikipedia.org/wiki/" + echte_titel.replace(" ", "_"),
            "persoon_id": persoon_id,
            "tekst": tekst,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        nieuw += 1
        print(f"  {echte_titel} ({len(tekst)} tekens)")

    print(f"\n{nieuw} artikels opgehaald, {bestaand} stonden er al, in {MAP}")
    if niet_gevonden:
        print(f"[!] Niet gevonden ({len(niet_gevonden)}):", ", ".join(niet_gevonden))


if __name__ == "__main__":
    main()
