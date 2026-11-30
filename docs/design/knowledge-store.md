# Wakari knowledge store

Status: **draft for review** · Last updated: 2026-11-30

How the knowledge core stores and retrieves what it knows: text, embeddings and a knowledge graph,
all in one Postgres database. Items marked **(guess)** are defaults chosen to keep moving and are
collected under [Open questions](#12-open-questions).

Related: [event bus](event-bus.md) (how data arrives).

## 1. Decision

- **One Postgres database** holds everything: the raw event log, documents, text chunks with
  **pgvector** embeddings, and the knowledge graph as **RDF triples**.
- **SPARQL** queries run through **rdflib** (Python), using Postgres as rdflib's store.
- Graph nodes and chunks **share identifiers**, so retrieval can do a vector search and then walk
  the graph from the hits (GraphRAG).
- Standard vocabularies first (schema.org, FOAF, SKOS, Dublin Core, PROV-O); a small `wk:`
  namespace only for gaps.
- **Later, if needed:** Oxigraph as a fast, disposable SPARQL index rebuilt from Postgres. The data
  model does not change when it's added.

### Why this shape

| Need | How it's met |
|---|---|
| One thing to back up and restore | Everything is in one Postgres database. |
| Semantic search | pgvector HNSW indexes on chunk embeddings. |
| Keyword search | Postgres full-text search (`tsvector`) on the same chunks. |
| Relationships (who, what, where, which topic) | RDF triples, queried with SPARQL or plain SQL. |
| Interoperability and export | RDF is a standard: export to Turtle, N-Quads or JSON-LD with no custom format. |
| Room to grow | Oxigraph can be added as a read index without migrating data. |

Alternatives considered: a property-graph database such as Neo4j (second system to run and back
up, non-standard export), Apache AGE (Cypher inside Postgres, but not RDF/SPARQL and harder to
install), plain relational tables for entities and edges (simple, but every new relationship type is
a migration and there's no standard query language or export).

## 2. Layers

```
  events            append-only CloudEvents from the bus (see event-bus.md §6.2)
     │  handlers
     ▼
  documents         one row per ingested thing (capture, email, file, calendar entry, app event)
     │  chunking
     ▼
  chunks ────────── chunk_embeddings (pgvector, one row per chunk per embedding model)
     │  extraction (LLM + rules)
     ▼
  quads             RDF triples in named graphs: people, places, topics, events, mentions…
```

Every layer can be rebuilt from the one above it. `events` is the only layer that must never be
lost; the rest is derived (but expensive to derive, so it is backed up too).

## 3. Identifiers

Every node in the graph is an IRI. Wakari mints its own IRIs as:

```
urn:wakari:<kind>:<ulid>
```

| Kind | Example | Same ULID as |
|---|---|---|
| `doc` | `urn:wakari:doc:01JE0R…` | `documents.id` |
| `chunk` | `urn:wakari:chunk:01JE0S…` | `chunks.id` |
| `person` | `urn:wakari:person:01JE0T…` | – |
| `org`, `place`, `event`, `thing` | … | – |
| `topic` | `urn:wakari:topic:01JE0V…` | – |
| `graph` | `urn:wakari:graph:01JE0W…` | named graph for one extraction run (§5.3) |

The shared ULID is what links the vector world and the graph world: a pgvector hit on
`chunks.id = 01JE0S…` is the graph node `urn:wakari:chunk:01JE0S…`, with no lookup table.

`urn:` IRIs are deliberate: they are valid IRIs, never accidentally dereferenced, and don't claim a
web domain. **(guess)** A deployment can configure an `https://` base instead if it wants to publish
linked data.

External identifiers are kept as data, not as node IRIs: e.g. a person's email is
`schema:email "mailto:…"`, a calendar entry's provider id is `schema:identifier`.

## 4. Vocabulary

### 4.1 Prefixes

```turtle
@prefix schema:  <https://schema.org/> .
@prefix foaf:    <http://xmlns.com/foaf/0.1/> .
@prefix skos:    <http://www.w3.org/2004/02/skos/core#> .
@prefix dcterms: <http://purl.org/dc/terms/> .
@prefix prov:    <http://www.w3.org/ns/prov#> .
@prefix owl:     <http://www.w3.org/2002/07/owl#> .
@prefix wk:      <urn:wakari:vocab:> .
```

### 4.2 Classes

| Thing | Class | Notes |
|---|---|---|
| Person | `schema:Person` (also `foaf:Person`) | People profiles hang off this node. |
| Organisation | `schema:Organization` | |
| Place | `schema:Place` | |
| Calendar or real-world event | `schema:Event` | |
| Email | `schema:EmailMessage` | |
| Capture (dictation, meeting, note) | `schema:CreativeWork` + `wk:Capture` | Meeting captures also link a `schema:Event`. |
| File / cloud document | `schema:DigitalDocument` | |
| Photo | `schema:Photograph` | |
| Other app event (generic handler) | `wk:Observation` | Anything from a third-party publisher. |
| Text chunk | `wk:Chunk` | |
| Topic | `skos:Concept` in the `wk:Topics` `skos:ConceptScheme` | e.g. Work, Home, Family, Holidays, nested with `skos:broader`. |

### 4.3 Properties (main ones)

| Relationship | Property |
|---|---|
| Chunk belongs to document | `wk:chunkOf` (and `schema:position` for order) |
| Document is about a topic | `dcterms:subject` → `skos:Concept` |
| Document or chunk mentions an entity | `schema:mentions` |
| Author / sender | `schema:author`, `schema:sender` |
| Recipients / attendees | `schema:recipient`, `schema:attendee` |
| People who know each other | `foaf:knows` |
| Works for / member of | `schema:worksFor`, `schema:memberOf` |
| Where / when | `schema:location`, `schema:startDate`, `schema:endDate`, `dcterms:created` |
| Same real-world thing | `owl:sameAs` (used sparingly; see §5.4) |
| Where a fact came from | named graph + `prov:wasDerivedFrom`, `prov:wasGeneratedBy` (§5.3) |
| Which app published the source event | `wk:publishedBy` → `urn:wakari:app:<app-id>` |

Rule: if schema.org, FOAF, SKOS, Dublin Core or PROV-O has a fitting term, use it. Add a `wk:` term
only when none fits, and document it in `ontology/wakari.ttl` (planned).

## 5. Storage

### 5.1 Tables

```sql
-- Raw events from the bus. Append-only. The system of record.
CREATE TABLE events (
  pk          bigserial PRIMARY KEY,
  source      text NOT NULL,
  id          text NOT NULL,
  type        text NOT NULL,
  time        timestamptz,
  received_at timestamptz NOT NULL DEFAULT now(),
  envelope    jsonb NOT NULL,
  UNIQUE (source, id)
);

-- One row per ingested item.
CREATE TABLE documents (
  id           text PRIMARY KEY,            -- ULID, IRI urn:wakari:doc:<id>
  event_pk     bigint REFERENCES events(pk),
  kind         text NOT NULL,               -- capture | email | file | calendar | observation …
  title        text,
  content_uri  text,                        -- file://… or blob reference
  sensitivity  text NOT NULL DEFAULT 'personal',  -- public | personal | private
  created_at   timestamptz,
  ingested_at  timestamptz NOT NULL DEFAULT now(),
  metadata     jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE chunks (
  id           text PRIMARY KEY,            -- ULID, IRI urn:wakari:chunk:<id>
  document_id  text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  position     int  NOT NULL,
  text         text NOT NULL,
  sensitivity  text NOT NULL,               -- copied from the document for fast filtering
  tsv          tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED
);
CREATE INDEX chunks_tsv ON chunks USING gin (tsv);

-- Embeddings are per model, so switching models doesn't overwrite the old vectors.
CREATE TABLE chunk_embeddings (
  chunk_id   text NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
  model      text NOT NULL,                 -- e.g. 'nomic-embed-text'
  embedding  vector NOT NULL,
  PRIMARY KEY (chunk_id, model)
);
-- One HNSW index per model, each with its fixed dimension, e.g.:
CREATE INDEX chunk_emb_nomic ON chunk_embeddings
  USING hnsw ((embedding::vector(768)) vector_cosine_ops)
  WHERE model = 'nomic-embed-text';
```

The RDF tables are owned by the rdflib store (§5.2). Whichever store implementation is used, the
logical shape is a **quad**: `(subject, predicate, object, graph)`, indexed for the common access
patterns (`s p ?`, `? p o`, `s ? ?`, `? ? o`, and by graph).

### 5.2 rdflib on Postgres

rdflib talks to storage through a pluggable `Store` interface. Two ways to back it with Postgres:

1. **`rdflib-sqlalchemy`**, the existing SQL store plugin. Quickest start. Its maintenance has
   slowed, so pin the version and check it against current rdflib before relying on it. **(verify)**
2. **A small Wakari `Store` implementation** over our own `quads` table. More code (the `Store`
   interface is roughly `add`, `remove`, `triples`, `contexts`, `__len__`, namespaces), but we
   control the schema, the indexes and the transaction boundaries, and it can share a transaction
   with chunk inserts.

Recommendation: **start with option 2** **(guess)**. It's a few hundred lines, removes a dependency
risk, and lets one ingestion transaction write the document, its chunks and its triples atomically.
Option 1 stays a fallback if the custom store turns out to be more work than expected.

Either way, application code only sees rdflib's `Dataset`/`Graph` API and SPARQL.

### 5.3 Provenance with named graphs

Every set of triples is written into a **named graph** for the run that produced it:

```turtle
GRAPH <urn:wakari:graph:01JE0W…> {
  <urn:wakari:doc:01JE0R…>  dcterms:subject  <urn:wakari:topic:home> .
  <urn:wakari:doc:01JE0R…>  schema:mentions  <urn:wakari:person:01JE0T…> .
}

# Metadata about that graph, in the default graph:
<urn:wakari:graph:01JE0W…>
    prov:wasDerivedFrom   <urn:wakari:doc:01JE0R…> ;
    prov:wasGeneratedBy   [ a prov:Activity ;
                            wk:extractor "llm-entities/1" ;
                            wk:model "llama3.1:8b" ;
                            prov:endedAtTime "2026-11-30T09:31:00Z" ] ;
    wk:confidence 0.82 .
```

This gives, for free:

- **"Why does Wakari think this?"** Follow the graph back to the document and the model.
- **Clean re-extraction.** Re-running extraction with a better model drops the old graph and writes
  a new one; facts from other sources are untouched.
- **Clean deletion.** Deleting a document deletes its chunks, embeddings and named graphs.
- **User edits win.** Facts the user adds or corrects go into a `urn:wakari:graph:user` graph that
  extraction never overwrites.

### 5.4 Entity resolution

The same person shows up as an email sender, a calendar attendee and a name in a dictation.

1. **Deterministic first:** same email address, phone number or provider id → same node.
2. **Probabilistic second:** name similarity plus shared context (same org, co-occurring people),
   scored; above a threshold, merge; in a band below it, queue for the user to confirm.
3. **Merging** rewrites the losing node's triples onto the winner and records
   `<loser> owl:sameAs <winner>` in the user graph, so external references still resolve.

Thresholds are **(guess)** and will be tuned on real data.

## 6. Writing: from event to graph

Runs in the knowledge core's processing workers (see event-bus.md §7.2), one transaction per
document:

1. Handler for the event `type` creates the `documents` row and its typed node
   (`schema:EmailMessage`, `wk:Capture`, `wk:Observation`, …) with the structured facts it already
   knows (sender, attendees, times) – no LLM needed for these.
2. Text is split into chunks (**~500 tokens, 50 overlap (guess)**, respecting paragraph and speaker
   turns), each chunk gets a node with `wk:chunkOf`.
3. Embeddings are computed per chunk with the configured local model.
4. LLM extraction proposes entities, topics and relationships as JSON; the core validates them
   against the vocabulary, resolves entities (§5.4) and writes them into a new named graph.
5. Topic filing: `dcterms:subject` links to existing `skos:Concept`s; new topics are proposed, not
   silently created. **(guess)**
6. Commit, then publish `wakari.core.document.indexed.v1` (and `topic.updated`, `person.updated`).

Sensitivity is enforced here: for `private` documents steps 3 and 4 only ever use local models.

## 7. Reading: GraphRAG retrieval

```
 question
    │
    ├─▶ embed (same model as the index) ─▶ pgvector top-k chunks ──┐
    ├─▶ full-text query ──────────────────▶ tsvector top-k chunks ─┼─▶ fuse (reciprocal rank)
    │                                                              │
    │                                      seed chunks ◀───────────┘
    │                                           │
    │            graph expansion (1–2 hops, SPARQL or SQL on quads)
    │            chunk → document → mentioned people / topics / events
    │            → other chunks about the same entities, recent first
    │                                           │
    └──────────────▶  rerank + filter by sensitivity  ──▶  context for the model, with citations
```

Example expansion: from seed chunks, find the people they mention and other recent documents about
those people.

```sparql
PREFIX schema:  <https://schema.org/>
PREFIX dcterms: <http://purl.org/dc/terms/>
PREFIX wk:      <urn:wakari:vocab:>

SELECT ?person ?doc ?created WHERE {
  VALUES ?seed { <urn:wakari:chunk:01JE0S…> <urn:wakari:chunk:01JE0X…> }
  ?seed   wk:chunkOf       ?seedDoc .
  ?seedDoc schema:mentions ?person .
  ?person a schema:Person .
  ?doc    schema:mentions  ?person ;
          dcterms:created  ?created .
  FILTER (?doc != ?seedDoc)
}
ORDER BY DESC(?created)
LIMIT 20
```

Other query types the graph makes easy, without vectors at all:

- **People profile:** everything about one `schema:Person`: who they work with, meetings, recent
  mentions, open topics. A SPARQL `CONSTRUCT`, then an LLM summary that is cached and refreshed on
  `person.updated`.
- **Topic page:** all documents with `dcterms:subject` in a topic or its narrower topics
  (`skos:broader*` property path).
- **Timeline:** events and documents for a person, place or topic, ordered by date.

## 8. Performance and the Oxigraph escape hatch

Expected scale for one person over years: hundreds of thousands of documents, low millions of
chunks and triples. **(guess)** Postgres and pgvector handle that comfortably.

rdflib evaluates SPARQL in Python and asks the store one triple pattern at a time, so complex
queries over millions of triples can get slow. Mitigations, in order:

1. **Hot paths in SQL.** The 1–2 hop expansion in retrieval is a fixed shape; it can be a hand-written
   SQL query on the quads table. SPARQL stays for ad-hoc and user-written queries.
2. **Good indexes** on the quads table for the patterns that matter.
3. **Oxigraph as a read index.** A separate, disposable SPARQL store (Rust, embeddable via
   `pyoxigraph`), rebuilt from Postgres and kept fresh from the `wakari.core.*` events. Postgres stays
   the source of truth; if the index is lost, rebuild it. Added only when measurements say so.

## 9. Export and portability

Because the graph is RDF, export is standard:

- `wakari export --format turtle|nquads|jsonld` dumps the graph (with named graphs in N-Quads).
- Documents and chunks export as JSON Lines alongside, with their `urn:wakari:` ids.
- Embeddings are not exported by default; they are reproducible from chunks.

## 10. Backups (pointer)

One database means one backup: `pg_dump` (or base backup + WAL archiving) of the Wakari database,
plus the inbox and any blob folders. The detailed backup design is still to come.

## 11. Configuration

| Setting | Default | Notes |
|---|---|---|
| `WAKARI_DATABASE_URL` | `postgresql://wakari@127.0.0.1:5432/wakari` | Local socket or loopback only. |
| `WAKARI_EMBED_MODEL` | `nomic-embed-text` via Ollama **(guess)** | Local by default, so `private` content can be embedded. |
| `WAKARI_IRI_BASE` | `urn:wakari:` | Set an `https://` base to publish linked data. |
| `WAKARI_CHUNK_TOKENS` | `500` | |

## 12. Open questions

1. **rdflib store:** custom Wakari `Store` (recommended) vs `rdflib-sqlalchemy`. Needs a short spike
   to confirm the effort estimate.
2. **Default embedding model** and dimension. A local model keeps `private` content local; a hosted
   embedding API could be optional for non-private content.
3. **Chunk size and overlap** for transcripts vs emails vs documents.
4. **Entity-merge thresholds** and how the confirmation queue is shown to the user.
5. **Topic creation:** propose-only (draft) vs auto-create with a review list.
6. **`urn:wakari:` vs an `https://` IRI base** as the default.
