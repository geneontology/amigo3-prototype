# Solr cores and schema

Solr serves interactive search, filtering, sorting and facets. It holds no data of its
own: every document comes from a build's Parquet files, and every result is rebuilt
from the record stored with it. The publisher and query compiler are in
`src/amigo3/solr.py`. The DuckDB backend (`--backend duckdb`) answers the same queries
without Solr.

## One core per build

`amigo3 publish` (`just publish`) indexes the current build into its own core,
`amigo3_<build id>`. It never writes into a core that a server may be using.

Before writing to Solr it checks that no indexed string is over 32,766 bytes, the most
Solr accepts, and otherwise stops with the records and fields to fix.

1. **Create** the core from Solr's stock `_default` configset, unless it already
   exists. A core that exists with a matching receipt (`solr.json` in the build) is
   already published: publishing only points `data/published.json` at it and stops
   there, so publishing an older build again goes back to it.
2. **Add the schema** through Solr's Schema API (below).
3. **Index** each collection's Parquet file in batches, after checking the file's
   checksum against the build manifest. Batches are retried on transient errors.
4. **Commit and verify:** each collection's document count in Solr must equal the
   number of rows indexed.
5. **Publish the pointer:** only then are `solr.json` and `data/published.json`
   written.

A failed publish can be rerun: it clears and refills only that build's core. An API
server pins one build when it starts and queries only that build's core, so it keeps
serving its build until restarted. Builds and their cores are deleted together by
`amigo3 prune`, which `just publish` runs afterwards (see
[loaded species](species.md) for retention). Worktrees share one Solr, so prune never
deletes a core whose build is not in its own `data/builds`.

## All collections in one core

Genes, annotations, terms, GO-CAMs and the other collections share the core. Each
document has:

| Field | Meaning |
|---|---|
| `id` | `<collection>\|<record id>`, Solr's unique key (needed for cursor paging) |
| `record_id` | The record's own identifier, e.g. `HGNC:1100` |
| `collection` | Which collection the document belongs to; every query filters on it |
| `payload` | The whole record as JSON, stored but not indexed |
| `name_prefix` | The record's names, symbols, synonyms and identifiers, to find by the start of a word |
| one field per projection column | Indexed with docValues for filtering, sorting and facets, but not stored |

A few annotation columns are not indexed, because they make a core about a quarter larger and no
page queries them: `record_fingerprint`, `source_line`, `gene_name` and `gene_identifiers`. They are
returned with each record. A query that filters, counts or sorts on one is refused by both engines.
`unindexed` in `search.yaml` lists them.

Results return only `payload`, so Solr finds and counts, and the record shown is
exactly the Parquet row.

## Where the schema comes from

There is no hand-written Solr schema file. `publish()` builds the field list from:

1. **`schema/amigo3.yaml` (LinkML)**, which declares each collection's attributes:
   range (`string`, `integer` or `boolean`) and whether they are multivalued.
2. **The build's Parquet files.** Loading a build checks every Parquet column against
   its LinkML declaration; an undeclared column or a disagreeing type is an error.
3. **A fixed mapping to Solr field types:**

   | Projection | Solr |
   |---|---|
   | `integer` | `plong` |
   | `boolean` | `boolean` |
   | anything else | `string` (exact match) |
   | list | `multiValued: true` |
   | `search_text` | `amigo_text`: split at colons, standard tokenizer, lowercased, no docValues |

`name_prefix` is the one field that is not a projection column. Its type, `amigo_prefix`, splits
text like `amigo_text` and also indexes the first 2 to 40 characters of each word.
`PREFIX_SOURCES` in `solr.py` lists the columns it is filled from; each is also in the search text.
It makes a core about 10% larger. An annotation has only its gene's symbol and ID and its term
there: with the gene's name and all its identifiers too, a core would be 43% larger.

A field name shared by several collections must have the same type and multiplicity
in each, or publishing fails with "Incompatible shared field".

`search_text` is assembled per collection during the build (for example a gene's
symbol, name, synonyms and review description). Free-text search runs edismax over it and
`name_prefix`, with every word required. A word in a name or identifier is therefore found by
how it starts (`kin`, `GO:001630`), and any other text by whole words. Because text is split
at colons, an identifier is found with its prefix or without it (`UniProtKB:P04637` or
`P04637`), in any case.

The build ID does not cover this schema, so a core keeps the schema it was published with.
To give an already published build a changed one, delete its receipt
(`data/builds/<build id>/solr.json`) and run `amigo3 publish` again. That re-indexes the core
in place: until it finishes, a server using that core may miss some records. A server looks for
`name_prefix` at its first search, so restart it afterwards. On a core without the field,
search finds whole words only.

[`src/amigo3/search.yaml`](../src/amigo3/search.yaml) decides presentation: which
fields are facets, columns, sorts, display presets and dashboards. Apart from `unindexed`, it does
not change the Solr schema.

## Queries

The browser and API send AmiGO's own query JSON (`POST /api/query`); nothing outside
the API sees Solr syntax.

- **Filters** become filter queries, each tagged so a facet can exclude its own
  filter and still show the other values.
- **Facets** use the JSON Facet API. Breakdowns and dashboards first rank both
  dimensions across the whole result, then count their bounded intersections.
- **Sorting** follows the collection's sort clauses. A clause that ranks one value
  first (e.g. proteins first) becomes `if(query(...),1,0)`. The recommended sort ranks a
  record whose name or ID is the whole search text first, in any case, and then records that
  have every word whole above those found by the start of a word; other clauses compare
  values exactly. Records with no value, or an empty one, come last in both directions;
  a missing number sorts as 0. Every sort ends with `id asc`, as Solr's cursors require.
- **Paging** uses Solr's `cursorMark`, wrapped in an opaque cursor bound to the build,
  so a cursor from one build is rejected by another.

## Local Solr

`just solr-local` starts Solr 9.9 natively on port 8987 (`scripts/solr_local.py`),
with its home and cores under `.runtime/solr-9.9.0-slim/server/solr` in the checkout
(git-ignored). `just solr` starts it with Docker instead, keeping cores in the
`solr-data` volume. Either way the cores sit outside `data/` and take 2–4 GB each,
so pruning frees space in both places.
