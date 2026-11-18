"""Stap 9: de stamboom tekenen voor de Streamlit-app (met pyvis).

Los van Streamlit, zodat het zonder app te testen is (tests/test_app.py).

- generaties(): zet elke persoon op een rij (generatie), zodat ouders boven hun kinderen staan.
- uitsnede(): welke personen we tonen. De hele stamboom (313 personen) is onleesbaar; standaard
  tonen we de personen uit het laatste antwoord plus hun ouders, kinderen en partners.
- teken(): de HTML van de grafiek, met de personen uit het antwoord in het oranje.
"""
import re
from collections import deque
from urllib.parse import unquote

from pyvis.network import Network

OPLICHTEN = "#f5a623"    # personen uit het laatste antwoord
GEWOON = "#9db4c8"       # de rest
# Met meer personen in het antwoord (bv. "alle neven en nichten van X") tonen we enkel die
# personen: met hun ouders, kinderen en partners erbij wordt de uitsnede weer een kluwen.
MAX_MET_FAMILIE = 10


def ouders(G, q):
    return [o for o in G.predecessors(q) if G.edges[o, q]["type"] == "ouder"]


def kinderen(G, q):
    return [k for k in G.successors(q) if G.edges[q, k]["type"] == "ouder"]


def partners(G, q):
    return [p for p in G.successors(q) if G.edges[q, p]["type"] == "partner"]


def generaties(G):
    """{persoon: generatie}, met 0 voor de oudste generatie van elk deel van de stamboom.

    Breedte-eerst door de graaf: een kind staat één rij lager dan zijn ouder, een partner op
    dezelfde rij. Bij tegenstrijdigheden (bv. een huwelijk tussen oom en nicht, wat in
    koningshuizen voorkomt) wint de eerste rij die gevonden wordt: dat is enkel de tekening.
    """
    rij = {}
    for start in G.nodes:
        if start in rij:
            continue
        deel = {start: 0}
        wachtrij = deque([start])
        while wachtrij:
            q = wachtrij.popleft()
            buren = ([(o, -1) for o in ouders(G, q)] + [(k, 1) for k in kinderen(G, q)]
                     + [(p, 0) for p in partners(G, q)])
            for buur, stap in buren:
                if buur not in deel:
                    deel[buur] = deel[q] + stap
                    wachtrij.append(buur)
        laagste = min(deel.values())
        rij.update({q: r - laagste for q, r in deel.items()})
    return rij


def uitsnede(G, personen):
    """De personen om te tonen: die uit het antwoord, plus hun directe familie als dat er
    niet te veel zijn. Zonder personen: een lege verzameling."""
    kern = {q for q in personen if q in G}
    if len(kern) > MAX_MET_FAMILIE:
        return kern
    rond = set(kern)
    for q in kern:
        rond.update(ouders(G, q), kinderen(G, q), partners(G, q))
    return rond


def label(d):
    """Naam met jaartallen eronder, bv. "Boudewijn I van België\n1930 - 1993"."""
    geboren, overleden = d.get("geboren"), d.get("overleden")
    if geboren and overleden:
        jaren = f"{geboren} - {overleden}"
    elif geboren:
        jaren = f"{geboren}"
    elif overleden:
        jaren = f"? - {overleden}"
    else:
        return d["naam"]
    return f"{d['naam']}\n{jaren}"


def teken(G, tonen, oplichten=(), rijen=None, hoogte=600):
    """De HTML van de stamboom met de personen uit tonen.

    oplichten: de personen uit het laatste antwoord (oranje en groter).
    rijen: het resultaat van generaties(G); geef het mee om het niet telkens te herberekenen.
    """
    rijen = rijen if rijen is not None else generaties(G)
    oplichten = set(oplichten)
    # "in_line": de JavaScript van vis.js zit in de HTML zelf, zodat de demo ook zonder internet werkt
    net = Network(height=f"{hoogte}px", width="100%", directed=True, cdn_resources="in_line")
    for q in sorted(tonen, key=lambda q: (rijen.get(q, 0), G.nodes[q].get("geboren") or 9999)):
        d = G.nodes[q]
        licht = q in oplichten
        net.add_node(q, label=label(d), level=rijen.get(q, 0), shape="box",
                     title=f"{d['naam']} ({q})",
                     color={"background": OPLICHTEN if licht else GEWOON,
                            "border": "#b36b00" if licht else "#6b8399"},
                     font={"size": 18 if licht else 14}, borderWidth=3 if licht else 1)
    for a, b, d in G.subgraph(tonen).edges(data=True):
        if d["type"] == "ouder":
            net.add_edge(a, b, color="#8a8a8a", arrows="to")
        elif a < b:  # partnerboog bestaat in beide richtingen: maar één keer tekenen
            net.add_edge(a, b, color="#c0392b", dashes=True, arrows="", title="partner")
    net.set_options("""{
      "layout": {"hierarchical": {"enabled": true, "direction": "UD", "levelSeparation": 110,
                                  "nodeSpacing": 190, "sortMethod": "directed",
                                  "shakeTowards": "roots"}},
      "physics": {"enabled": false},
      "edges": {"smooth": {"type": "cubicBezier", "forceDirection": "vertical"}},
      "interaction": {"hover": true, "navigationButtons": true}
    }""")
    html = net.generate_html()
    # pyvis laadt ook Bootstrap van een CDN (enkel opmaak) en zet een lege <h1> bovenaan:
    # weg ermee, zodat de demo zonder internet werkt en de grafiek de hele ruimte krijgt
    html = re.sub(r'<(link|script)[^>]*cdn\.jsdelivr\.net/npm/bootstrap[^>]*>(\s*</script>)?', "", html)
    return re.sub(r"<center>\s*<h1>\s*</h1>\s*</center>", "", html)


def wiki_sleutel(url):
    """Vergelijkbare vorm van een Wikipedia-URL: "Belgi%C3%AB" en "België" worden hetzelfde."""
    return unquote(url).replace(" ", "_").rstrip("/").lower()


def personen_uit_bronnen(G, bronnen):
    """De personen wier Wikipedia-artikel bij de bronnen staat.

    De verhalenserver geeft enkel Wikipedia-URL's terug, geen Wikidata-ID's. Zo lichten bij
    een verhaalvraag toch de personen op over wie de gevonden artikels gaan.
    """
    per_url = {wiki_sleutel(d["wiki"]): q for q, d in G.nodes(data=True) if d.get("wiki")}
    uit = []
    for b in bronnen:
        q = per_url.get(wiki_sleutel(b))
        if q and q not in uit:
            uit.append(q)
    return uit


def paden(tools):
    """De paden uit vind_relatie-resultaten als tekst, bv. "Filip -> Albert II -> Boudewijn"."""
    uit = []
    for t in tools:
        if t["tool"] != "vind_relatie" or not isinstance(t.get("resultaat"), dict):
            continue
        pad = t["resultaat"].get("pad") or []
        namen = [p["naam"] for p in pad if isinstance(p, dict) and "naam" in p]
        if len(namen) > 1:
            uit.append(" → ".join(namen))
    return uit
