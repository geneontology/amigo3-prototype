# The GO landscape

`/landscape` places every GO term on one map by the meaning of its text, then colors
the map by what the build knows about each term: annotations, GO-CAMs, AI gene
reviews, projects and modules. It shows which regions of GO are well annotated, which
are modeled in GO-CAMs, and where the two part ways. It is its own page, not a search tab.

![Biological process terms colored by GO-CAMs using them, with density shading](images/landscape/gocams-bp.png)

## How the map is made

`amigo3 landscape` (or `just landscape`) adds the landscape to the current build; pass
`--build-id` for another one. It needs the `landscape` extra (`uv sync --extra landscape`);
serving does not.

1. **Text.** Each term is described as `label. definition Synonyms: …. Parents: …`,
   with the labels of its is_a and part_of parents. An obsolete term is described by
   what it was, without the "obsolete" prefix.
2. **Embedding.** The text goes through a local text embedding model,
   [BAAI/bge-base-en-v1.5](https://huggingface.co/BAAI/bge-base-en-v1.5) by default
   (`--model` picks another fastembed model). No API key or network service is needed
   beyond the one-off model download. Vectors are cached in `data/cache/embeddings/`,
   one Parquet file per model keyed by a checksum of the text: a rebuild embeds only
   terms whose text changed, so it takes seconds instead of the first run's ~40 minutes on a laptop CPU.
3. **Projection.** UMAP (cosine, 15 neighbours, min_dist 0.1, seed 42) projects live
   terms to 2D, once for all of GO and once per aspect. Obsolete terms do not shape the
   map; they are placed onto it afterwards (UMAP `transform`), so they show where GO
   used to have terms.
4. **Clusters.** k-means on the 2D map (about one cluster per 900 terms, seed 42)
   divides each projection into contiguous regions. A cluster is named by the member
   that subsumes most other members (is_a/part_of), plus the member that subsumes most
   of the rest.
5. **Coverage.** Per term and species, from the build:
   distinct genes annotated with experimental evidence (EXP, IDA, IPI, IMP, IGI, IEP and
   the high-throughput codes), with IEA, or with other evidence (NOT annotations are
   excluded); GO-CAM models using the term as function, process or location; and AI
   gene review assessments of annotations to the term. Each is counted directly and with
   the is_a/part_of closure (the term or any descendant). Projects and modules naming the
   term, and its GO-plus creation date, are counted once for all species.

The build gains `landscape.parquet` (coordinates, clusters, dates), `landscape_counts.parquet`
(per term and species; species `""` is all species) and `landscape.json` (model, parameters,
clusters). They are released with the rest of the build.

## Using the page

- **Map**: all of GO, or one aspect. **Species** restricts annotation, GO-CAM and review counts.
- **Color by**: cluster, aspect, any coverage count (log scale), creation year or obsolete
  terms. **Density shading** draws where the colored terms concentrate, weighted by the overlay.
- **Show GO-CAM gaps** colors terms with experimental annotations that no GO-CAM uses,
  even through a descendant, by how many genes they annotate; terms a GO-CAM covers are
  green. With density shading, the hot regions are dense, well-annotated areas of GO
  without models.
- Drag to pan, scroll to zoom; labels of individual terms appear as you zoom in. Hover for a
  term's counts, click to inspect it and its nearest terms on the map, double-click to open
  its page. **Box select** and **Lasso** select terms (shift adds); the inspector summarizes
  their coverage and links to a term search or their annotations, or copies and downloads them.
- The inspector starts with the projection's coverage: the clusters with the most
  experimental annotations on uncovered terms, and the most annotated uncovered terms.
- Term pages link here with **Show in landscape**. Every view is a URL
  (`/landscape?projection=P&species=human&overlay=gaps&term=GO:0006281`), and like every
  page it answers as JSON (`?format=json`): the coverage summary, gaps and, with `term`, the
  term's place and neighbours. The research chat's `landscape_coverage` tool reads the same JSON.

## Reading it

Nearness on the map means similar wording, which mostly but not always means related biology.
UMAP preserves neighbourhoods better than distances: two clusters far apart are different,
but how far apart says little. A gap is a term with experimental annotations and no GO-CAM
using it or a descendant; it says where models are missing, not that the biology is unmodelled
elsewhere under another term.
