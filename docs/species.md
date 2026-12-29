# Loaded annotation species

`config/sources.yaml` defines the annotation inputs:

| Browser species | Taxon | Source |
| --- | --- | --- |
| Human (`human`) | NCBITaxon:9606 | GO `HUMAN-uniprot` GAF/GPI, with HGNC mappings |
| Fission yeast (`pombe`) | NCBITaxon:4896 | GO `SCHPO-mod` GAF/GPI |
| C. elegans (`worm`) | NCBITaxon:6239 | GO `CAEEL-mod` GAF/GPI |
| Arabidopsis thaliana (`ARATH`) | NCBITaxon:3702 | GO `ARATH-mod` GAF/GPI |
| Fruit fly (`fly`) | NCBITaxon:7227 | GO `DROME-mod` GAF/GPI |
| Dictyostelium discoideum (`DICDI`) | NCBITaxon:44689 | GO `DICDI-mod` GAF/GPI |
| Neurospora crassa OR74A (`NEUCR`) | NCBITaxon:367110 | GO `NEUCR-uniprot` GAF/GPI |
| Populus trichocarpa (`POPTR`) | NCBITaxon:3694 | GO `POPTR-uniprot` GAF/GPI |
| Budding yeast (`yeast`) | NCBITaxon:559292 | GO `YEAST-mod` GAF/GPI |
| Mouse (`mouse`) | NCBITaxon:10090 | GO `MOUSE-mod` GAF/GPI |
| P. putida KT2440 (`PSEPK`) | NCBITaxon:160488 | UniProt-GOA `109.P_putida_KT2440.goa` (GAF 2.2) |
| Plasmodium falciparum 3D7 (`PLAF7`) | NCBITaxon:36329 | GO `PLAF7-uniprot` GAF/GPI (proteome UP000001450) |

