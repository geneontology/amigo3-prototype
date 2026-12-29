"""Parquet publisher and compilation of generic queries into Solr JSON facets."""

from __future__ import annotations

import json
import re
import time

import duckdb
import httpx
import pyarrow.parquet as pq

from amigo3.breakdowns import breakdown_result, histogram_result
from amigo3.catalog import Catalog
from amigo3.errors import BackendUnavailable, RequestError
from amigo3.query import Filter, Query, decode_cursor, encode_cursor
from amigo3.sorting import SearchMatch, WholeWords, resolve_sort
from amigo3.sources import digest, write_json

# The tokenizer keeps letters joined by a colon together, so without the filter "UniProtKB:P04637"
# is one token and a search for "P04637" misses it. Queries pass through the same analyzer.
TEXT_TYPE = {
    "name": "amigo_text",
    "class": "solr.TextField",
    "analyzer": {
        "charFilters": [
            {"class": "solr.PatternReplaceCharFilterFactory", "pattern": ":", "replacement": " "}
        ],
        "tokenizer": {"class": "solr.StandardTokenizerFactory"},
        "filters": [{"class": "solr.LowerCaseFilterFactory"}],
    },
}
# The same words, each also indexed by its first 2 to 40 characters, so a search finds "kinase" by
# "kin". The parts of a word share its position, so "GO:001630" still finds GO:0016301 as a phrase.
PREFIX_TYPE = {
    "name": "amigo_prefix",
    "class": "solr.TextField",
    "indexAnalyzer": {
        **TEXT_TYPE["analyzer"],
        "filters": [
            *TEXT_TYPE["analyzer"]["filters"],
            {
                "class": "solr.EdgeNGramFilterFactory",
                "minGramSize": "2",
                "maxGramSize": "40",
                "preserveOriginal": "true",
            },
        ],
    },
    "queryAnalyzer": TEXT_TYPE["analyzer"],
}
PREFIX_FIELD = "name_prefix"
# The names and identifiers of a record, all of them part of its search text. Descriptions and other
# prose are found by whole words only: any word there would match far too much.
PREFIX_SOURCES = {
    "genes": ("id", "symbol", "name", "synonyms", "identifiers"),
    # There are many annotations per gene. Repeating its name, synonyms and other identifiers in
    # each would make the core 43% larger, not 10%; those are found on the gene.
    "annotations": ("gene_id", "gene_symbol", "ontology_class_id", "term_label"),
    "reaction_participants": ("reaction_id", "chemical_id"),
}
DEFAULT_PREFIX_SOURCES = ("id", "label", "synonyms", "alt_ids")


