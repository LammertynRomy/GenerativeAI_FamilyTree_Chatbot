"""Stap 9: de stamboom tekenen voor de Streamlit-app.

Los van Streamlit, zodat het zonder app te testen is (tests/test_app.py).

Een klassieke stamboom: partners naast elkaar met een stippellijn, hun kinderen eronder aan
een horizontale balk, elke generatie op één rij. Twee stappen:
1. indeling(): Graphviz ("dot") kiest de generaties en de volgorde binnen elke rij, zodat zo
   weinig mogelijk lijnen kruisen. Partners (en wie met hen getrouwd is) vormen voor Graphviz
   één blok met vaste vakjes, zodat ze altijd naast elkaar staan.
2. teken(): wij tekenen zelf de vakjes en de lijnen als SVG, met rechte hoeken.
De tekening staat vast (niets verslepen); in- en uitzoomen en verschuiven kan wel.

Verder:
- uitsnede(): welke personen we tonen. De hele stamboom (312 personen) is te groot; standaard
  tonen we de personen uit het laatste antwoord plus hun ouders, kinderen en partners.
"""
import html
import json
import re
import subprocess
from urllib.parse import unquote

# ---------- maten en kleuren ----------
BREEDTE, HOOGTE = 172, 62         # een vakje, in pixels
TUSSEN_NAAST, TUSSEN_RIJ = 26, 70  # ruimte tussen vakjes naast elkaar en tussen de rijen
PUNTEN = 72                        # Graphviz rekent in inch: 72 punten per inch, wij tekenen 1 punt = 1 px

KLEUREN = {  # (vulling, rand)
    "mannelijk": ("#dfe7f0", "#8ea3ba"),
    "vrouwelijk": ("#e3ece1", "#93ab8e"),
    None: ("#ececec", "#a0a0a0"),
}
OPLICHTEN = ("#f4ff6b", "#a9a800")  # personen uit het laatste antwoord
LIJN = "#6f6f6f"
# Met meer personen in het antwoord (bv. "alle neven en nichten van X") tonen we enkel die
# personen: met hun ouders, kinderen en partners erbij wordt de uitsnede te groot.
MAX_MET_FAMILIE = 10


# ---------- familie opvragen in de graaf ----------
def ouders(G, q):
    return [o for o in G.predecessors(q) if G.edges[o, q]["type"] == "ouder"]


def kinderen(G, q):
    return [k for k in G.successors(q) if G.edges[q, k]["type"] == "ouder"]


def partners(G, q):
    return [p for p in G.successors(q) if G.edges[q, p]["type"] == "partner"]


def geboren(G, q):
    return G.nodes[q].get("geboren") or 9999


def uitsnede(G, personen):
    """De personen om te tonen: die uit het antwoord, plus hun directe familie als dat er
    niet te veel zijn. Zonder (gekende) personen: een lege verzameling."""
    kern = {q for q in personen if q in G}
    if len(kern) > MAX_MET_FAMILIE:
        return kern
    rond = set(kern)
    for q in kern:
        rond.update(ouders(G, q), kinderen(G, q), partners(G, q))
    return rond


# ---------- stap 1: Graphviz kiest de plaatsen ----------
def blokken(G, tonen):
    """Deelt de personen op in blokken: wie (via een huwelijk) samen op een rij hoort.

    Een blok is een rij personen links naar rechts, bv. [Charlotte, Leopold I, Louise Marie]:
    partners staan zo altijd naast elkaar. Twee ouders van hetzelfde kind tellen ook als koppel.
    Geeft (blokken, koppels) terug; koppels is een verzameling frozensets van twee personen.
    """
    koppels = set()
    for q in tonen:
        koppels.update(frozenset((q, p)) for p in partners(G, q) if p in tonen)
        ouders_q = [o for o in ouders(G, q) if o in tonen]
        if len(ouders_q) == 2:
            koppels.add(frozenset(ouders_q))
    buren = {q: [] for q in tonen}
    for a, b in (tuple(k) for k in koppels):
        buren[a].append(b)
        buren[b].append(a)
    for q in buren:
        buren[q].sort(key=lambda p: geboren(G, p))

    uit, gezien = [], set()
    # starten bij iemand met één partner (het uiteinde van de rij), de oudste eerst
    for start in sorted(tonen, key=lambda q: (len(buren[q]) != 1, geboren(G, q), q)):
        if start in gezien:
            continue
        rij, stapel = [], [start]
        while stapel:  # diepte-eerst: elke partner zo dicht mogelijk naast de vorige
            q = stapel.pop()
            if q in gezien:
                continue
            gezien.add(q)
            rij.append(q)
            stapel += [p for p in reversed(buren[q]) if p not in gezien]
        # een gewoon koppel: de man links (zoals op de meeste stambomen)
        if len(rij) == 2 and G.nodes[rij[0]].get("geslacht") == "vrouwelijk" \
                and G.nodes[rij[1]].get("geslacht") != "vrouwelijk":
            rij.reverse()
        uit.append(rij)
    return uit, koppels


