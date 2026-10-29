"""Stap 4: hoe zijn twee personen familie? Volledig in code, zonder taalmodel.

Werkwijze:
1. Het kortste pad zoeken tussen X en Y in de graaf zonder richting
   (breedte-eerst zoeken via nx.all_shortest_paths).
2. Elke sprong vertalen naar "o" (op: naar een ouder), "n" (neer: naar een kind)
   of "p" (partner). Filip -> Albert II -> Leopold III -> Boudewijn wordt "oon".
3. Van die reeks een familieterm maken. Het geslacht van Y kiest het woord:
   "oon" = oom of tante. Lukt dat niet, dan blijft er altijd een omschrijving
   over ("de broer van de vader van Filip").

Bloedverwanten hebben een pad van de vorm o...on...n: a keer op naar een gemeenschappelijke
voorouder, dan b keer neer. Met a en b alleen kun je elke bloedverwantschap benoemen:
    a=1, b=0 vader     a=0, b=1 zoon      a=1, b=1 broer
    a=2, b=1 oom       a=1, b=2 neef      a=2, b=2 neef (kind van oom/tante)
Aangetrouwde familie is een bloedverwantschap met een partnerstap ervoor of erna.
"""
import re
from itertools import islice

import networkx as nx

# ---------- woorden ----------
OUDER = {1: "ouder", 2: "grootouder", 3: "overgrootouder", 4: "betovergrootouder"}
KIND = {1: "kind", 2: "kleinkind", 3: "achterkleinkind", 4: "achterachterkleinkind"}
VOOROUDER = {1: ("vader", "moeder"), 2: ("grootvader", "grootmoeder"),
             3: ("overgrootvader", "overgrootmoeder"), 4: ("betovergrootvader", "betovergrootmoeder")}
NAZAAT = {1: ("zoon", "dochter"), 2: ("kleinzoon", "kleindochter"),
          3: ("achterkleinzoon", "achterkleindochter"),
          4: ("achterachterkleinzoon", "achterachterkleindochter")}
OOM = {2: ("oom", "tante"), 3: ("oudoom", "oudtante"), 4: ("overoudoom", "overoudtante")}
RANGTELWOORD = {1: "eerste", 2: "tweede", 3: "derde", 4: "vierde", 5: "vijfde"}

NEEF_TOELICHTING = ("In het Nederlands betekent 'neef' of 'nicht' zowel het kind van een broer of zus "
                    "(nephew/niece) als het kind van een oom of tante (cousin). De uitleg en de "
                    "omschrijving zeggen welke van de twee het hier is.")


def _naam(G, q):
    return G.nodes[q]["naam"]


def _kies(G, q, man, vrouw):
    """Kiest het woord volgens het geslacht van q; bij onbekend geslacht allebei ("neef/nicht")."""
    geslacht = G.nodes[q].get("geslacht")
    if geslacht == "mannelijk":
        return man
    if geslacht == "vrouwelijk":
        return vrouw
    return man if man == vrouw else f"{man}/{vrouw}"


def _ouders(G, q):
    return {o for o in G.predecessors(q) if G.edges[o, q]["type"] == "ouder"}


def _half(G, a, b):
    """Zijn a en b halfbroers of halfzussen? Ja als ze precies één ouder delen
    en allebei twee gekende ouders hebben (anders weten we het niet)."""
    oa, ob = _ouders(G, a), _ouders(G, b)
    return len(oa & ob) == 1 and len(oa) >= 2 and len(ob) >= 2


# ---------- stap 2: pad -> reeks ----------
def stappen(G, pad):
    """Vertaalt een pad naar een reeks: "o" = op naar een ouder, "n" = neer naar een kind, "p" = partner."""
    uit = ""
    for a, b in zip(pad, pad[1:]):
        if G.has_edge(b, a) and G.edges[b, a]["type"] == "ouder":
            uit += "o"
        elif G.has_edge(a, b) and G.edges[a, b]["type"] == "ouder":
            uit += "n"
        else:
            uit += "p"
    return uit