def escape(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return re.sub(r'([+\-!(){}\[\]^"~*?:\\/|&])', r"\\\1", str(value))


def any_case(value: str) -> str:
    """A Lucene regular expression matching exactly this value in any case.

    String fields have no analyzer, so the query lists both cases of each letter.

    >>> any_case("p53 (a/b)")
    '[pP]53\\\\ \\\\([aA]\\\\/[bB]\\\\)'
    """
    parts = []
    for c in value:
        cases = "".join(x for x in dict.fromkeys((c, c.lower(), c.upper())) if len(x) == 1)
        parts.append(f"[{cases}]" if len(cases) > 1 else c if c.isalnum() else "\\" + c)
    return "".join(parts)


def field_name(name: str) -> str:
    return "record_id" if name == "id" else name


def filter_expression(f) -> str:
    field = field_name(f.field)
    if f.op == "exists":
        return f"{field}:[* TO *]"
    if f.op == "gte":
        return f"{field}:[{f.values[0]} TO *]"
    if f.op == "lte":
        return f"{field}:[* TO {f.values[0]}]"
    if f.op == "between":
        return f"{field}:[{f.values[0]} TO {f.values[1]}]"
    clause = f"{field}:(" + " OR ".join(f'"{escape(v)}"' for v in f.values) + ")"
    return f"(*:* AND -{clause})" if f.op == "not_in" else clause


# The longest string Lucene indexes, in UTF-8 bytes.
MAX_VALUE_BYTES = 32766


def check_lengths(catalog: Catalog) -> None:
    """Name records with a value Solr would refuse, part-way through a publish and with a bare HTTP 400."""
    found = []
    with duckdb.connect() as db:
        for collection, config in catalog.collections.items():
            path = str(catalog.path / f"{collection}.parquet")
            for name, spec in config["fields"].items():
                # Search text is split into words, which have no such limit.
                if spec["type"] != "string" or name == "search_text" or not spec["indexed"]:
                    continue
                value = f'unnest("{name}")' if spec["multivalued"] else f'"{name}"'
                rows = db.execute(
                    f"""SELECT id, strlen(value) FROM (SELECT id, {value} AS value FROM read_parquet(?))
                    WHERE strlen(value) > ?""",
                    [path, MAX_VALUE_BYTES],
                ).fetchall()
                found += [f"{collection} {i} {name} ({size:,} bytes)" for i, size in rows]
    if found:
        more = f" and {len(found) - 10} more" if len(found) > 10 else ""
        raise ValueError(
            f"Solr cannot index values over {MAX_VALUE_BYTES:,} bytes: {'; '.join(found[:10])}{more}"
        )


def names(collection: str, row: dict) -> list[str]:
    """The names and identifiers that a search can find by the start of a word."""
    found: list[str] = []
    for field in PREFIX_SOURCES.get(collection, DEFAULT_PREFIX_SOURCES):
        value = row.get(field)
        found += value if isinstance(value, list) else [value] if value else []
    return list(dict.fromkeys(found))


def publish(catalog: Catalog, url: str, batch_size: int = 1500) -> dict:
    core = "amigo3_" + catalog.build_id
    url = url.rstrip("/")
    with httpx.Client(timeout=120) as client:
        status = client.get(f"{url}/admin/cores", params={"action": "STATUS", "wt": "json"})
        status.raise_for_status()
        exists = core in status.json()["status"]
        receipt_path = catalog.path / "solr.json"
        if exists and receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if receipt["url"] == url:
                # A server follows the pointer, which may name a build published since.
                write_json(catalog.data / "published.json", receipt)
                print(f"Already published {core}")
                return receipt
        check_lengths(catalog)
        if not exists:
            response = client.get(
                f"{url}/admin/cores",
                params={
                    "action": "CREATE",
                    "name": core,
                    "instanceDir": core,
                    "configSet": "_default",
                    "wt": "json",
                },
            )
            response.raise_for_status()
        base = f"{url}/{core}"
        existing = {f["name"] for f in client.get(f"{base}/schema/fields").json()["fields"]}
        types = {t["name"]: t for t in client.get(f"{base}/schema/fieldtypes").json()["fieldTypes"]}
        for text_type in (TEXT_TYPE, PREFIX_TYPE):
            if types.get(text_type["name"]) != text_type:
                # A core left by an earlier version is refilled below, so its text type can be replaced.
                command = "replace-field-type" if text_type["name"] in types else "add-field-type"
                response = client.post(f"{base}/schema", json={command: text_type})
                response.raise_for_status()
        fields = {
            "collection": {"type": "string", "multivalued": False},
            "record_id": {"type": "string", "multivalued": False},
            "payload": {"type": "string", "multivalued": False},
        }
        for config in catalog.collections.values():
            for name, spec in config["fields"].items():
                if name != "id" and spec["indexed"]:
                    if name in fields and (spec["type"], spec["multivalued"]) != (
                        fields[name]["type"],
                        fields[name]["multivalued"],
                    ):
                        raise ValueError(f"Incompatible shared field {name}")
                    fields[name] = spec
        additions = []
        for name, spec in fields.items():
            if name in existing:
                continue
            field = {
                "name": name,
                "type": {"integer": "plong", "boolean": "boolean"}.get(spec["type"], "string"),
                "multiValued": spec["multivalued"],
                "stored": False,
                "indexed": True,
                "docValues": True,
            }
            if name == "payload":
                field.update(stored=True, indexed=False, docValues=False)
            if name == "search_text":
                field.update(type=TEXT_TYPE["name"], docValues=False)
            additions.append(field)
        if PREFIX_FIELD not in existing:
            additions.append(
                {
                    "name": PREFIX_FIELD,
                    "type": PREFIX_TYPE["name"],
                    "multiValued": True,
                    "stored": False,
                    "indexed": True,
                    "docValues": False,
                    "omitNorms": True,
                }
            )
        if additions:
            response = client.post(f"{base}/schema", json={"add-field": additions})
            response.raise_for_status()
            if response.json().get("errors"):
                raise ValueError(response.text)
        # Only this immutable build's dedicated core is modified. Failed publication
        # can be restarted; no live core or unrelated Solr data is touched.
        client.post(f"{base}/update", json={"delete": {"query": "*:*"}}).raise_for_status()
        counts, timings = {}, {}
        for collection in catalog.collections:
            began = time.monotonic()
            path = catalog.path / f"{collection}.parquet"
            if digest(path) != catalog.manifest["files"][path.name]:
                raise ValueError(f"Parquet checksum mismatch: {path.name}")
            count = 0
            indexed = {
                name for name, spec in catalog.collections[collection]["fields"].items() if spec["indexed"]
            }
            for batch in pq.ParquetFile(path).iter_batches(batch_size=batch_size):
                documents = []
                for row in batch.to_pylist():
                    document = {k: v for k, v in row.items() if v is not None and k != "id" and k in indexed}
                    document.update(
                        id=f"{collection}|{row['id']}",
                        record_id=row["id"],
                        collection=collection,
                        payload=json.dumps({k: v for k, v in row.items() if k != "search_text"}),
                    )
                    document[PREFIX_FIELD] = names(collection, row)
                    documents.append(document)
                for attempt in range(4):
                    try:
                        response = client.post(f"{base}/update", json=documents)
                        response.raise_for_status()
                        break
                    except (httpx.TransportError, httpx.HTTPStatusError):
                        if attempt == 3:
                            raise
                        time.sleep(2**attempt)
                count += len(documents)
            counts[collection] = count
            timings[collection] = round(time.monotonic() - began, 1)
            print(f"Indexed {collection}: {count:,} in {timings[collection]:,}s", flush=True)
        began = time.monotonic()
        client.post(f"{base}/update", json={"commit": {}}).raise_for_status()
        timings["commit"] = round(time.monotonic() - began, 1)
        for collection, expected in counts.items():
            response = client.get(f"{base}/select", params={"q": f"collection:{collection}", "rows": 0})
            response.raise_for_status()
            if response.json()["response"]["numFound"] != expected:
                raise ValueError(f"Solr count mismatch: {collection}")
    receipt = {"url": url, "core": core, "build_id": catalog.build_id, "counts": counts, "timings": timings}
    write_json(receipt_path, receipt)
    write_json(catalog.data / "published.json", receipt)
    return receipt


class SolrBackend:
    name = "solr"

    def __init__(self, catalog: Catalog, url: str):
        self.catalog = catalog
        self.base = url.rstrip("/") + "/amigo3_" + catalog.build_id
        # One client for the server's lifetime: a new one costs more than most queries.
        self.client = httpx.Client(timeout=60)
        self._text_fields: str | None = None

    def text_fields(self) -> str:
        """The fields a search looks in. A core published by an earlier version has no prefix field."""
        if self._text_fields is None:
            try:
                response = self.client.get(f"{self.base}/schema/fields/{PREFIX_FIELD}")
                if response.status_code != 404:
                    response.raise_for_status()
            except httpx.HTTPError as error:
                raise BackendUnavailable(f"Solr query failed: {error}") from error
            found = response.status_code != 404
            self._text_fields = f"search_text {PREFIX_FIELD}" if found else "search_text"
        return self._text_fields

    def _post(self, body: dict) -> dict:
        try:
            response = self.client.post(f"{self.base}/query", json=body)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, json.JSONDecodeError) as error:
            raise BackendUnavailable(f"Solr query failed: {error}") from error

    def query(self, query: Query) -> dict:
        self.catalog.validate(query)
        # A position is Solr's cursor mark and the number of records already served.
        position = decode_cursor(self.catalog.build_id, query) or ["*", 0]
        if (
            type(position) is not list
            or len(position) != 2
            or type(position[0]) is not str
            or type(position[1]) is not int
        ):
            raise RequestError("Invalid Solr cursor")
        cursor, served = position
        filters = [f'collection:"{query.collection}"']
        for index, f in enumerate(query.filters):
            filters.append(f"{{!tag=f{index}}}" + filter_expression(f))
        # Each token is a phrase: the analyzer splits "GO:0006281" into parts that must stay
        # adjacent, and a typed AND/OR/NOT is a word, not an operator.
        words = " AND ".join(f'"{escape(token)}"' for token in query.search.split())
        search = words or "*:*"
        # Every request for this query must find the same records.
        searching = {"defType": "edismax", "qf": self.text_fields() if words else "search_text"}
        facets = {}
        for index, (_, facet) in enumerate(query.facets.items()):
            exclusions = [f"f{i}" for i, f in enumerate(query.filters) if f.id in facet.exclude_filters]
            if facet.values is not None:
                facets[f"facet{index}"] = {
                    "type": "query",
                    "q": "*:*",
                    "domain": {"excludeTags": exclusions},
                    "facet": {
                        f"value{i}": {"type": "query", "q": f'{field_name(facet.field)}:"{escape(v)}"'}
                        for i, v in enumerate(dict.fromkeys(facet.values))
                    },
                }
                continue
            facets[f"facet{index}"] = {
                "type": "terms",
                "field": field_name(facet.field),
                "limit": facet.limit,
                "sort": "count desc",
                "numBuckets": True,
                "mincount": 1,
                "domain": {"excludeTags": exclusions},
            }
        for index, spec in enumerate(query.breakdowns.values()):
            for dimension, field in [("rows", spec.field), ("columns", spec.split_by)]:
                if field:
                    facets[f"breakdown{index}_{dimension}"] = {
                        "type": "terms",
                        "field": field_name(field),
                        "limit": spec.limit,
                        "sort": "count desc",
                        "mincount": 1,
                    }
        for index, spec in enumerate(query.histograms.values()):
            # Exact value distributions; binning is shared with the DuckDB engine.
            values = {"type": "terms", "field": spec.field, "limit": -1, "mincount": 1}
            if spec.y_field:
                values["facet"] = {"y": {"type": "terms", "field": spec.y_field, "limit": -1, "mincount": 1}}
            facets[f"histogram{index}"] = {
                "type": "query",
                "q": "*:*",
                "domain": {
                    "excludeTags": [
                        f"f{i}" for i, f in enumerate(query.filters) if f.id in spec.exclude_filters
                    ]
                },
                "facet": {"values": values},
            }
        ordering, sort_params = [], {}
        for index, clause in enumerate(resolve_sort(self.catalog.collections[query.collection], query)):
            field = field_name(clause.field)
            if isinstance(clause, WholeWords):
                sort_params["whole_words"] = f"search_text:({words})"
                ordering.append("if(query($whole_words),1,0) desc")
                continue
            if clause.value is not None:
                key = f"sort_match_{index}"
                sort_params[key] = (
                    f"{field}:/{any_case(clause.value)}/"
                    if isinstance(clause, SearchMatch)
                    else f'{field}:"{escape(clause.value)}"'
                )
                field = f"if(query(${key}),1,0)"
            ordering.append(f"{field} {clause.direction}")
        # Solr cursors require the actual uniqueKey, distinct from record_id.
        ordering.append("id asc")
        body = {
            "query": search,
            "filter": filters,
            "limit": query.page.size,
            "sort": ", ".join(ordering),
            "fields": ["payload"],
            "facet": facets,
            "params": {**searching, "cursorMark": cursor, **sort_params},
        }
        result = self._post(body)
        # First rank both dimensions globally; then count only their bounded
        # intersections. Per-row top terms would yield misleading heatmap zeros.
        dimensions, intersections = {}, {}
        for index, (key, spec) in enumerate(query.breakdowns.items()):
            rows, columns = (
                [
                    (b["val"], b["count"])
                    for b in result.get("facets", {})
                    .get(f"breakdown{index}_{dimension}", {})
                    .get("buckets", [])
                ]
                for dimension in ("rows", "columns")
            )
            dimensions[key] = (rows, columns)
            if rows and self.catalog.collections[query.collection]["fields"][spec.field]["multivalued"]:
                intersections[f"covered{index}"] = {
                    "type": "query",
                    "q": filter_expression(
                        Filter(id=spec.field, field=spec.field, values=[v for v, _ in rows])
                    ),
                }
            for ri, (row, _) in enumerate(rows):
                for ci, (column, _) in enumerate(columns):
                    clauses = [
                        filter_expression(Filter(id=field, field=field, values=[value]))
                        for field, value in [(spec.field, row), (spec.split_by, column)]
                    ]
                    intersections[f"cell{index}_{ri}_{ci}"] = {
                        "type": "query",
                        "q": " AND ".join(clauses),
                    }
        cell_counts = {}
        if intersections:
            counted = self._post(
                {
                    "query": search,
                    "filter": filters,
                    "limit": 0,
                    "facet": intersections,
                    "params": searching,
                }
            )
            cell_counts = counted.get("facets", {})
        breakdowns = {}
        for index, (key, spec) in enumerate(query.breakdowns.items()):
            rows, columns = dimensions[key]
            cells = {
                (row, column): cell_counts[f"cell{index}_{ri}_{ci}"]["count"]
                for ri, (row, _) in enumerate(rows)
                for ci, (column, _) in enumerate(columns)
            }
            breakdowns[key] = breakdown_result(
                spec,
                result["response"]["numFound"],
                rows,
                columns,
                cells,
                covered=cell_counts.get(f"covered{index}", {}).get("count"),
                multivalued=self.catalog.collections[query.collection]["fields"][spec.field]["multivalued"],
            )
        hits = [json.loads(doc["payload"]) for doc in result["response"]["docs"]]
        if query.select:
            hits = [{k: row.get(k) for k in query.select} for row in hits]
        returned_facets = {}
        for index, (key, facet) in enumerate(query.facets.items()):
            values = result.get("facets", {}).get(f"facet{index}", {})
            buckets = [{"value": b["val"], "count": b["count"]} for b in values.get("buckets", [])]
            if facet.values is not None:
                buckets = [
                    {"value": v, "count": values.get(f"value{i}", {}).get("count", 0)}
                    for i, v in enumerate(dict.fromkeys(facet.values))
                ]
            returned_facets[key] = {
                "field": facet.field,
                "buckets": buckets,
                "count_unit": "records",
                "exact": True,
                "truncated": values.get("numBuckets", 0) > len(buckets),
            }
        histograms = {}
        for index, (key, spec) in enumerate(query.histograms.items()):
            facet = result.get("facets", {}).get(f"histogram{index}", {})
            buckets = facet.get("values", {}).get("buckets", [])
            if spec.y_field:
                counts = {
                    (b["val"], y["val"]): y["count"]
                    for b in buckets
                    for y in b.get("y", {}).get("buckets", [])
                }
            else:
                counts = {b["val"]: b["count"] for b in buckets}
            histograms[key] = histogram_result(spec, facet.get("count", 0), counts)
        next_cursor = result["nextCursorMark"]
        return {
            "build_id": self.catalog.build_id,
            "collection": query.collection,
            "total": result["response"]["numFound"],
            "total_exact": True,
            "hits": hits,
            "facets": returned_facets,
            "breakdowns": breakdowns,
            "histograms": histograms,
            "next_cursor": encode_cursor(self.catalog.build_id, query, [next_cursor, served + len(hits)])
            if hits and served + len(hits) < result["response"]["numFound"]
            else None,
        }