def tussen(a, b):
    """Naam van de ruimte tussen twee buren in een blok (daar hangen hun kinderen aan)."""
    return f"T_{a}_{b}"


def gezinnen(G, tonen):
    """{ouders (tuple van 1 of 2 personen): [kinderen, oudste eerst]} voor de getoonde personen."""
    uit = {}
    for k in sorted(tonen, key=lambda q: geboren(G, q)):
        ouders_k = tuple(sorted(o for o in ouders(G, k) if o in tonen)[:2])
        if ouders_k:
            uit.setdefault(ouders_k, []).append(k)
    return uit


def dot_tekst(G, tonen):
    """De invoer voor Graphviz: elk blok is één knoop (een tabel met vaste vakjes, met tussen
    twee buren een smalle cel), elke ouder-kindrelatie een pijl tussen de juiste cellen."""
    rijen, koppels = blokken(G, tonen)
    blok_van = {q: f"B{i}" for i, rij in enumerate(rijen) for q in rij}
    regels = ["digraph stamboom {",
              # mclimit en remincross: langer zoeken naar minder kruisende lijnen (gemeten op de
              # hele stamboom: 53 in plaats van 71 ouder-kindlijnen langer dan 1000 px)
              f"  graph [nodesep={TUSSEN_NAAST / PUNTEN:.3f}, ranksep={TUSSEN_RIJ / PUNTEN:.3f}, "
              "mclimit=4, remincross=true];",
              "  node [shape=plaintext];"]
    for i, rij in enumerate(rijen):
        cellen = []
        for j, q in enumerate(rij):
            if j:
                cellen.append(f'<TD PORT="{tussen(rij[j - 1], q)}" WIDTH="{TUSSEN_NAAST}" '
                              f'HEIGHT="{HOOGTE}" FIXEDSIZE="TRUE"></TD>')
            cellen.append(f'<TD PORT="{q}" WIDTH="{BREEDTE}" HEIGHT="{HOOGTE}" FIXEDSIZE="TRUE"></TD>')
        regels.append(f'  B{i} [label=<<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" '
                      f'CELLPADDING="0"><TR>{"".join(cellen)}</TR></TABLE>>];')
    for ouders_, ks in gezinnen(G, tonen).items():
        if len(ouders_) == 2 and blok_van[ouders_[0]] == blok_van[ouders_[1]]:
            rij = rijen[int(blok_van[ouders_[0]][1:])]
            a, b = sorted(ouders_, key=rij.index)
            # naast elkaar: vanuit de ruimte ertussen; anders vanuit de eerste ouder
            poort = tussen(a, b) if rij.index(b) - rij.index(a) == 1 else a
        else:
            poort = ouders_[0]
        for k in ks:
            if blok_van[k] != blok_van[ouders_[0]]:
                regels.append(f'  {blok_van[ouders_[0]]}:"{poort}":s -> {blok_van[k]}:"{k}":n;')
    regels.append("}")
    return "\n".join(regels), rijen, koppels


_CACHE = {}


def indeling(G, tonen):
    """{persoon: (x, y)} met het midden van elk vakje in pixels, plus de koppels.
    Per verzameling personen maar één keer berekend (bv. de hele stamboom)."""
    sleutel = (id(G), frozenset(tonen))
    if sleutel not in _CACHE:
        tekst, rijen, koppels = dot_tekst(G, tonen)
        uit = subprocess.run(["dot", "-Tplain"], input=tekst, capture_output=True, text=True,
                             check=True).stdout
        plaats, hoogte = {}, 0
        for regel in uit.splitlines():
            delen = regel.split()
            if delen[0] == "graph":
                hoogte = float(delen[3])
            elif delen[0] == "node":
                rij = rijen[int(delen[1].strip('"')[1:])]
                midden_x, y = float(delen[2]) * PUNTEN, (hoogte - float(delen[3])) * PUNTEN
                x = midden_x - (len(rij) * BREEDTE + (len(rij) - 1) * TUSSEN_NAAST) / 2 + BREEDTE / 2
                for q in rij:
                    plaats[q] = (x, y)
                    x += BREEDTE + TUSSEN_NAAST
        _CACHE[sleutel] = (plaats, koppels)
    return _CACHE[sleutel]