The worm inputs are the [GO-published MOD annotations](https://current.geneontology.org/annotations/gaf/CAEEL-mod.gaf.gz) and [entity catalog](https://current.geneontology.org/annotations/gpi/CAEEL-mod.gpi.gz). WormBase `WB:WBGene…` identifiers remain primary; the GPI's explicit UniProt cross-references connect protein identifiers and repository reviews to those records. `WormBase:` and bare `WBGene…` identifiers also resolve through the API.

Arabidopsis and fly use the MOD files listed in [GO's annotation downloads](https://geneontology.org/docs/download-go-annotations/downloads/). Their primary identifiers remain `AGI_LocusCode:AT…` and `FB:FBgn…`; explicit GPI cross-references connect UniProt products and reviews. The species hierarchy places Arabidopsis under Viridiplantae and fly under Metazoa.

Dictyostelium uses the dictyBase MOD files; `dictyBase:DDB_G…` identifiers stay primary and GPI UniProt cross-references connect reviews, which ai-gene-review keys by UniProt accession. Neurospora and poplar have no MOD files, so they use GO's UniProt-sourced files and UniProtKB identifiers are primary. GO annotates Neurospora at the OR74A strain (367110), not the species taxon. GO's `-uniprot` files cover only each species' UniProt reference proteome, so entries outside it are absent even when they are Swiss-Prot and annotated in UniProt-GOA. For poplar (proteome UP000006729) this omits six Swiss-Prot entries that have ai-gene-review reviews (PAL, CCOAOMT1, CCOAOMT2, WIN6, PRX2 and NADP-ME), and about 3,200 mostly TrEMBL entries with GO annotations; their reviews cannot attach. The species filter places Dictyostelium under Amoebozoa, poplar under Viridiplantae and Neurospora under Fungi.

P. falciparum has no MOD files in GO's downloads, so it uses `PLAF7-uniprot`, whose annotations are assigned mostly by GO_Central, UniProt, InterPro and GeneDB; UniProtKB identifiers are primary, PANTHER's `plasmodium` genome supplies families and trees, and the species filter places it under Alveolata. Its accessions are the most affected by UniProt retirements; see [Retired UniProt entries](#retired-uniprot-entries).

Yeast and mouse use the SGD and MGI MOD files; `SGD:S…` and `MGI:…` identifiers stay primary, and GPI UniProt cross-references connect ai-gene-review's `yeast/` and `mouse/` reviews. SGD annotates the S288C reference strain (559292). MGI files write `MGI:MGI:…`; identifiers are normalized to `MGI:…`, as `HGNC:HGNC:…` is to `HGNC:…`.

The [KT2440 file](https://ftp.ebi.ac.uk/pub/databases/GO/goa/proteomes/109.P_putida_KT2440.goa) is one strain, not all P. putida strains. Its GOA filename number **109 is not a taxonomy ID**. No separate GPI is configured: annotated UniProt subjects form gene-product records with their source names and synonyms. We do not infer equivalence from a shared gene symbol or turn locus tags into invented identifiers.

Reviews are discovered across repository organism directories, including `worm/`, `PSEPK/`, and `PSEPU/`, and attached only through matching identifiers. A bare review `id` is a UniProt accession, or an RNAcentral ID when it has the `URS…_taxon` form. GAF-only subjects participate in review matching. Reviews remain an overlay; upstream assertions are unchanged.

## Retired UniProt entries

GO's GAF and GPI files come from an older UniProt release than the one live today, so a GAF can annotate accessions that UniProt has since deleted, merged or demerged. P. falciparum AMA1, `UniProtKB:Q7KQK5`, is an example: UniProt deleted it ("Deleted from sequence source (ENSEMBL)") and names no replacement, but the GO release still annotates it.

The build never drops an annotation because its subject is missing from a GPI. A GAF subject that no GPI lists gets `mapping_status` `gaf_only` and a minimal record built from its GAF rows (symbol, name, synonyms, taxon).

`amigo3 fetch` also asks UniProt's REST API which UniProtKB subjects of each GAF are now inactive, 100 accessions per query (`(accession:… OR …) AND active:false`). The answer is a checksummed `uniprot_status` snapshot holding, per GAF, the UniProt release, the reason (`deleted`, `merged` or `demerged`), UniProt's deletion text, and merge or demerge targets. A GAF whose bytes are unchanged reuses its earlier answer; `fetch --refresh` asks again.

A gene record whose identifier is a retired accession has `retired` set, with `retired_reason`, `retired_detail` and `replaced_by`. Its annotations stay as published. The gene page shows a "Retired from UniProtKB" note with UniProt's reason, links to any replacement records and to the UniProt history. Genes search has a `Retired from UniProtKB` facet. The build log prints, per species, GAF-only subjects and retired subjects with their annotation counts, and `report.json` records them under `subject_coverage`. The check covers GAF subjects keyed by UniProtKB, not UniProt cross-references of MOD gene records.

For PLAF7 in GO's current release (GAF and GPI dated 2026-07-28), all 3,766 UniProtKB subjects are in the GPI, so none is GAF-only. UniProt release 2026_04 reports 179 of them deleted (all "Deleted from sequence source (ENSEMBL)", none merged or demerged, so no replacements). They carry 1,752 of the GAF's 26,920 annotations.

## Review-driven expansion

Changing the configuration does not change an already published snapshot or the running EC2 site.

The next expansion adds the ten highest-count organism directories not already
loaded, plus METEA. Counts below are `genes/*/*/*-ai-review.yaml` files in
[ai-gene-review commit 7d762e3](https://github.com/ai4curation/ai-gene-review/tree/7d762e31576e8a19e2c5e6610dedf62fffdd6bad/genes),
not counts of completed reviews or guaranteed identifier matches.

| Organism | Key | Review files | Annotation input |
| --- | --- | ---: | --- |
| Escherichia coli K-12 | ECOLI | 576 | GO EcoCyc GAF/GPI |
| Pseudomonas aeruginosa | PSEAE | 468 | GO PAO1 GAF/GPI and GOA PA14 GAF |
| Rat | rat | 225 | GO RGD GAF/GPI |
| Bacillus subtilis 168 | BACSU | 171 | GO UniProt GAF/GPI |
| Zebrafish | DANRE | 146 | GO ZFIN GAF/GPI |
| Horse | HORSE | 105 | GO UniProt GAF/GPI |
| Miscanthus sinensis | MISSI | 100 | QuickGO, exact taxon 62337 |
| Escherichia phage lambda | LAMBD | 62 | GOA proteome 27516 |
| Variovorax paradoxus | VARPD | 58 | QuickGO, explicit species/strain taxa |
| Escherichia phage T7 | BPT7 | 57 | GOA proteome 27421 |
| Methylorubrum extorquens AM1 | METEA | 56 | GOA proteome 34197 |

This makes 22 configured organisms. PANTHER 19 classifications are also selected
for E. coli, B. subtilis, rat, zebrafish and horse, whose files are present in the
release. The other additions do not claim PANTHER genome coverage.

### Taxa and transport

GOA proteome file numbers are not taxonomy IDs. METEA's `ATCC_14718` file contains
AM1 annotations for taxon 272630. The lambda file uses taxon 2681611 and T7 uses
10760. PSEAE combines PAO1 (208964) and PA14 (208963) under species 287; each GAF
has an explicit taxon allowlist. VARPD includes the observed species/strain taxa
explicitly so an upstream addition cannot silently broaden the selected set.

For organisms without suitable bulk coverage, `kind: quickgo_gaf` requests
`text/gaf` from the [QuickGO API](https://www.ebi.ac.uk/QuickGO/api/). Fetch checks
the annotation search count before downloading and verifies the exported row
count before accepting the snapshot. Empty, over-limit, non-GAF and truncated
responses fail without replacing `sources.json`. A source that outgrows the
configured export limit needs to be split into disjoint queries. Cached snapshots
remain reusable without contacting QuickGO; `--refresh` explicitly advances them.
Downstream integration still sees ordinary GAF 2.2 records with unchanged evidence,
relations, qualifiers, identifiers and taxon checks.

### Review matching

Reviews attach by identifiers already present in the annotation/GPI catalogs.
They do not create upstream annotations or gene catalog entries. A review folder
can therefore contain more genes than the selected inputs represent, especially
for organisms without a GPI catalog. Annotation availability, strains, obsolete
accessions and identifier cross-references all affect the matched count.

During source selection, the older laptop review checkout had 51 METEA files,
44 of which matched the current GOA annotated accessions; only 8 of its 100 MISSI
files matched available QuickGO annotated accessions. These are preliminary
identifier checks, not final build coverage figures. Keep these organisms in the
selection, but report actual matched reviews after rebuilding. Loading additional
unannotated gene catalogs is a separate way to improve this coverage.

## Additional viral coverage

Six further bacteriophages extend the existing lambda and T7 entries. The
configuration now contains 28 organisms, eight of them in the Viruses group.
The organism codes match ai-gene-review directories; taxonomy IDs match the
annotation sources rather than being inferred from GOA file numbers.

| Organism | Taxon | Annotation source |
| --- | --- | --- |
| T4 (`BPT4`) | NCBITaxon:10665 | [GOA `27498.B_T4.goa`](https://ftp.ebi.ac.uk/pub/databases/GO/goa/proteomes/27498.B_T4.goa) |
| P2 (`BPP2`) | NCBITaxon:2905681 | [GOA `27480.B_P2.goa`](https://ftp.ebi.ac.uk/pub/databases/GO/goa/proteomes/27480.B_P2.goa) |
| P4 (`BPP4`) | NCBITaxon:10680 | Count-checked QuickGO GAF, exact taxon |
| phi6 (`BPPH6`) | NCBITaxon:2928686 | [GOA `28107.B_phi-6.goa`](https://ftp.ebi.ac.uk/pub/databases/GO/goa/proteomes/28107.B_phi-6.goa) |
| phiX174 Sanger isolate (`BPPHS`) | NCBITaxon:1217068 | [GOA `2003.C_phi-X174_J02482.goa`](https://ftp.ebi.ac.uk/pub/databases/GO/goa/proteomes/2003.C_phi-X174_J02482.goa) |
| M13 (`BPM13`) | NCBITaxon:1977402 | [GOA `27677.B_M13.goa`](https://ftp.ebi.ac.uk/pub/databases/GO/goa/proteomes/27677.B_M13.goa) |

These are annotated UniProt products; no GPI catalog or PANTHER genome is added.
Unannotated products can therefore remain absent even when a review exists.
The initial GOA accession comparison matched T4 50/50, P2 31/39, phi6 11/13,
phiX174 9/10, and M13 9/9 review files at ai-gene-review revision
`82f32866cdaf18d65c6e3a6389b241e951c57aae`. Final build coverage also depends on
annotation validation and identifier resolution. P4 uses an exact-taxon QuickGO
export because GOA's proteome directory has no matching P4 file.

## Adding a species

1. Find GO's files for the species in the [annotation downloads](https://current.geneontology.org/annotations/index.html). Prefer a `-mod` GAF/GPI pair, whose MOD identifiers become primary, over `-uniprot`.
2. In `config/sources.yaml`, add an entry under `species:` with a key, the browser `label` and the NCBI `taxon` that the GAF uses. Use the ai-gene-review organism code as the key when you can. Otherwise list that code under `aliases` so projects and reports resolve to the species. For a MOD, set `gene_id_prefix` to the start of its gene identifiers (for example `MGI:` or `FB:FBgn`) so its gene records are labelled genes and kept even without annotations. If the species is a PANTHER genome, set `panther_genome` to the name in its PANTHER classification file, `PTHR<release>_<name>` (fission yeast is `fission_yeast`). Species without one get no PANTHER family or tree ([PANTHER trees and orthologs](panther.md)).
3. Add the GAF and GPI sources with `species: <key>`. Add `allowed_taxa` if the GAF also annotates strains.
4. Run `amigo3 fetch`, then build. Fetch downloads the new files and UniProt lineages for every configured taxon. The build places the species under its nearest clade in the species filter and gives gap filling its full lineage.
5. Only if the species falls outside the clades listed in `CLADES` (`src/amigo3/hierarchies.py`) and should not attach to Eukaryota, Bacteria or Archaea directly, add its clade there. Only if its MOD identifier prefix is new, add a link in `identifierLinks` (`src/amigo3/web/gene.js`).
6. Add a row to the table above.

## Refresh and publish

```bash
uv run amigo3 fetch
uv run amigo3 build --repository /path/to/ai-gene-review
uv run amigo3 publish
uv run amigo3 serve
```

Each build is about 10–16 GB on disk plus a 2–4 GB Solr core. `just publish` prunes after publishing; `uv run amigo3 prune` alone reports what retention would remove: everything except the current and published builds and the newest two. Add `--apply` to delete. A running server keeps the core it started with, which is why the newest two stay; use `--keep 0` only after restarting servers on the published build. A core is deleted only together with its build in this data directory, so cores built by other worktrees, which share the one Solr, are left alone.

Fetch reuses verified cached bytes and downloads newly configured sources. Use `fetch --refresh` deliberately to advance existing sources. Each manifest preserves checksums, source URLs, dates and raw headers; different providers may have different release dates.

GAF subject taxa must match the configured taxon or explicit `allowed_taxa`. PomBase includes the reference strain NCBITaxon:284812 as well as species NCBITaxon:4896. Browser species controls derive from the pinned manifest. `scripts/verify_live.py` compares per-species facets and totals between DuckDB and Solr.

## RefSeq prokaryotic GO pilot

NCBI assembly directories can provide `*_gene_ontology.gaf.gz` files with RefSeq
protein GO annotations. See the [KT2440 comparison and download instructions](refseq-go-comparison.md)
for a reproducible DuckDB experiment against the UniProt-GOA file used here.
The experiment also prepares inputs for the optional [NCBI preload](predictions.md),
which compares against the application's frozen baseline without adding NCBI rows
to the standard annotation or enrichment counts.