# ---------- stap 3: reeks -> term ----------
def bloedterm(a, b):
    """Familieterm voor a stappen op en daarna b stappen neer.

    Geeft (mannelijk woord, vrouwelijk woord, uitleg) terug, of None als er geen
    gangbaar Nederlands woord voor bestaat.
    """
    if b == 0:  # rechtstreekse voorouder
        if a in VOOROUDER:
            return (*VOOROUDER[a], "")
        return "voorvader", "voormoeder", f"{a} generaties terug"
    if a == 0:  # rechtstreekse afstammeling
        if b in NAZAAT:
            return (*NAZAAT[b], "")
        return "afstammeling", "afstammeling", f"{b} generaties later"
    if a == 1:  # broer/zus en hun afstammelingen
        if b == 1:
            return "broer", "zus", ""
        if b - 1 in KIND:
            achter = "achter" * (b - 2)
            return f"{achter}neef", f"{achter}nicht", f"{KIND[b - 1]} van een broer of zus"
        return None
    if b == 1:  # broer/zus van een voorouder
        if a in OOM:
            return (*OOM[a], f"broer of zus van een {OUDER[a - 1]}")
        return None
    # a >= 2 en b >= 2: neven en nichten in de k-de graad, eventueel r generaties verschil
    k, r = min(a, b) - 1, abs(a - b)
    graad = RANGTELWOORD.get(k, f"{k}de")
    if r == 0:
        achter = "achter" * (k - 1)
        uitleg = ("kind van een oom of tante" if k == 1 else
                  f"neef of nicht in de {graad} graad: jullie delen "
                  f"{OUDER.get(a, 'voorouder')}s")
        return f"{achter}neef", f"{achter}nicht", uitleg
    verschil = f"{r} generatie{'s' if r > 1 else ''} {'jonger' if b > a else 'ouder'}"
    uitleg = f"neef of nicht in de {graad} graad, {verschil}"
    if r >= 2:  # daar heeft het Nederlands geen gangbaar woord voor
        return "verre verwant", "verre verwant", uitleg
    if b > a:
        return "achterneef", "achternicht", uitleg
    return "achteroom", "achtertante", uitleg


def _term(G, pad, reeks):
    """Bepaalt (term, uitleg, soort, graad) voor wat de laatste persoon op het pad is voor de eerste."""
    y = pad[-1]
    a, b = reeks.count("o"), reeks.count("n")

    if re.fullmatch(r"o*n*", reeks):  # bloedverwant
        t = bloedterm(a, b)
        if not t:
            return None, "", "bloedverwant", a + b
        man, vrouw, uitleg = t
        if a >= 1 and b >= 1 and _half(G, pad[a - 1], pad[a + 1]):
            man, vrouw = "half" + man, "half" + vrouw
            uitleg = (uitleg + ", " if uitleg else "") + "via maar één gemeenschappelijke ouder"
        return _kies(G, y, man, vrouw), uitleg, "bloedverwant", a + b

    if reeks == "p":
        return _kies(G, y, "echtgenoot", "echtgenote"), "", "partner", None

    if re.fullmatch(r"o*n*p", reeks):  # partner van een bloedverwant
        speciaal = {(1, 0): ("stiefvader", "stiefmoeder", "partner van een ouder, niet zelf een ouder"),
                    (0, 1): ("schoonzoon", "schoondochter", "partner van een kind"),
                    (1, 1): ("schoonbroer", "schoonzus", "partner van een broer of zus")}
        t = speciaal.get((a, b))
        if not t:
            bloed = bloedterm(a, b)
            if not bloed:
                return None, "", "aanverwant", a + b
            wie = bloed[0] if bloed[0] == bloed[1] else f"{bloed[0]} of {bloed[1]}"
            t = ("aangetrouwde " + bloed[0], "aangetrouwde " + bloed[1], f"partner van een {wie}")
        return _kies(G, y, t[0], t[1]), t[2], "aanverwant", a + b

    if re.fullmatch(r"po*n*", reeks):  # bloedverwant van de partner
        speciaal = {(1, 0): ("schoonvader", "schoonmoeder", "ouder van de partner"),
                    (1, 1): ("schoonbroer", "schoonzus", "broer of zus van de partner")}
        t = speciaal.get((a, b))
        if not t and a == 0 and b in NAZAAT:
            man, vrouw = NAZAAT[b]
            t = ("stief" + man, "stief" + vrouw, f"{KIND[b]} van de partner")
        if t:
            return _kies(G, y, t[0], t[1]), t[2], "aanverwant", a + b
        return None, "", "aanverwant", a + b

    return None, "", "aanverwant" if "p" in reeks else "bloedverwant", None