# ---------- stap 2: zelf tekenen ----------
def regels_naam(naam, max_tekens=22):
    """Knipt een naam in hoogstens twee regels, op spaties."""
    regels, huidig = [], ""
    for woord in naam.split():
        if huidig and len(huidig) + 1 + len(woord) > max_tekens:
            regels.append(huidig)
            huidig = woord
        else:
            huidig = f"{huidig} {woord}".strip()
    regels.append(huidig)
    if len(regels) > 2:
        regels = [regels[0], " ".join(regels[1:])]
    if len(regels[1:]) and len(regels[1]) > max_tekens:
        regels[1] = regels[1][:max_tekens - 1] + "…"
    return regels


def jaren(d):
    g, o = d.get("geboren"), d.get("overleden")
    if g and o:
        return f"{g} – {o}"
    if g:
        return f"° {g}"
    return f"† {o}" if o else ""


def label(d):
    """Naam met jaartallen eronder, bv. "Boudewijn I van België\n1930 – 1993"."""
    return f"{d['naam']}\n{jaren(d)}" if jaren(d) else d["naam"]


def vakje(G, q, x, y, licht):
    d = G.nodes[q]
    vul, rand = OPLICHTEN if licht else KLEUREN.get(d.get("geslacht"), KLEUREN[None])
    links, boven = x - BREEDTE / 2, y - HOOGTE / 2
    naam = regels_naam(d["naam"])
    jr = jaren(d)
    n = len(naam) + (1 if jr else 0)
    start = y - (n - 1) * 8 + 4
    tekst = [f'<text x="{x:.1f}" y="{start + i * 16:.1f}" class="naam{" vet" if licht else ""}">'
             f"{html.escape(r)}</text>" for i, r in enumerate(naam)]
    if jr:
        tekst.append(f'<text x="{x:.1f}" y="{start + len(naam) * 16:.1f}" class="jaar">{jr}</text>')
    return (f'<g class="persoon{" licht" if licht else ""}" data-id="{q}">'
            f"<title>{html.escape(label(d))}</title>"
            f'<rect x="{links:.1f}" y="{boven:.1f}" width="{BREEDTE}" height="{HOOGTE}" rx="7" '
            f'fill="{vul}" stroke="{rand}" stroke-width="{3 if licht else 1.4}"/>'
            + "".join(tekst) + "</g>")


def lijnen(plaats, koppels, gez):
    """De stippellijnen tussen partners en de lijnen van ouders naar kinderen."""
    uit = []
    for paar in koppels:
        a, b = sorted(paar, key=lambda q: plaats[q][0])
        (xa, ya), (xb, yb) = plaats[a], plaats[b]
        if abs(ya - yb) < 1 and xb - xa < BREEDTE + TUSSEN_NAAST + 1:   # naast elkaar
            uit.append(f'<line x1="{xa + BREEDTE / 2:.1f}" y1="{ya:.1f}" '
                       f'x2="{xb - BREEDTE / 2:.1f}" y2="{yb:.1f}" class="partner"/>')
        else:  # verder uit elkaar (zeldzaam): een boog boven de vakjes
            top = min(ya, yb) - HOOGTE / 2
            uit.append(f'<path d="M{xa:.1f},{ya - HOOGTE / 2:.1f} C{xa:.1f},{top - 30:.1f} '
                       f'{xb:.1f},{top - 30:.1f} {xb:.1f},{yb - HOOGTE / 2:.1f}" class="partner boog"/>')

    # Per gezin: van tussen de ouders (of onder de enige ouder) naar beneden, een horizontale
    # balk, en van daar naar elk kind. Overlappen twee balken op dezelfde hoogte, dan zakt de
    # tweede een beetje, zodat je ziet welke kinderen bij welke ouders horen.
    bezet = {}
    for ouders_, ks in sorted(gez.items(), key=lambda g: min(plaats[k][0] for k in g[1])):
        (xa, ya), (xb, yb) = plaats[ouders_[0]], plaats[ouders_[-1]]
        naast = len(ouders_) == 2 and abs(ya - yb) < 1 and abs(xa - xb) < BREEDTE + TUSSEN_NAAST + 1
        if naast:  # vanaf de stippellijn tussen de partners
            x0, y0 = (xa + xb) / 2, ya
        else:
            x0, y0 = xa, ya + HOOGTE / 2
        basis = max(plaats[o][1] for o in ouders_) + HOOGTE / 2
        kind_boven = min(plaats[k][1] for k in ks) - HOOGTE / 2
        xs = [plaats[k][0] for k in ks]
        van, tot = min(xs + [x0]), max(xs + [x0])
        niveau = 0
        while any(not (tot < v - 6 or van > t + 6) for v, t in bezet.get((round(basis), niveau), [])):
            niveau += 1
        bezet.setdefault((round(basis), niveau), []).append((van, tot))
        balk = min(basis + (kind_boven - basis) / 2 + niveau * 7, kind_boven - 6)
        punten = [f"M{x0:.1f},{y0:.1f} V{balk:.1f}"]
        if tot - van > 0.5:
            punten.append(f"M{van:.1f},{balk:.1f} H{tot:.1f}")
        punten += [f"M{x:.1f},{balk:.1f} V{plaats[k][1] - HOOGTE / 2:.1f}" for x, k in zip(xs, ks)]
        uit.append(f'<path d="{" ".join(punten)}" class="kind"/>')
    return uit


