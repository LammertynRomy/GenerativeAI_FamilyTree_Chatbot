"""Stap 5a: de stamboom in Postgres zetten.

Leest data/stamboom.json (uit stap 2) en zet alle personen in de tabel personen
en alle bogen in de tabel relaties. data/stamboom.json blijft de bron: dit script
mag je altijd opnieuw draaien, de tabellen worden dan volledig ververst.
De tekststukken van rag.py (tabel stukken) blijven daarbij staan.

lees_graaf() doet het omgekeerde: die bouwt dezelfde NetworkX-graaf uit de database.
De stamboomserver gebruikt dat met STAMBOOM_BRON=db. Het rekenen blijft in NetworkX.

Gebruik:
    docker compose run --rm stamboom python stamboom/naar_postgres.py
"""
import json
import os
from pathlib import Path

import networkx as nx
import psycopg

STAMBOOM = Path(__file__).resolve().parent.parent / "data" / "stamboom.json"
SCHEMA = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
# In Docker zet compose.yml DATABASE_URL (host "db"); lokaal is het localhost.
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://stamboom:stamboom@localhost:5432/stamboom")

KOLOMMEN = ("id", "naam", "geslacht", "geboren", "overleden", "wiki")


def verbind():
    return psycopg.connect(DATABASE_URL)


def schrijf_graaf(conn, G):
    """Ververst personen en relaties in één transactie: bij een fout blijft de oude stamboom staan."""
    with conn.transaction():
        conn.execute(SCHEMA.read_text(encoding="utf-8"))
        conn.execute("DELETE FROM relaties")
        # bijwerken in plaats van alles wissen, zodat de koppeling met stukken.persoon_id blijft
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO personen (id, naam, geslacht, geboren, overleden, wiki)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET naam = EXCLUDED.naam, geslacht = EXCLUDED.geslacht,
                       geboren = EXCLUDED.geboren, overleden = EXCLUDED.overleden, wiki = EXCLUDED.wiki""",
                [(q, d["naam"], d.get("geslacht"), d.get("geboren"), d.get("overleden"), d.get("wiki"))
                 for q, d in G.nodes(data=True)])
            # personen die uit de stamboom verdwenen zijn (bv. via correcties.json)
            cur.execute("DELETE FROM personen WHERE NOT (id = ANY(%s))", (list(G.nodes),))
            cur.executemany("INSERT INTO relaties (van, naar, type) VALUES (%s, %s, %s)",
                            [(a, b, d["type"]) for a, b, d in G.edges(data=True)])


def lees_graaf(conn=None):
    """Bouwt de stamboomgraaf uit Postgres, met dezelfde vorm als uit data/stamboom.json."""
    eigen = conn is None
    conn = conn or verbind()
    try:
        G = nx.DiGraph()
        for rij in conn.execute(f"SELECT {', '.join(KOLOMMEN)} FROM personen"):
            q, *velden = rij
            G.add_node(q, **dict(zip(KOLOMMEN[1:], velden)))
        for van, naar, soort in conn.execute("SELECT van, naar, type FROM relaties"):
            G.add_edge(van, naar, type=soort)
        return G
    finally:
        if eigen:
            conn.close()


def main():
    G = nx.node_link_graph(json.loads(STAMBOOM.read_text(encoding="utf-8")), edges="edges")
    with verbind() as conn:
        schrijf_graaf(conn, G)
        terug = lees_graaf(conn)
        n_personen = conn.execute("SELECT count(*) FROM personen").fetchone()[0]
        n_relaties = conn.execute("SELECT count(*) FROM relaties").fetchone()[0]

    print(f"In Postgres: {n_personen} personen, {n_relaties} relaties")
    # controle: uit de database moet exact dezelfde graaf komen als uit het JSON-bestand
    gelijk = (dict(terug.nodes(data=True)) == dict(G.nodes(data=True))
              and set(terug.edges(data="type")) == set(G.edges(data="type")))
    print("Controle: graaf uit Postgres is gelijk aan data/stamboom.json" if gelijk
          else "[!] Graaf uit Postgres wijkt af van data/stamboom.json")


if __name__ == "__main__":
    main()