def omschrijving(G, pad, reeks):
    """Beschrijft het pad in woorden: "de zoon van de broer van de vader van Filip".

    Op + neer na elkaar wordt "broer" of "zus", zodat de zin kort blijft.
    """
    woorden, i = [], 0
    while i < len(reeks):
        if reeks[i:i + 2] == "on":
            q = pad[i + 2]
            half = "half" if _half(G, pad[i], q) else ""
            woorden.append(half + _kies(G, q, "broer", "zus"))
            i += 2
            continue
        q = pad[i + 1]
        woorden.append({"o": _kies(G, q, "vader", "moeder"),
                        "n": _kies(G, q, "zoon", "dochter"),
                        "p": _kies(G, q, "echtgenoot", "echtgenote")}[reeks[i]])
        i += 1
    return " van ".join(f"de {w}" for w in reversed(woorden)) + f" van {_naam(G, pad[0])}"


def relatie(G, pad):
    """Wat is de laatste persoon op het pad voor de eerste? Geeft term, uitleg en een zin."""
    reeks = stappen(G, pad)
    term, uitleg, soort, graad = _term(G, pad, reeks)
    besch = omschrijving(G, pad, reeks)
    x, y = _naam(G, pad[0]), _naam(G, pad[-1])
    if term:
        zin = f"{y} is de {term} van {x}" + (f" ({uitleg})" if uitleg else "") + "."
    else:
        zin = f"{y} is {besch}."
    return {"term": term, "uitleg": uitleg, "soort": soort, "graad": graad,
            "omschrijving": besch, "zin": zin, "stappen": reeks}


def boog_bron(G, a, b):
    """De relatie tussen twee buren op het pad, als bronregel."""
    if G.has_edge(a, b) and G.edges[a, b]["type"] == "ouder":
        return f"{_naam(G, a)} is ouder van {_naam(G, b)}"
    if G.has_edge(b, a) and G.edges[b, a]["type"] == "ouder":
        return f"{_naam(G, b)} is ouder van {_naam(G, a)}"
    return f"{_naam(G, a)} en {_naam(G, b)} zijn partners"