PAGINA = """<!doctype html><html><head><meta charset="utf-8"><style>
html, body { margin: 0; height: 100%; overflow: hidden; background: #ffffff;
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
svg { width: 100%; height: 100%; display: block; cursor: grab; user-select: none; touch-action: none; }
svg.sleep { cursor: grabbing; }
.naam { font-size: 12.5px; fill: #1f2a37; text-anchor: middle; }
.vet { font-weight: 700; fill: #2f3000; }
.jaar { font-size: 11px; fill: #5b6675; text-anchor: middle; }
.licht .jaar { fill: #4a4b10; }
.partner { stroke: __LIJN__; stroke-width: 1.4; stroke-dasharray: 4 3; fill: none; }
.kind { stroke: __LIJN__; stroke-width: 1.4; fill: none; }
.knoppen { position: absolute; right: 10px; top: 10px; display: flex; gap: 4px; }
.knoppen button { font: 600 14px system-ui, sans-serif; min-width: 30px; height: 28px; border: 1px solid #c9ced6;
  background: #fff; border-radius: 6px; cursor: pointer; color: #333; }
.knoppen button:hover { background: #f1f3f6; }
</style></head><body>
<div class="knoppen"><button id="in" title="Inzoomen">+</button><button id="uit" title="Uitzoomen">−</button>
<button id="pas" title="Passend maken">Passend</button></div>
<svg id="boom" xmlns="http://www.w3.org/2000/svg">__INHOUD__</svg>
<script>
(function () {
  var svg = document.getElementById("boom");
  var GROOT = __GROOT__, FOCUS = __FOCUS__;
  var vb = {x: 0, y: 0, w: GROOT[0], h: GROOT[1]};
  function zet() { svg.setAttribute("viewBox", vb.x + " " + vb.y + " " + vb.w + " " + vb.h); }
  function schaal() { return Math.min(svg.clientWidth / vb.w, svg.clientHeight / vb.h); }
  function toon(x, y, w, h, s) {
    // toon het kader (x, y, w, h); s = schaal (scherm-px per tekening-px)
    var W = svg.clientWidth || 600, H = svg.clientHeight || 600;
    vb.w = W / s; vb.h = H / s;
    vb.x = x + w / 2 - vb.w / 2; vb.y = y + h / 2 - vb.h / 2; zet();
  }
  var LEESBAAR = 0.6, KLEINST = 0.45;  // schaal waarbij de namen nog (net) leesbaar zijn
  function passend() {
    var W = svg.clientWidth || 600, H = svg.clientHeight || 600, rand = 20;
    var alles = Math.min(W / (GROOT[0] + rand), H / (GROOT[1] + rand));
    var heel = function () { toon(-rand / 2, -rand / 2, GROOT[0] + rand, GROOT[1] + rand, Math.min(alles, 1.1)); };
    if (alles >= LEESBAAR || !FOCUS) { heel(); return; }
    // te groot om leesbaar te passen: de personen uit het antwoord allemaal in beeld,
    // maar niet kleiner dan KLEINST; past alles dan bijna, toon dan toch alles
    var s = Math.min(W / (FOCUS[2] + 60), H / (FOCUS[3] + 60), 1.1);
    s = Math.max(s, KLEINST);
    if (alles >= Math.min(s, KLEINST) * 0.85) { heel(); return; }
    toon(FOCUS[0], FOCUS[1], FOCUS[2], FOCUS[3], s);
  }
  function zoom(f, cx, cy) {
    var s = schaal() * f;
    if (s < 0.05 || s > 3) return;
    var r = svg.getBoundingClientRect();
    var px = vb.x + (cx - r.left) / r.width * vb.w, py = vb.y + (cy - r.top) / r.height * vb.h;
    vb.w /= f; vb.h /= f;
    vb.x = px - (cx - r.left) / r.width * vb.w; vb.y = py - (cy - r.top) / r.height * vb.h; zet();
  }
  svg.addEventListener("wheel", function (e) {
    e.preventDefault(); zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15, e.clientX, e.clientY);
  }, {passive: false});
  var sleep = null;
  svg.addEventListener("pointerdown", function (e) {
    sleep = {x: e.clientX, y: e.clientY, vx: vb.x, vy: vb.y}; svg.classList.add("sleep");
    svg.setPointerCapture(e.pointerId);
  });
  svg.addEventListener("pointermove", function (e) {
    if (!sleep) return;
    var r = svg.getBoundingClientRect();
    vb.x = sleep.vx - (e.clientX - sleep.x) / r.width * vb.w;
    vb.y = sleep.vy - (e.clientY - sleep.y) / r.height * vb.h; zet();
  });
  function los() { sleep = null; svg.classList.remove("sleep"); }
  svg.addEventListener("pointerup", los); svg.addEventListener("pointercancel", los);
  function midden() { var r = svg.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }
  document.getElementById("in").onclick = function () { var m = midden(); zoom(1.3, m[0], m[1]); };
  document.getElementById("uit").onclick = function () { var m = midden(); zoom(1 / 1.3, m[0], m[1]); };
  document.getElementById("pas").onclick = passend;
  passend(); window.addEventListener("resize", passend);
})();
</script></body></html>"""


