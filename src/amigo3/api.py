"""Generic collection, query, resolution, and provenance endpoints."""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urlencode

import duckdb
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi import Query as Param
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, ValidationError

from amigo3 import help as help_docs
from amigo3.auth import AuthConfig, attach_auth
from amigo3.boolean import module_boolean
from amigo3.catalog import PRESENTATION, Catalog
from amigo3.cell_types import cell_type_detail
from amigo3.chat import attach_chat
from amigo3.chemicals import chebi_record, chemical_detail
from amigo3.db import has_table, held_open, open_build
from amigo3.details import gene_related, resource_detail, term_detail
from amigo3.duck import DuckBackend
from amigo3.enrichment import ASPECTS, EVIDENCE, EXCLUSIONS, METHODS, TARGETS, EnrichmentRequest, enrich
from amigo3.errors import BackendUnavailable, RequestError
from amigo3.evolution import PANTHER_FAMILY_URL, family_tree, gene_evolution, panther_family_url, panther_node
from amigo3.fba import module_fba
from amigo3.gene import gene_detail, review_documents
from amigo3.gene_network import gene_network
from amigo3.genesets import GenesetClient
from amigo3.genesets import geneset as geneset_detail
from amigo3.genesets import options as geneset_options
from amigo3.genesets import search as geneset_search
from amigo3.go_rules import go_rule_detail
from amigo3.interpretation import gene_annotations, gene_reviews, themes
from amigo3.landscape import OVERLAYS, landscape
from amigo3.megamodels import ConnectionRequest, MegamodelRequest, NetworkRequest, model_index, network
from amigo3.network_enrichment import NetworkEdgesRequest
from amigo3.network_enrichment import edge_details as network_edge_details
from amigo3.network_enrichment import options as network_enrichment_options
from amigo3.ontology_graph import ontology_graph
from amigo3.parse import identifier_variants
from amigo3.patterns import pattern_catalog
from amigo3.predictions import FACETS, STATUSES, claim_rows, export_tsv, list_sets
from amigo3.profiles import Profiles, present_collection, present_collections
from amigo3.projects import project_detail
from amigo3.queries import VIEW_PARAMS, QueryStore, ResultCache, enrichment_params_from_url
from amigo3.query import Collection, Filter, Query
from amigo3.reactions import reaction_context, reaction_details, reaction_neighbors
from amigo3.references import reference_detail
from amigo3.reports import report_detail
from amigo3.rules import rule_detail
from amigo3.satisfiability import SatisfiabilityRequest, module_satisfiability, satisfiability_options
from amigo3.sequence_jobs import JobRunner, default_runner
from amigo3.sequences import (
    INTERPRO,
    MAX_LENGTH,
    MAX_RESIDUES,
    MAX_SEQUENCES,
    UNIPROT,
    LookupCache,
    SequenceServices,
    annotate,
    terms_tsv,
)
from amigo3.solr import SolrBackend
from amigo3.spatial import SpatialLayoutRequest, bounded_layout
from amigo3.spatial_ontology import SpatialOntologyRequest, location_graph
from amigo3.twins import TwinMiddleware, static_page
from amigo3.web_assets import BrowserFiles

LOG = logging.getLogger(__name__)


class QueryBody(BaseModel):
    kind: Literal["enrichment", "sequences"] = "enrichment"
    params: dict


class ReviewRequest(BaseModel):
    annotation_ids: list[str] = Field(min_length=1, max_length=100)
    view: str | None = None


def validated(model: type[BaseModel], values: dict) -> BaseModel:
    """``values`` as the model, reporting what is wrong with them to the caller."""
    try:
        return model.model_validate(values)
    except ValidationError as error:
        raise RequestError(str(error)) from None


