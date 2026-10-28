-- Stap 5: één database voor de stamboom én de Wikipedia-tekst.
--
-- Postgres voert dit bestand automatisch uit bij de eerste start (lege database),
-- via /docker-entrypoint-initdb.d in compose.yml. naar_postgres.py en rag.py voeren
-- het ook zelf uit; dankzij IF NOT EXISTS kan dat altijd opnieuw zonder schade.

CREATE EXTENSION IF NOT EXISTS vector;

-- ---------- de stamboom (uit data/stamboom.json) ----------
CREATE TABLE IF NOT EXISTS personen (
    id        text PRIMARY KEY,          -- Wikidata-ID, bv. Q12976
    naam      text NOT NULL,
    geslacht  text,
    geboren   integer,
    overleden integer,
    wiki      text                       -- link naar het Nederlandstalige Wikipedia-artikel
);

-- Elke boog uit de graaf is één rij, net zoals in NetworkX:
-- type 'ouder':   van = ouder, naar = kind
-- type 'partner': staat er in beide richtingen in
CREATE TABLE IF NOT EXISTS relaties (
    van  text NOT NULL REFERENCES personen (id) ON DELETE CASCADE,
    naar text NOT NULL REFERENCES personen (id) ON DELETE CASCADE,
    type text NOT NULL CHECK (type IN ('ouder', 'partner')),
    PRIMARY KEY (van, naar, type)
);

-- ---------- de Wikipedia-tekst, opgeknipt in stukken ----------
CREATE TABLE IF NOT EXISTS stukken (
    id         serial PRIMARY KEY,
    titel      text NOT NULL,             -- titel van het artikel
    url        text NOT NULL,
    sectie     text NOT NULL,             -- bv. "Koningskwestie" of "Inleiding"
    persoon_id text REFERENCES personen (id) ON DELETE SET NULL,  -- leeg bij gebeurtenissen
    tekst      text NOT NULL,
    -- multilingual-e5-small geeft vectoren van 384 getallen
    embedding  vector(384) NOT NULL,
    -- de woorden voor het zoeken op woorden, met Nederlandse woordstammen
    -- ("troonsafstand", "troonsafstanden" -> zelfde stam). Postgres houdt dit zelf bij.
    zoektekst  tsvector GENERATED ALWAYS AS (
        to_tsvector('dutch', titel || ' ' || sectie || ' ' || tekst)
    ) STORED
);

-- HNSW-index: zoeken op betekenis (cosinusafstand, de <=> operator) zonder elke rij te overlopen
CREATE INDEX IF NOT EXISTS stukken_embedding_idx ON stukken USING hnsw (embedding vector_cosine_ops);
-- GIN-index: zoeken op woorden
CREATE INDEX IF NOT EXISTS stukken_zoektekst_idx ON stukken USING gin (zoektekst);