def teken(G, tonen, oplichten=()):
    """Een volledige HTML-pagina met de stamboom van de personen in tonen.

    oplichten: de personen uit het laatste antwoord (fluogeel, vet). Is de stamboom te groot om
    leesbaar in het kader te passen, dan zoomt de tekening in op die personen.
    """
    oplichten = {q for q in oplichten if q in tonen}
    if not tonen:
        return PAGINA.replace("__INHOUD__", "").replace("__GROOT__", "[1, 1]") \
            .replace("__FOCUS__", "null").replace("__LIJN__", LIJN)
    plaats, koppels = indeling(G, tonen)
    gez = gezinnen(G, tonen)
    # alles een beetje opschuiven, zodat niets tegen de rand plakt
    xs = [plaats[q][0] for q in tonen]
    ys = [plaats[q][1] for q in tonen]
    dx, dy = BREEDTE / 2 + 10 - min(xs), HOOGTE / 2 + 10 - min(ys)
    plaats = {q: (x + dx, y + dy) for q, (x, y) in plaats.items()}
    groot = [max(xs) + dx + BREEDTE / 2 + 10, max(ys) + dy + HOOGTE / 2 + 10]

    delen = lijnen(plaats, koppels, gez)
    # de oplichtende personen als laatste, zodat hun dikke rand bovenaan ligt
    for q in sorted(tonen, key=lambda q: q in oplichten):
        delen.append(vakje(G, q, *plaats[q], q in oplichten))
    focus = None
    if oplichten:
        fx = [plaats[q][0] for q in oplichten]
        fy = [plaats[q][1] for q in oplichten]
        focus = [min(fx) - BREEDTE / 2, min(fy) - HOOGTE / 2,
                 max(fx) - min(fx) + BREEDTE, max(fy) - min(fy) + HOOGTE]
    return (PAGINA.replace("__INHOUD__", "\n".join(delen))
            .replace("__GROOT__", json.dumps([round(g, 1) for g in groot]))
            .replace("__FOCUS__", json.dumps([round(f, 1) for f in focus]) if focus else "null")
            .replace("__LIJN__", LIJN))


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