def create_app(
    data: Path = Path("data"),
    backend: str = "solr",
    solr_url: str = "http://127.0.0.1:8987/solr",
    chat_command: list[str] | None = None,
    # None reads GitHub login settings from the environment; False serves without login.
    auth_config: AuthConfig | None | Literal[False] = None,
    genesets: GenesetClient | None = None,
    profile: str | None = None,
    build_id: str | None = None,
    state_dir: Path | None = None,
    # Remote exact-match lookups for sequence annotation; tests pass a mock transport.
    sequence_services: SequenceServices | None = None,
    # InterProScan and BLAST jobs; by default configured from AMIGO3_SEQUENCE_BACKEND, AMIGO3_EBI_EMAIL and AMIGO3_INTERPROSCAN.
    sequence_runner: JobRunner | None = None,
    # False for the in-process app agent tools read from: it serves data, never chat.
    hosted_chat: bool = True,
):
    if build_id is None and backend == "solr" and (data / "published.json").exists():
        build_id = json.loads((data / "published.json").read_text())["build_id"]
    catalog = Catalog(data, build_id)
    engine = SolrBackend(catalog, solr_url) if backend == "solr" else DuckBackend(catalog)
    app = FastAPI(
        title="AmiGO 3 collection API",
        version="0.1.0",
        description="Generic search and faceting over immutable biological data collections. All requests use a pinned build.",
    )
    attach_auth(app, AuthConfig.from_env() if auth_config is None else auth_config or None)
    # Outermost: a page's JSON twin is routed (and access-checked) as its API path.
    app.add_middleware(TwinMiddleware)
    # Short query IDs outlive releases: the store lives outside the (read-only) build data.
    state_dir = state_dir or Path(os.environ.get("AMIGO3_STATE_DIR") or data / "state")
    query_store = QueryStore(state_dir / "queries.sqlite")
    result_cache = ResultCache()
    app.state.queries = query_store
    sequence_services = sequence_services or SequenceServices()
    sequence_cache = LookupCache(state_dir / "sequence-lookups.sqlite")
    sequence_runner = sequence_runner or default_runner(state_dir)
    app.state.sequence_runner = sequence_runner
    previous_lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(app):
        # The runner thread submits and polls jobs while the server runs.
        sequence_runner.start()
        async with previous_lifespan(app) as state:
            try:
                with held_open(catalog.path):
                    yield state
            finally:
                sequence_runner.stop()

    app.router.lifespan_context = lifespan
    profiles = Profiles.from_env(profile)
    browser_files = BrowserFiles()
    app.state.catalog = catalog
    app.state.engine = engine
    app.state.profiles = profiles

    @app.get("/api/profile")
    def view_profile(request: Request):
        """This request's view profile: what it shows and hides, and the presets to choose from."""
        return JSONResponse(
            profiles.describe(profiles.resolve(request)), headers={"Cache-Control": "no-store"}
        )

    @app.get("/profile.js", include_in_schema=False)
    def profile_script(request: Request):
        """profile.js, preceded by this request's view so pages can read it synchronously."""
        view = json.dumps(profiles.describe(profiles.resolve(request))).replace("<", "\\u003c")
        script = (browser_files.root / "profile.js").read_text()
        return Response(
            f"const AMIGO_PROFILE = {view};\n{script}",
            media_type="text/javascript",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/spatial/ontology")
    def spatial_ontology(request: SpatialOntologyRequest):
        if request.view and request.view != catalog.build_id:
            raise RequestError("Requested view is not this server's pinned build")
        return location_graph(
            catalog.path / "integration.duckdb", request.locations, catalog.build_id, request.taxon
        )

    @app.post("/api/spatial/layout")
    def spatial_layout(request: SpatialLayoutRequest):
        """Solve drawing positions for fixed scene assignments; no model is modified."""
        return bounded_layout(request)

    prediction_sets = {s["id"]: s for s in list_sets(catalog.path)}

    def prediction_set(identifier, view):
        catalog.check_view(view)
        if identifier not in prediction_sets:
            raise HTTPException(404, "External set is not available in this build")
        return prediction_sets[identifier]

    @app.get("/api/predictions")
    def predictions():
        return {
            "build_id": catalog.build_id,
            "sets": list(prediction_sets.values()),
            "statuses": STATUSES,
            "facet_labels": FACETS,
        }

    @app.get("/api/predictions/{identifier}/claims")
    def prediction_claims(
        identifier: str,
        view: str | None = None,
        status: str = "",
        aspect: str = "",
        q: str = Param("", max_length=200),
        mapping_status: str = Param("", max_length=300),
        model_type: str = Param("", max_length=300),
        evidence_code: str = Param("", max_length=300),
        gene: str = Param("", max_length=200),
        offset: int = Param(0, ge=0),
        size: int = Param(50, ge=1, le=200),
    ):
        prediction_set(identifier, view)
        return {
            "build_id": catalog.build_id,
            "set_id": identifier,
            **claim_rows(
                catalog.path,
                identifier,
                status,
                aspect,
                q,
                offset,
                size,
                mapping_status=mapping_status,
                model_type=model_type,
                evidence_code=evidence_code,
                gene=gene,
            ),
        }

    @app.get("/api/predictions/{identifier}/export")
    def prediction_export(
        identifier: str,
        view: str | None = None,
        status: str = "",
        aspect: str = "",
        q: str = Param("", max_length=200),
        mapping_status: str = Param("", max_length=300),
        model_type: str = Param("", max_length=300),
        evidence_code: str = Param("", max_length=300),
        gene: str = Param("", max_length=200),
        format: Literal["tsv", "json"] = "tsv",
    ):
        source = prediction_set(identifier, view)
        if format == "json":
            return JSONResponse(
                {"build_id": catalog.build_id, **source},
                headers={
                    "Content-Disposition": f'attachment; filename="{identifier}-{catalog.build_id}.json"'
                },
            )
        filters = {
            "status": status,
            "aspect": aspect,
            "q": q,
            "mapping_status": mapping_status,
            "model_type": model_type,
            "evidence_code": evidence_code,
            "gene": gene,
        }
        result = claim_rows(catalog.path, identifier, size=None, include_facets=False, **filters)
        return Response(
            export_tsv(result["rows"], catalog.build_id, identifier, filters),
            media_type="text/tab-separated-values",
            headers={"Content-Disposition": f'attachment; filename="{identifier}-{catalog.build_id}.tsv"'},
        )

    @app.get("/api/predictions/{identifier}/sources/{kind}")
    def prediction_source(identifier: str, kind: str, view: str | None = None):
        source = prediction_set(identifier, view)
        if kind not in source["files"]:
            raise HTTPException(404, "Source artifact not found")
        path = catalog.path / source["files"][kind]["path"]
        return FileResponse(path, filename=path.name)

    # Match per-set routes before the catch-all gene identifier path.
    @app.get("/api/predictions/gene/{identifier:path}")
    def gene_predictions(
        identifier: str,
        view: str | None = None,
        status: str = "",
        offset: int = Param(0, ge=0),
        size: int = Param(50, ge=1, le=200),
    ):
        catalog.check_view(view)
        record("genes", identifier)
        return {
            "build_id": catalog.build_id,
            "gene_id": identifier,
            "statuses": STATUSES,
            "sets": [{"id": s["id"], "label": s["label"]} for s in prediction_sets.values()],
            **claim_rows(catalog.path, None, status=status, gene=identifier, offset=offset, size=size),
        }

    @app.get("/predictions", include_in_schema=False)
    def predictions_page(request: Request):
        return browser_files.page(browser_files.root / "predictions.html", request)

    @app.exception_handler(RequestError)
    async def invalid_request(request, error):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(UnicodeEncodeError)
    async def unencodable_text(request, error):
        # JSON can carry half of a surrogate pair, which neither engine nor a hash accepts.
        return JSONResponse(
            status_code=422, content={"detail": "The request contains text that is not valid Unicode"}
        )

    @app.exception_handler(Exception)
    async def internal_error(request, error):
        # Starlette raises the error again after this response, so the server logs its traceback.
        return JSONResponse(
            status_code=500, content={"detail": "Internal error; the server log has the details."}
        )

    @app.exception_handler(httpx.HTTPError)
    async def upstream_error(request, error):
        LOG.error("Upstream request failed for %s", request.url.path, exc_info=error)
        return JSONResponse(status_code=502, content={"detail": "An external service did not answer."})

    @app.exception_handler(BackendUnavailable)
    async def backend_error(request, error):
        LOG.error("Search backend failed for %s", request.url.path, exc_info=error)
        return JSONResponse(
            status_code=503,
            content={"detail": "Search backend unavailable. Check the Solr process and published build."},
        )

    @app.get("/api/health")
    def health():
        engine.query(Query(collection="terms", select=["id"]))
        return {"status": "ok", "backend": engine.name, "build_id": catalog.build_id}

    presented = {}  # One per distinct view; there are few, as ids are canonical.

    @app.get("/api/collections")
    def collections(request: Request):
        view = profiles.resolve(request)
        if view.id not in presented:
            presented[view.id] = present_collections(catalog.collections, view)
        return {
            "build_id": catalog.build_id,
            "backend": engine.name,
            "profile": {"id": view.id, "label": view.label},
            "collections": presented[view.id],
            "capabilities": {
                "facets": "terms",
                "facet_exclusions": True,
                "counts": "exact records",
                "pagination": "build-pinned cursor",
                "read_only": True,
            },
        }

    @app.post("/api/query")
    def query(request: Query):
        return engine.query(request)

    @app.get("/api/search")
    def search(
        collection: Collection = "genes",
        q: str = "",
        filters: str = "[]",
        sort: str = "recommended",
        obsolete: Literal["include"] | None = None,
        size: int = Param(25, ge=1, le=100),
        cursor: str | None = None,
    ):
        """The search page's results for its URL parameters (the twin of /?collection=...&q=...).

        As on the page, results are in the recommended order unless ``sort`` names another,
        and obsolete terms are left out unless ``obsolete=include`` or a filter on ``obsolete``.
        """
        try:
            chosen = json.loads(filters)
        except json.JSONDecodeError:
            raise HTTPException(422, "filters must be a JSON list") from None
        if not isinstance(chosen, list) or not all(isinstance(f, dict) for f in chosen):
            raise HTTPException(422, "filters must be a JSON list")
        if (
            collection == "terms"
            and obsolete != "include"
            and all(f.get("field") != "obsolete" for f in chosen)
        ):
            chosen.append({"id": "obsolete", "field": "obsolete", "op": "in", "values": [False]})
        body = {
            "collection": collection,
            "search": q,
            "filters": chosen,
            "sort": sort,
            "page": {"size": size, "cursor": cursor},
        }
        return engine.query(validated(Query, body))

    @app.get("/api/resolve")
    def resolve(identifier: str):
        candidates = identifier_variants(identifier)
        if ":" not in identifier:
            candidates.extend(["UniProtKB:" + identifier, "PomBase:" + identifier, "WB:" + identifier])
        return engine.query(
            Query(
                collection="genes", filters=[Filter(id="identifier", field="identifiers", values=candidates)]
            )
        )

    @app.get("/api/records/{collection}/{identifier:path}")
    def record(collection: Collection, identifier: str):
        if not identifier:
            raise HTTPException(404, "Record not found in this build")
        response = engine.query(
            Query(collection=collection, filters=[Filter(id="id", field="id", values=[identifier])])
        )
        if not response["hits"]:
            raise HTTPException(404, "Record not found in this build")
        return {"build_id": catalog.build_id, "record": response["hits"][0]}

    @app.post("/api/annotation-reviews")
    def annotation_reviews(request: ReviewRequest):
        catalog.check_view(request.view)
        with open_build(catalog.path) as db:
            if not has_table(db, "annotation_review_links"):
                raise HTTPException(409, "Rebuild to index annotation review assessments")
            rows = db.execute(
                """SELECT l.annotation_id, e.id, e.path, e.sha256, e.subject_id, e.entry_json
                FROM annotation_review_links l JOIN annotation_review_entries e ON e.id=l.review_entry_id
                WHERE l.annotation_id IN (SELECT unnest(?::VARCHAR[])) ORDER BY l.annotation_id, e.id""",
                [request.annotation_ids],
            ).fetchall()
        assessments = {identifier: [] for identifier in request.annotation_ids}
        for annotation_id, identifier, path, checksum, subject, raw in rows:
            assessments[annotation_id].append(
                {
                    "id": identifier,
                    "path": path,
                    "sha256": checksum,
                    "subject_id": subject,
                    "entry": json.loads(raw),
                }
            )
        return {"build_id": catalog.build_id, "assessments": assessments}

    @app.get("/api/genes/{identifier:path}")
    def gene(identifier: str, request: Request, include: Literal["review_documents"] | None = None):
        """``include=review_documents`` adds the review documents even in a view without
        reviews, for a link into a panel built from them (e.g. Questions & experiments)."""
        view = profiles.resolve(request)
        result = record("genes", identifier)
        ann_col = copy.deepcopy(catalog.collections["annotations"])
        if "is_redundant" not in ann_col["fields"]:
            ann_col["fields"]["is_redundant"] = {
                "type": "boolean",
                "multivalued": False,
                "label": ann_col.get("field_labels", {}).get("is_redundant", "Redundant (broader term)"),
                "facetable": True,
            }
            if "is_redundant" not in ann_col["facets"]:
                ann_col["facets"].append("is_redundant")
            for group in ann_col.get("facet_groups", []):
                if group.get("id") == "annotation" and "is_redundant" not in group["fields"]:
                    group["fields"].append("is_redundant")
        detail = gene_detail(catalog.path, result["record"], include_reviews=view.on("reviews"))
        # Rows keep their shape; hidden fields read as unset, as for a gene without a review.
        view.blank(detail["record"])
        for annotation in detail["annotations"]:
            view.blank(annotation)
        if include == "review_documents" and not view.on("reviews"):
            # Documents only: annotations stay unmatched, so the rest of the page is unchanged.
            detail["reviews"] = review_documents(catalog.path, result["record"]["id"])
        return {
            "build_id": catalog.build_id,
            "annotation_collection": present_collection("annotations", ann_col, view),
            **detail,
            "related": gene_related(catalog.path, identifier),
        }

    @app.get("/genes/{identifier:path}", include_in_schema=False)
    def gene_page(identifier: str, request: Request):
        return browser_files.page(browser_files.root / "gene.html", request)

    @app.get("/api/evolution/genes/{identifier:path}")
    def gene_evolution_detail(identifier: str):
        """PANTHER family, relatives and an annotation comparison with loaded orthologs."""
        result = record("genes", identifier)
        return {"build_id": catalog.build_id, **gene_evolution(catalog.path, result["record"])}

    @app.get("/api/evolution/families/{identifier:path}")
    def family_tree_detail(identifier: str):
        """A PANTHER tree pruned to loaded species, with IBA gain/loss nodes and an annotation grid."""
        tree = family_tree(catalog.path, identifier)
        if tree is None:
            raise HTTPException(404, "No PANTHER tree for this family in this build")
        return {"build_id": catalog.build_id, **tree}

    @app.get("/api/evolution/nodes/{identifier}")
    def panther_node_detail(identifier: str):
        node = panther_node(catalog.path, identifier)
        if node is None:
            raise HTTPException(404, "PANTHER node not in this build's trees")
        return {"build_id": catalog.build_id, **node}

    @app.get("/panther/{identifier}", include_in_schema=False)
    def panther_link(identifier: str):
        """Resolve a PANTHER family or node ID to the local family tree, else to PANTHER."""
        local = identifier.removeprefix("PANTHER:")
        if re.fullmatch(r"PTN\d+", local):
            node = panther_node(catalog.path, local)
            if node is None:
                return RedirectResponse("/?collection=families&q=" + quote("PANTHER:" + local))
            if node["family_record"]:
                return RedirectResponse(
                    f"/families/{quote(node['family_id'], safe=':')}?node={node['ptn']}#tree"
                )
            return RedirectResponse(node["panther_url"])
        if match := re.fullmatch(r"(PTHR\d+)(:SF\d+)?", local):
            family = match[1]
            return RedirectResponse(panther_family_url(catalog.path, family) or PANTHER_FAMILY_URL + family)
        raise HTTPException(404, "Not a PANTHER family or node identifier")

    @app.get("/api/megamodels")
    def megamodel_options():
        return {"build_id": catalog.build_id, **model_index(catalog.path).options()}

    @app.post("/api/megamodels")
    def megamodel(request: MegamodelRequest):
        catalog.check_view(request.view)
        return {"build_id": catalog.build_id, **model_index(catalog.path).explore(request)}

    @app.get("/megamodels", include_in_schema=False)
    def megamodel_page(request: Request):
        return browser_files.page(browser_files.root / "megamodels.html", request)

    @app.post("/api/megamodels/network")
    def model_network(request: NetworkRequest):
        catalog.check_view(request.view)
        return {"build_id": catalog.build_id, **network(model_index(catalog.path), engine, request)}

    @app.post("/api/megamodels/connection")
    def model_connection(request: ConnectionRequest):
        catalog.check_view(request.view)
        return {"build_id": catalog.build_id, **model_index(catalog.path).connection(request)}

    def build_landscape():
        found = landscape(catalog.path)
        if found is None:
            raise HTTPException(404, "This build has no landscape; run `amigo3 landscape`")
        return found

    def gzipped(body: bytes):
        return Response(
            body,
            media_type="application/json",
            headers={"Content-Encoding": "gzip", "Cache-Control": "private, max-age=86400"},
        )

    @app.get("/api/landscape")
    def landscape_summary(
        request: Request,
        projection: Literal["all", "F", "P", "C"] = "all",
        species: str = "",
        term: str | None = None,
        terms: str | None = None,
        limit: Annotated[int, Param(ge=1, le=100)] = 15,
        view: str | None = None,
    ):
        """Coverage of the GO term landscape: clusters, the largest GO-CAM gaps, a term's place."""
        catalog.check_view(view)
        found = build_landscape()
        shown = profiles.resolve(request)
        selection = [t.strip() for t in (terms or "").split(",") if t.strip()]
        result = found.describe(projection, species, term, selection[:5000], limit)
        overlays = [o for o in OVERLAYS if "feature" not in o or shown.shows("fields", o["feature"])]
        hidden = {o["id"] for o in OVERLAYS} - {o["id"] for o in overlays}
        if hidden:
            for row in [result.get("focus") or {}, *(result.get("focus") or {}).get("neighbors", [])]:
                for key in hidden & {"reviews", "reviews_closure", "projects"}:
                    row.pop(key, None)
        return {
            "build_id": catalog.build_id,
            "overlays": overlays,
            "page": "/landscape",
            **result,
        }

    @app.get("/api/landscape/points", include_in_schema=False)
    def landscape_points(view: str | None = None):
        catalog.check_view(view)
        return gzipped(build_landscape().points_payload())

    @app.get("/api/landscape/overlay", include_in_schema=False)
    def landscape_overlay(species: str = "", view: str | None = None):
        catalog.check_view(view)
        return gzipped(build_landscape().overlay_payload(species))

    @app.get("/landscape", include_in_schema=False)
    def landscape_page(request: Request):
        return browser_files.page(browser_files.root / "landscape.html", request)

    @app.get("/api/gene-network")
    def projected_gene_network(taxon: str | None = None, summary: bool = False, view: str | None = None):
        catalog.check_view(view)
        return {"build_id": catalog.build_id, **gene_network(catalog.path).result(taxon, summary)}

    @app.get("/api/enrichment")
    def enrichment_options():
        with open_build(catalog.path) as db:
            species = db.execute(
                "SELECT species, count(DISTINCT gene_id) FROM annotations GROUP BY species ORDER BY species"
            ).fetchall()
            in_models = {}
            if has_table(db, "gocams"):
                in_models = dict(
                    db.execute(
                        """SELECT g.species, count(DISTINCT g.id) FROM (SELECT unnest(gene_ids) AS id FROM gocams) m
                        JOIN genes g USING (id) GROUP BY g.species"""
                    ).fetchall()
                )
        return {
            "build_id": catalog.build_id,
            "species": [
                {"value": s, "annotated_genes": n, "gocam_genes": in_models.get(s, 0)} for s, n in species
            ],
            "targets": TARGETS,
            "methods": METHODS,
            "aspects": ASPECTS,
            "evidence": EVIDENCE,
            "exclusions": EXCLUSIONS,
        }

    @app.post("/api/enrichment")
    def enrichment(request: EnrichmentRequest):
        catalog.check_view(request.view)
        return enrich(catalog.path, request, catalog.build_id)

    @app.get("/api/enrichment/network")
    def network_options():
        return {"build_id": catalog.build_id, **network_enrichment_options(catalog.path)}

    @app.post("/api/enrichment/network/edges")
    def enrichment_edges(request: NetworkEdgesRequest):
        catalog.check_view(request.view)
        return network_edge_details(catalog.path, request, catalog.build_id)

    genesets = genesets or GenesetClient()

    def external(call):
        try:
            return call()
        except KeyError:  # Before LookupError, its base class.
            raise HTTPException(404, "Gene set not found") from None
        except LookupError as error:
            raise HTTPException(503, str(error)) from None
        except httpx.HTTPError:
            raise HTTPException(502, "MyGeneset is unavailable; bundled examples remain usable") from None

    @app.get("/api/genesets")
    def geneset_list(species: str):
        return {"build_id": catalog.build_id, **geneset_options(catalog.path, species, genesets)}

    @app.get("/api/genesets/search")
    def geneset_find(
        species: str,
        q: str = Param(min_length=2, max_length=200),
        collection: Literal[
            "signatures", "regulatory", "chemicals", "disease", "pathways", "all"
        ] = "signatures",
        size: int = Param(20, ge=1, le=50),
    ):
        return external(lambda: geneset_search(catalog.path, species, q, genesets, collection, size))

    @app.get("/api/genesets/{identifier:path}")
    def geneset_get(identifier: str, species: str):
        return {
            "build_id": catalog.build_id,
            **external(lambda: geneset_detail(catalog.path, species, identifier, genesets)),
        }

    def client_address(request: Request) -> str:
        return request.client.host if request.client else ""

    def stored(identifier: str) -> dict:
        record = query_store.get(identifier)
        if record is None:
            raise HTTPException(404, "Unknown query ID; run the query again to get a new link")
        return {**record, "build_id": catalog.build_id}

    def put_query(kind: str, params: dict, request: Request) -> dict:
        try:
            return {
                **query_store.put(kind, params, catalog.build_id, client_address(request)),
                "build_id": catalog.build_id,
            }
        except PermissionError as error:
            raise HTTPException(429, str(error)) from None
        except ValidationError as error:
            raise RequestError(str(error)) from None

    def query_result(record: dict, requester: str = "", max_results: int = 2000) -> dict:
        if record["kind"] == "sequences":
            sequences = record["params"]["sequences"]
            return {
                "query": record,
                "build_id": catalog.build_id,
                **annotate(
                    catalog.path,
                    sequences,
                    sequence_services,
                    sequence_cache,
                    sequence_runner,
                    record["params"].get("blast", False),
                    requester,
                ),
            }
        request = validated(EnrichmentRequest, record["params"])
        request = request.model_copy(update={"max_results": max_results})
        key = (record["id"], catalog.build_id, max_results)
        return {
            "query": record,
            **result_cache.get(key, lambda: enrich(catalog.path, request, catalog.build_id)),
        }

    @app.post("/api/queries")
    def create_query(body: QueryBody, request: Request):
        """Store a query and return its short, shareable ID (a hash of the normalized parameters)."""
        return put_query(body.kind, body.params, request)

    @app.get("/api/queries/{identifier}")
    def get_query(identifier: str):
        """A stored query's parameters, the build it was first run on, and the build serving it now."""
        return stored(identifier)

    @app.get("/api/queries/{identifier}/result")
    def get_query_result(identifier: str, request: Request):
        """The query computed on the current build (the twin of /enrichment/q/{id})."""
        return query_result(stored(identifier), client_address(request))

    @app.get("/api/queries/{identifier}/terms.tsv")
    def get_query_terms_tsv(identifier: str, request: Request):
        """A sequence run's predicted terms, one row per term per sequence, with evidence and confidence."""
        record = stored(identifier)
        if record["kind"] != "sequences":
            raise HTTPException(422, "Terms TSV is for sequence runs")
        return Response(
            terms_tsv(query_result(record, client_address(request))),
            media_type="text/tab-separated-values",
            headers={"Content-Disposition": f'attachment; filename="sequence-annotation-{identifier}.tsv"'},
        )

    @app.get("/api/queries/{identifier}/themes")
    def get_query_themes(
        identifier: str, threshold: float = Param(0.05, gt=0, le=1), terms: str = Param("", max_length=2000)
    ):
        """Passing terms grouped into themes with driver genes, unexplained study genes and flags;
        ``terms`` (comma-separated IDs) also reports those terms' rank, statistics and theme."""
        record = stored(identifier)
        if record["kind"] != "enrichment":
            raise HTTPException(422, "Themes are computed for enrichment queries only")
        # Every term: a digest of the capped list would omit some.
        result = query_result(record, max_results=sys.maxsize)
        digest = themes(result, threshold, [t for t in re.split(r"[,\s]+", terms) if t][:50])
        unexplained = dict(
            zip(digest["unexplained_study_gene_ids"], digest["unexplained_study_genes"], strict=True)
        )
        aspect = result["parameters"].get("aspect", "P") if result["parameters"]["target"] == "go" else "P"
        return {
            "query": result["query"],
            "parameters": {k: v for k, v in result["parameters"].items() if k != "max_results"},
            "counts": result["counts"],
            **digest,
            # What the build says these genes do, most specific terms first.
            "unexplained_gene_annotations": gene_annotations(catalog.path, unexplained, aspect),
        }

    @app.get("/api/enrichment/link")
    def enrichment_link(request: Request):
        """The twin of a long /enrichment?genes=... link: stores the query and computes it."""
        params = enrichment_params_from_url(dict(request.query_params))
        if params is None:
            raise HTTPException(422, "This link only prefills the form (run=0 or no genes)")
        return query_result(put_query("enrichment", params, request))

    @app.get("/api/gene-reviews")
    def gene_review_summaries(genes: str, species: str | None = None):
        """AI gene review summaries: core functions, annotation actions and proposed new terms."""
        return {
            "build_id": catalog.build_id,
            **gene_reviews(catalog.path, [g for g in re.split(r"[,\s]+", genes) if g], species),
        }

    @app.get("/api/static-page/{path:path}")
    def static_page_text(path: str):
        found = static_page(browser_files.root, "/" + path)
        if found is None:
            raise HTTPException(404, "No such page")
        return found

    @app.get("/enrichment", include_in_schema=False)
    def enrichment_page(request: Request):
        params = enrichment_params_from_url(dict(request.query_params))
        if params is not None:
            # A long link runs as its short, shareable form; display settings stay in the URL.
            try:
                record = query_store.put("enrichment", params, catalog.build_id, client_address(request))
            except (RequestError, ValidationError, PermissionError):
                # Invalid or rate limited: the page runs the long link and reports any error itself.
                return browser_files.page(browser_files.root / "enrichment.html", request)
            view = [(k, v) for k, v in request.query_params.items() if k in VIEW_PARAMS]
            return RedirectResponse(record["url"] + ("?" + urlencode(view) if view else ""), 303)
        return browser_files.page(browser_files.root / "enrichment.html", request)

    @app.get("/enrichment/q/{identifier}", include_in_schema=False)
    def enrichment_query_page(identifier: str, request: Request):
        return browser_files.page(browser_files.root / "enrichment.html", request)

    @app.get("/api/sequences")
    def sequence_form():
        """What the sequence annotation form accepts, and what a run looks up (the twin of /sequences)."""
        return {
            "build_id": catalog.build_id,
            "limits": {
                "sequences": MAX_SEQUENCES,
                "residues_per_sequence": MAX_LENGTH,
                "residues_per_run": MAX_RESIDUES,
            },
            "available": {
                m: {"available": r is None, "reason": r} for m, r in sequence_runner.available().items()
            },
            "search_where": sequence_runner.settings.where,
            # How often a page re-reads a run while searches are pending.
            "poll_seconds": max(0.5, min(10.0, sequence_runner.poll_seconds)),
            "methods": [
                {
                    "id": "exact",
                    "label": "Exact match",
                    "description": "Identical UniProtKB entries, found by sequence checksum in UniParc.",
                },
                {
                    "id": "pango",
                    "label": "PAN-GO",
                    "description": "GO terms PANTHER assigns to sequences in the matched subfamily (PAINT node file).",
                },
                {
                    "id": "interpro2go",
                    "label": "InterPro2GO",
                    "description": "GO terms mapped to the protein's InterPro entries.",
                },
                {
                    "id": "interproscan",
                    "label": "InterProScan",
                    "description": "For a sequence not in UniProtKB: PANTHER family, subfamily and TreeGrafter graft node, and InterPro entries (EMBL-EBI, or a local install).",
                },
                {
                    "id": "blast",
                    "label": "Nearest Swiss-Prot proteins",
                    "description": "Optional BLAST of sequences not in UniProtKB against Swiss-Prot at EMBL-EBI.",
                },
            ],
            "services": [UNIPROT, INTERPRO],
        }

    @app.get("/sequences", include_in_schema=False)
    @app.get("/sequences/q/{identifier}", include_in_schema=False)
    def sequences_page(request: Request, identifier: str = ""):
        return browser_files.page(browser_files.root / "sequences.html", request)

    @app.get("/help/network-enrichment", include_in_schema=False)
    def network_enrichment_help(request: Request):
        return browser_files.page(browser_files.root / "network-enrichment-help.html", request)

    @app.get("/api/help")
    def help_index():
        """The docs index (docs/README.md) rendered as HTML, with every help page."""
        return {**help_docs.page(""), "pages": help_docs.pages()}

    @app.get("/api/help/{slug}")
    def help_document(slug: str):
        """One repository doc rendered as HTML: `readme` or a docs/ file name without `.md`."""
        result = help_docs.page(slug)
        if result is None:
            raise HTTPException(404, "No such help page")
        return result

    exemplar_cache = {}

    @app.get("/api/exemplars")
    def exemplars():
        """Featured records, searches and views from docs/exemplars.yaml, checked against this build."""
        # Resolving runs a query per collection and per featured search: once per file version.
        path = help_docs.EXEMPLARS
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key not in exemplar_cache:
            exemplar_cache.clear()
            exemplar_cache[key] = help_docs.exemplars_payload(catalog, engine, PRESENTATION, path)
        return exemplar_cache[key]

    @app.get("/help", include_in_schema=False)
    @app.get("/help/", include_in_schema=False)
    @app.get("/help/{slug}", include_in_schema=False)
    def help_page(request: Request, slug: str = ""):
        return browser_files.page(browser_files.root / "help.html", request)

    @app.get("/help/assets/{path:path}", include_in_schema=False)
    def help_asset(path: str):
        found = help_docs.asset(path)
        if found is None:
            raise HTTPException(404, "No such help file")
        file, media_type = found
        return FileResponse(
            file,
            media_type=media_type,
            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"},
        )

    @app.get("/api/ontology/{identifier:path}")
    def ontology(identifier: str, view: str | None = None):
        catalog.check_view(view)
        with open_build(catalog.path) as db:
            records = (
                db.execute(
                    "SELECT id, isa_partof_closure FROM terms WHERE id=? OR list_contains(alt_ids, ?) ORDER BY id",
                    [identifier, identifier],
                )
                .to_arrow_table()
                .to_pylist()
            )
            if not records:
                raise HTTPException(404, "Unknown ontology term")
            return {"build_id": catalog.build_id, **ontology_graph(db, records[0])}

    @app.get("/api/terms/{identifier:path}")
    def term(identifier: str):
        if not identifier:
            raise HTTPException(404, "Term not found in this build")
        found = engine.query(
            Query(collection="terms", filters=[Filter(id="term", field="id", values=[identifier])])
        )
        if not found["hits"]:
            found = engine.query(
                Query(
                    collection="terms", filters=[Filter(id="alternate", field="alt_ids", values=[identifier])]
                )
            )
        if not found["hits"]:
            raise HTTPException(404, "Term not found in this build")
        return {
            "build_id": catalog.build_id,
            **term_detail(catalog.path, found["hits"][0]),
            "has_landscape": (catalog.path / "landscape.json").exists(),
            "reaction_sources": reaction_sources(),
            "differentiation_sources": {
                k: s
                for k, s in catalog.manifest["sources"].items()
                if s["kind"] in ("go_plus_json", "cl_json")
            },
        }

    def reaction_sources():
        return {
            key: source
            for key, source in catalog.manifest["sources"].items()
            if source["kind"] in ("rhea_rdf", "rhea_go")
        }

    @app.get("/api/reaction-neighbors/{identifier:path}")
    def neighbors_of_reaction(
        identifier: str,
        include: Annotated[list[str] | None, Param(max_length=40)] = None,
        only_go: bool = False,
        limit: int = Param(12, ge=1, le=100),
    ):
        with open_build(catalog.path) as db:
            result = reaction_neighbors(db, identifier, include or [], only_go, limit)
        if result is None:
            raise HTTPException(404, "Reaction not found in this build")
        return {"build_id": catalog.build_id, **result}

    @app.get("/api/reactions/{identifier:path}")
    def reaction(identifier: str):
        with open_build(catalog.path) as db:
            rows = reaction_details(db, reaction_id=identifier)
            if not rows:
                raise HTTPException(404, "Reaction not found in this build")
            context = reaction_context(db, rows[0])
            neighbors = reaction_neighbors(db, rows[0]["id"])
        return {
            "build_id": catalog.build_id,
            "record": rows[0],
            "requested_id": identifier,
            "sources": reaction_sources(),
            **context,
            "neighbors": neighbors,
        }

    @app.get("/api/patterns")
    def term_patterns():
        """Pattern classes from the biological schema, with this build's counts and unmatched definitions."""
        with open_build(catalog.path) as db:
            return {"build_id": catalog.build_id, **pattern_catalog(db)}

    @app.get("/api/chemical-structures/{identifier:path}")
    def chemical_structure(identifier: str, sha256: str | None = None):
        with open_build(catalog.path) as db:
            if not has_table(db, "chemical_structures"):
                raise HTTPException(404, "No structures in this build")
            found = db.execute(
                "SELECT svg_path, svg_sha256 FROM chemical_structures WHERE chemical_id=?", [identifier]
            ).fetchone()
        if not found or (sha256 and sha256 != found[1]):
            raise HTTPException(404, "Structure not found in this build")
        return FileResponse(
            catalog.path / found[0],
            media_type="image/svg+xml",
            headers={
                "ETag": '"' + found[1] + '"',
                "Cache-Control": "public, max-age=31536000, immutable" if sha256 else "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/api/cell_types/{identifier:path}")
    def cell_type(identifier: str):
        result = record("cell_types", identifier)
        return {
            "build_id": catalog.build_id,
            **cell_type_detail(catalog.path, result["record"]),
            "source": catalog.manifest["sources"].get(result["record"]["source_id"]),
        }

    @app.get("/api/chemicals/{identifier:path}")
    def chemical(identifier: str):
        try:
            result = record("chemicals", identifier)
        except HTTPException:
            # Any ChEBI class GO-plus imports has a page: its hierarchy and the GO terms about it.
            result = {"record": chebi_record(catalog.path, identifier)}
            if result["record"] is None:
                raise
        detail = chemical_detail(catalog.path, result["record"])
        return {
            "build_id": catalog.build_id,
            **detail,
            "source": catalog.manifest["sources"].get(result["record"]["source_id"]),
        }

    @app.get("/api/resources/{collection}/{identifier:path}")
    def resource(
        collection: Literal["gocams", "modules", "families", "rules", "go_rules"],
        identifier: str,
        request: Request,
    ):
        result = record(collection, identifier)
        detail = (
            rule_detail(catalog.path, result["record"])
            if collection == "rules"
            else go_rule_detail(catalog.path, result["record"])
            if collection == "go_rules"
            else resource_detail(catalog.path, collection, result["record"])
        )
        if collection in ("gocams", "families") and not profiles.resolve(request).on("reviews"):
            # Model and family pages then read as they do for records without a review.
            detail["documents"].pop("review", None)
            detail["sources"] = [s for s in detail["sources"] if s["role"] != "review"]
        return {"build_id": catalog.build_id, **detail}

    @app.get("/api/boolean")
    def boolean_network(module: str):
        result = record("modules", module)
        return {
            "build_id": catalog.build_id,
            "module": module,
            **module_boolean(catalog.path, result["record"]),
        }

    @app.get("/api/fba")
    def flux_model(module: str):
        """The module's CONSTRAINT_BASED models: compiled reaction network, baseline and solved scenarios."""
        result = record("modules", module)
        return {"build_id": catalog.build_id, "module": module, **module_fba(catalog.path, result["record"])}

    @app.get("/api/satisfiability")
    def satisfiability_choices(module: str):
        result = record("modules", module)
        return {"build_id": catalog.build_id, **satisfiability_options(catalog.path, result["record"])}

    @app.post("/api/satisfiability")
    def satisfiability(request: SatisfiabilityRequest):
        catalog.check_view(request.view)
        result = record("modules", request.module)
        return {
            "build_id": catalog.build_id,
            "module": request.module,
            **module_satisfiability(catalog.path, result["record"], request),
        }

    @app.get("/api/projects/{identifier:path}")
    def project(identifier: str):
        result = record("projects", identifier)
        return {"build_id": catalog.build_id, **project_detail(catalog.path, result["record"])}

    @app.get("/projects/{identifier:path}", include_in_schema=False)
    def project_page(identifier: str, request: Request):
        return browser_files.page(browser_files.root / "project.html", request)

    @app.get("/api/reports/{identifier:path}")
    def research_report(identifier: str):
        result = record("reports", identifier)
        return {"build_id": catalog.build_id, **report_detail(catalog.path, result["record"])}

    @app.get("/reports/{identifier:path}", include_in_schema=False)
    def report_page(identifier: str, request: Request):
        return browser_files.page(browser_files.root / "report.html", request)

    @app.get("/api/references/{identifier:path}")
    def reference(identifier: str):
        result = record("references", identifier)
        return {"build_id": catalog.build_id, **reference_detail(catalog.path, result["record"])}

    @app.get("/references/{identifier:path}", include_in_schema=False)
    def reference_page(identifier: str, request: Request):
        return browser_files.page(browser_files.root / "reference.html", request)

    @app.get("/api/report-assets/{checksum}")
    def report_asset(checksum: str):
        if len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
            raise HTTPException(404, "Asset not found")
        with open_build(catalog.path) as db:
            row = db.execute(
                "SELECT filename, media_type FROM report_assets WHERE sha256=? LIMIT 1", [checksum]
            ).fetchone()
        if not row:
            raise HTTPException(404, "Asset not found")
        image = row[1] in ("image/png", "image/jpeg", "image/gif", "image/webp")
        return FileResponse(
            catalog.path / "report-assets" / checksum,
            filename=row[0],
            media_type=row[1],
            content_disposition_type="inline" if image else "attachment",
            headers={
                "X-Content-Type-Options": "nosniff",
                "ETag": '"' + checksum + '"',
                "Content-Security-Policy": "sandbox",
            },
        )

    @app.get("/api/snapshots/{checksum}")
    def snapshot(checksum: str):
        with duckdb.connect(str(catalog.path / "integration.duckdb"), read_only=True) as db:
            if not db.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name='knowledge_sources'"
            ).fetchone()[0]:
                raise HTTPException(404, "No repository snapshots in this build")
            row = db.execute(
                "SELECT raw_text FROM knowledge_sources WHERE sha256=? LIMIT 1", [checksum]
            ).fetchone()
            if row is None and "rules" in catalog.collections:
                row = db.execute(
                    "SELECT raw_text FROM rule_sources WHERE sha256=? LIMIT 1", [checksum]
                ).fetchone()
            # Snapshots built before taxon proposals were loaded have no such table.
            if (
                row is None
                and db.execute(
                    "SELECT count(*) FROM information_schema.tables WHERE table_name='taxon_proposal_sources'"
                ).fetchone()[0]
            ):
                row = db.execute(
                    "SELECT raw_text FROM taxon_proposal_sources WHERE sha256=? LIMIT 1", [checksum]
                ).fetchone()
        if row is None:
            raise HTTPException(404, "Snapshot not found")
        return Response(
            row[0].encode("utf-8"),
            media_type="text/plain",
            headers={"ETag": '"' + checksum + '"', "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/terms/{identifier:path}", include_in_schema=False)
    @app.get("/cell_types/{identifier:path}", include_in_schema=False)
    @app.get("/chemicals/{identifier:path}", include_in_schema=False)
    @app.get("/reactions/{identifier:path}", include_in_schema=False)
    @app.get("/gocams/{identifier:path}", include_in_schema=False)
    @app.get("/modules/{identifier:path}", include_in_schema=False)
    @app.get("/rules/{identifier:path}", include_in_schema=False)
    @app.get("/go_rules/{identifier:path}", include_in_schema=False)
    @app.get("/families/{identifier:path}", include_in_schema=False)
    def resource_page(identifier: str, request: Request):
        return browser_files.page(browser_files.root / "resource.html", request)

    @app.get("/api/provenance/{identifier:path}")
    def provenance(identifier: str):
        with open_build(catalog.path) as db:
            row = db.execute(
                "SELECT source_id, source_line, raw_record FROM source_annotations WHERE id=?", [identifier]
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Source annotation not found")
        source, line, raw = row
        return {
            "build_id": catalog.build_id,
            "source": catalog.manifest["sources"][source],
            "line": line,
            "raw_record": raw,
            "header": catalog.manifest["source_headers"][source],
        }

    @app.get("/api/manifest")
    def manifest():
        return catalog.manifest

    @app.get("/species.js")
    def species_script():
        """species.js, preceded by this build's species labels so pages can label synchronously."""
        labels = {
            name: entry["label"]
            for key, entry in catalog.manifest["species"].items()
            for name in [key, *entry.get("aliases", [])]
        }
        script = (browser_files.root / "species.js").read_text()
        return Response(
            f"const SPECIES_LABELS = {json.dumps(labels)};\n{script}",
            media_type="text/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/api/report")
    def report():
        return json.loads((catalog.path / "report.json").read_text())

    attach_chat(app, catalog, chat_command, browser_files, hosted_allowed=hosted_chat)
    app.mount("/", browser_files, name="browser")
    return app