# ---------- alles samen ----------
def bepaal_relatie(G, x, y, max_paden=200):
    """Hoe zijn x en y familie? Kijkt naar alle kortste paden en kiest de beste.

    Voorkeur: een pad met een echte familieterm, dan het minst aantal partnerstappen
    (bloedverwantschap gaat voor). Andere kortste paden met een andere term komen
    in "andere_relaties": in koningshuizen zijn mensen vaak op meer manieren familie.
    """
    if x == y:
        return {"melding": "Dit is twee keer dezelfde persoon."}
    U = G.to_undirected(as_view=True)
    try:
        paden = list(islice(nx.all_shortest_paths(U, x, y), max_paden))
    except nx.NetworkXNoPath:
        return {"melding": "Er is geen familieband tussen deze twee personen in de stamboom."}

    kandidaten = [(pad, relatie(G, pad)) for pad in paden]
    kandidaten.sort(key=lambda k: (k[1]["term"] is None, k[1]["stappen"].count("p")))
    hoofdpad, hoofd = kandidaten[0]

    # Gemeenschappelijke voorouders: de top van elk pad met dezelfde bloedverwantschap
    if hoofd["soort"] == "bloedverwant" and "o" in hoofd["stappen"] and "n" in hoofd["stappen"]:
        top = hoofd["stappen"].count("o")
        voorouders = {pad[top] for pad, r in kandidaten if r["stappen"] == hoofd["stappen"]}
        hoofd["gemeenschappelijke_voorouders"] = [{"id": q, "naam": _naam(G, q)}
                                                  for q in sorted(voorouders)]

    andere, gezien = [], {hoofd["term"]}
    for pad, r in kandidaten[1:]:
        if r["term"] and r["term"] not in gezien:
            gezien.add(r["term"])
            andere.append({"zin": r["zin"], "term": r["term"],
                           "pad": [{"id": q, "naam": _naam(G, q)} for q in pad]})

    omgekeerd = relatie(G, hoofdpad[::-1])
    uit = {"relatie": hoofd, "omgekeerd": omgekeerd, "andere_relaties": andere[:5],
           "pad": [{"id": q, "naam": _naam(G, q)} for q in hoofdpad],
           "bron": [boog_bron(G, a, b) for a, b in zip(hoofdpad, hoofdpad[1:])]}
    termen = f"{hoofd['term']} {omgekeerd['term']}"
    if "neef" in termen or "nicht" in termen:
        uit["toelichting"] = NEEF_TOELICHTING
    return uit


# ---------- alle familieleden van één soort ----------
# Welke termen bij een soort horen. Een klein taalmodel kan "de grootouders van X" niet
# betrouwbaar in stappen opzoeken (eerst ouders, dan hun ouders); deze functie doet het in één keer.
SOORTEN = {
    "grootouders": {"grootvader", "grootmoeder"},
    "overgrootouders": {"overgrootvader", "overgrootmoeder"},
    "kleinkinderen": {"kleinzoon", "kleindochter"},
    "achterkleinkinderen": {"achterkleinzoon", "achterkleindochter"},
    "ooms en tantes": {"oom", "tante", "halfoom", "halftante", "aangetrouwde oom", "aangetrouwde tante"},
    "neven en nichten": {"neef", "nicht", "halfneef", "halfnicht"},
    "schoonouders": {"schoonvader", "schoonmoeder"},
    "schoonkinderen": {"schoonzoon", "schoondochter"},
    "schoonbroers en schoonzussen": {"schoonbroer", "schoonzus"},
    "stiefouders": {"stiefvader", "stiefmoeder"},
    "stiefkinderen": {"stiefzoon", "stiefdochter"},
}
MAX_AFSTAND = 4   # neven/nichten en aangetrouwde ooms/tantes liggen 4 stappen ver


def past(term, soort):
    # bij onbekend geslacht is de term "neef/nicht": dan telt elk deel
    return bool(term) and any(t in SOORTEN[soort] for t in term.split("/"))


def familieleden(G, x, soort):
    """Alle personen die voor x tot de gevraagde soort behoren, met hun term en pad.

    Bekijkt iedereen tot MAX_AFSTAND stappen ver en bepaalt per persoon de relatie
    (bepaal_relatie). Ook een tweede relatie telt (iemand kan neef én schoonbroer zijn).
    """
    U = G.to_undirected(as_view=True)
    uit = []
    for y in nx.single_source_shortest_path_length(U, x, cutoff=MAX_AFSTAND):
        if y == x:
            continue
        r = bepaal_relatie(G, x, y)
        termen = [(r["relatie"]["term"], r["relatie"]["uitleg"])] + \
                 [(a["term"], "") for a in r.get("andere_relaties", [])]
        term, uitleg = next(((t, u) for t, u in termen if past(t, soort)), (None, None))
        if term:
            uit.append({"id": y, "term": term, "uitleg": uitleg, "pad": r["pad"], "bron": r["bron"]})
    return sorted(uit, key=lambda f: G.nodes[f["id"]].get("geboren") or 9999)
