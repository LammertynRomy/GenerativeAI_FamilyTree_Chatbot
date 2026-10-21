"""Stap 2: de stamboomgraaf bouwen en nakijken.

Leest data/personen.json (uit stap 1), past data/correcties.json toe als dat bestaat,
bouwt een NetworkX-graaf, print een controlerapport en bewaart data/stamboom.json.

Gebruik:
    python stamboom/stap2_graaf.py                  # bouwen + controleren
    python stamboom/stap2_graaf.py Boudewijn Fabiola # ook steekproeven printen
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

import networkx as nx

PERSONEN = Path("data/personen.json")
CORRECTIES = Path("data/correcties.json")
UITVOER = Path("data/stamboom.json")

VOORBEELD_CORRECTIES = {
    "verwijder_personen": [],          # ["Q123"]
    "namen": {},                        # {"Q123": "Juiste naam"}
    "geslacht": {},                     # {"Q123": "vrouwelijk"}
    "voeg_ouder_toe": [],               # [["Q_ouder", "Q_kind"]]
    "verwijder_ouder": [],              # [["Q_ouder", "Q_kind"]]
    "voeg_partner_toe": [],             # [["Q_a", "Q_b"]]
    "verwijder_partner": [],            # [["Q_a", "Q_b"]]
}


# ---------- bouwen ----------
def bouw_graaf(personen):
    G = nx.DiGraph()
    for p in personen:
        G.add_node(p["id"], naam=p["naam"], geslacht=p.get("geslacht"),
                   geboren=p.get("geboren"), overleden=p.get("overleden"),
                   wiki=p.get("wiki"))
    ids = set(G.nodes)
    for p in personen:
        # beide kanten samenvoegen: "mijn ouders" en "mijn kinderen"
        for ouder in p.get("ouders", []):
            if ouder in ids:
                G.add_edge(ouder, p["id"], type="ouder")
        for kind in p.get("kinderen", []):
            if kind in ids:
                G.add_edge(p["id"], kind, type="ouder")
        for partner in p.get("partners", []):
            if partner in ids and partner != p["id"]:
                G.add_edge(p["id"], partner, type="partner")
                G.add_edge(partner, p["id"], type="partner")
    return G


def pas_correcties_toe(G, c):
    for q in c.get("verwijder_personen", []):
        if q in G:
            G.remove_node(q)
    for q, naam in c.get("namen", {}).items():
        if q in G:
            G.nodes[q]["naam"] = naam
    for q, geslacht in c.get("geslacht", {}).items():
        if q in G:
            G.nodes[q]["geslacht"] = geslacht
    for ouder, kind in c.get("voeg_ouder_toe", []):
        G.add_edge(ouder, kind, type="ouder")
    for ouder, kind in c.get("verwijder_ouder", []):
        if G.has_edge(ouder, kind):
            G.remove_edge(ouder, kind)
    for a, b in c.get("voeg_partner_toe", []):
        G.add_edge(a, b, type="partner")
        G.add_edge(b, a, type="partner")
    for a, b in c.get("verwijder_partner", []):
        for x, y in ((a, b), (b, a)):
            if G.has_edge(x, y):
                G.remove_edge(x, y)


# ---------- hulpfuncties voor de tools later ----------
def ouders(G, q):
    return [o for o in G.predecessors(q) if G.edges[o, q]["type"] == "ouder"]


def kinderen(G, q):
    return [k for k in G.successors(q) if G.edges[q, k]["type"] == "ouder"]


def partners(G, q):
    return [p for p in G.successors(q) if G.edges[q, p]["type"] == "partner"]


def naam(G, q):
    d = G.nodes[q]
    jaren = f"{d.get('geboren') or '?'}-{d.get('overleden') or ''}"
    return f"{d['naam']} ({jaren})"


# ---------- controles ----------
def controleer(G):
    problemen = 0

    def meld(titel, items):
        nonlocal problemen
        if items:
            problemen += len(items)
            print(f"\n[!] {titel}: {len(items)}")
            for i in items[:20]:
                print("    -", i)
            if len(items) > 20:
                print(f"    ... en nog {len(items) - 20}")

    meld("Personen zonder naam (naam is nog een Q-code)",
         [q for q in G if re.fullmatch(r"Q\d+", G.nodes[q]["naam"] or "")])
    meld("Personen zonder geslacht",
         [naam(G, q) for q in G if not G.nodes[q].get("geslacht")])

    sleutels = Counter((G.nodes[q]["naam"], G.nodes[q].get("geboren")) for q in G)
    meld("Mogelijk dubbele personen (zelfde naam en geboortejaar)",
         [f"{n} ({j})" for (n, j), aantal in sleutels.items() if aantal > 1])

    meld("Kinderen met meer dan twee ouders",
         [f"{naam(G, q)}: {[naam(G, o) for o in ouders(G, q)]}"
          for q in G if len(ouders(G, q)) > 2])

    dubbel_geslacht = []
    for q in G:
        telling = Counter(G.nodes[o].get("geslacht") for o in ouders(G, q))
        for geslacht, aantal in telling.items():
            if geslacht and aantal > 1:
                dubbel_geslacht.append(f"{naam(G, q)}: {aantal} ouders met geslacht '{geslacht}'")
    meld("Twee vaders of twee moeders", dubbel_geslacht)

    meld("Ouder jonger dan kind",
         [f"{naam(G, o)} -> {naam(G, k)}" for o, k, d in G.edges(data=True)
          if d["type"] == "ouder" and G.nodes[o].get("geboren") and G.nodes[k].get("geboren")
          and G.nodes[o]["geboren"] >= G.nodes[k]["geboren"]])

    meld("Personen zonder enige relatie",
         [naam(G, q) for q in G if G.degree(q) == 0])

    delen = list(nx.weakly_connected_components(G))
    if len(delen) > 1:
        kleine = sorted(delen, key=len)[:-1]
        meld(f"Losse stukken naast de hoofdstamboom ({len(delen)} stukken in totaal)",
             [", ".join(naam(G, q) for q in list(deel)[:4]) for deel in kleine])

    n_ouder = sum(1 for *_, d in G.edges(data=True) if d["type"] == "ouder")
    n_partner = sum(1 for *_, d in G.edges(data=True) if d["type"] == "partner") // 2
    print(f"\nGraaf: {G.number_of_nodes()} personen, {n_ouder} ouder-kindrelaties, "
          f"{n_partner} huwelijken/partnerschappen")
    print("Geen problemen gevonden." if problemen == 0
          else f"{problemen} mogelijke problemen. Los ze op in {CORRECTIES}.")


def steekproef(G, zoekterm):
    gevonden = [q for q in G if zoekterm.lower() in G.nodes[q]["naam"].lower()]
    if not gevonden:
        print(f"\nNiemand gevonden voor '{zoekterm}'")
    for q in gevonden:
        print(f"\n{naam(G, q)}  [{q}]")
        print("  ouders:  ", [naam(G, o) for o in ouders(G, q)])
        print("  partners:", [naam(G, p) for p in partners(G, q)])
        print("  kinderen:", [naam(G, k) for k in kinderen(G, q)])
        print("  wiki:    ", G.nodes[q].get("wiki"))


# ---------- hoofdprogramma ----------
def main():
    personen = json.loads(PERSONEN.read_text(encoding="utf-8"))
    G = bouw_graaf(personen)

    if CORRECTIES.exists():
        pas_correcties_toe(G, json.loads(CORRECTIES.read_text(encoding="utf-8")))
        print(f"Correcties toegepast uit {CORRECTIES}")
    else:
        CORRECTIES.write_text(json.dumps(VOORBEELD_CORRECTIES, indent=2), encoding="utf-8")
        print(f"Leeg correctiebestand aangemaakt: {CORRECTIES}")

    controleer(G)

    for zoekterm in sys.argv[1:]:
        steekproef(G, zoekterm)

    UITVOER.write_text(json.dumps(nx.node_link_data(G), ensure_ascii=False, indent=2),
                       encoding="utf-8")
    print(f"\nGraaf opgeslagen in {UITVOER}")


if __name__ == "__main__":
    main()
