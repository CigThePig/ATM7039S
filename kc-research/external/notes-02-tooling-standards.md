# Verified source notes — tooling and standards (fetched 2026-12-08)

## Aider — "Building a better repository map with tree sitter" (2023-10-22)
- tree-sitter extracts definitions/references; files are graph nodes, edges are dependencies; a graph-ranking algorithm selects the most relevant identifiers to fit `--map-tokens` (default 1k).
- Page does not name PageRank (aider's code uses it; not verified from this page).
- Applicability to ATM7039S: PARTIAL. ~100 Python tools + C payloads benefit from a symbol map, but most knowledge here is JSON/markdown, not code symbols. The dependency spec already gives a curated file→component graph.

## SQLite FTS5 (sqlite.org/fts5.html)
- unicode61 default tokenizer with `tokenchars` (e.g. '-_'), porter stemmer wrapper, trigram tokenizer (substring, indexed LIKE/GLOB, <3 chars won't match).
- bm25() with per-column weights; k1=1.2, b=0.75 fixed; snippet()/highlight(); external-content tables; prefix indexes.
- Applicability: HIGH. In Python stdlib sqlite3 on most platforms; zero dependencies; deterministic. Identifier tokens like 0xb0238028, SYS_CTL3, OBS-012 need `tokenchars '_'`/custom handling.

## Diátaxis (diataxis.fr)
- Four types: tutorials (learning), how-to (task), reference (information), explanation (understanding).
- Applicability: MEDIUM. Useful vocabulary for separating generated reference (registers, findings) from explanation (reports) and how-to (physical test guides). It does not address evidence status, which is the project's main need.

## W3C PROV-DM (Recommendation, 2013-04-30)
- Entity / Activity / Agent; wasGeneratedBy, used, wasDerivedFrom, wasAttributedTo, wasAssociatedWith, actedOnBehalfOf, wasInvalidatedBy; revision is a subtype of derivation.
- Applicability: MEDIUM as vocabulary (claim wasDerivedFrom observation; result wasGeneratedBy activity=trial/replay), LOW as a full RDF implementation (cost > benefit at this size).

## FAIR (Wilkinson et al., Sci Data 2016, doi:10.1038/sdata.2016.18)
- FETCH FAILED (nature.com login redirect). Principles summarized from prior knowledge and marked unverified in this session: Findable (persistent identifiers, rich metadata, indexed), Accessible, Interoperable (shared vocabularies, qualified references), Reusable (provenance, licence).
- Applicability: MEDIUM — persistent IDs and qualified references are the directly relevant parts.

## DuckDB (duckdb.org, v2.0.1 notice on 2026-12-08)
- In-process analytical SQL DB, MIT, reads CSV/JSON/Parquet. read_json and FTS extension not verified from this fetch.
- Applicability: LOW-MEDIUM. Strong for analytical queries over large JSON, but adds a binary dependency; SQLite+json1 covers the needed queries here (tested in prototypes).
