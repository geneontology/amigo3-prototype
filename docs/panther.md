# PANTHER trees and orthologs

AmiGO loads PANTHER's families, its reconciled gene trees and its ortholog calls
for every loaded species that is a PANTHER genome. Family pages get a **Tree**
tab. Gene pages get an **Evolution** tab with:
- the gene's PANTHER family and subfamily;
- its relatives in the loaded species;
- its GO annotations side by side with those of its orthologs;
- a compact tree centred on the gene.

Reference: Mi H, Ebert D, Muruganujan A, Thomas PD. *PANTHER: the protein tree and
function resource in 2027.* Nucleic Acids Res 2026.
[doi:10.1093/nar/gkag1150](https://doi.org/10.1093/nar/gkag1150).

## Data

`config/sources.yaml` names one PANTHER release:

```yaml
- id: panther
  kind: panther_bulk
  url: https://data.pantherdb.org/ftp/
  release: "19.0"
  paint_release: "2026-08-28"
```

Each loaded species that is a PANTHER genome names its classification file with `panther_genome` (fission yeast: `fission_yeast`; poplar: `black_cottonwood`). `amigo3 fetch` expands the source into ordinary checksummed sources, all versioned release files on PANTHER's download mirror:

| Source | File (under `data.pantherdb.org/ftp/`) | Gives |
|---|---|---|
| `panther_<species>` | `sequence_classifications/19.0/PANTHER_Sequence_Classification_files/PTHR19.0_<panther_genome>` (5–25 MB each) | Family, subfamily and names for every gene with a family |
| `panther_nodes` | `downloads/paint/19.0/<paint_release>/PAINT_TreeGrafter_Annotations_TOTAL.txt.gz` (24 MB) | Every tree node's AN label → PTN ID, subfamily and the GO terms TreeGrafter assigns there |
| `panther_orthologs` | `ortholog/19.0/RefGenomeOrthologs.tar.gz` (6 MB) | PANTHER's ortholog calls (`LDO` or `O`) among its reference genomes |
| `panther_trees` | `downloads/TreeGrafter/PANTHER19.0_data_trees_hmms_only.tar.gz` (3 GB) | The full gene tree of every family (NHX: `Ev=0>1` speciation, `1>0` duplication, `0>0` horizontal transfer) |

How the fetch behaves:
- **Trees:** the TreeGrafter tarball lists all 15,683 `Tree_MSF/*.tree` files before its HMMs. Fetch streams it, keeps only the `.tree` files, and stops reading at the first member after them: about 12% of the tarball, roughly 30 seconds, leaving a 51 MB archive. The kept trees are written in upstream order with fixed metadata, so the same release always gives the same checksum. The upstream ETag, Last-Modified and size are recorded beside it.
- **Time:** the whole PANTHER fetch takes under a minute on a good connection. Other sources are untouched, and adding a species fetches only its classification file.
- **Errors:** PANTHER's other host, `ftp.pantherdb.org`, sits behind a Cloudflare challenge. If the mirror starts doing the same, fetch stops with that message instead of saving an HTML page.
- **Not a PANTHER genome:** P. putida KT2440 has no `panther_genome`, so it gets no family or tree. The build report lists it.

## Build

`amigo3 build` reads the files locally and creates these tables in the integration database:

| Table | Contents |
|---|---|
| `panther_genes` | Every classified gene of each loaded genome: family, subfamily, names and the loaded gene it maps to |
| `panther_nodes` | Every node of every tree pruned to loaded species, in pre-order: parent, event, taxonomic range, subfamily, branch length; for leaves, the mapped gene |
| `panther_node_map` | Every node removed by pruning that has a loaded gene below it → the kept node it collapsed onto |
| `panther_orthologs` | PANTHER's reference-genome ortholog calls between loaded leaves |
| `panther_ortholog_species` | Loaded species the reference-genome ortholog file covers |
| `panther_families` | Per family: name, release, node and leaf counts |
| `panther_iba` | Each IBA annotation's cited node (`PANTHER:PTN…` in with/from): its family, role and the tree node it is drawn at |
| `panther_graft_nodes` | Every node of the PAINT node file (all of PANTHER's trees, not pruned): its PTN, subfamily, the GO terms TreeGrafter assigns there, and a leaf's UniProt accession; resolves InterProScan graft points ([sequence annotation](sequence-annotation.md)) |
| `panther_pango` | PAN-GO terms of every PANTHER family and subfamily, from the PAINT node file's GO column, with how many of the group's nodes carry each term ([sequence annotation](sequence-annotation.md)) |

Pruning:
- **Kept:** leaves of loaded species, and internal nodes with two or more kept children. Nodes left with one child are collapsed and their branch lengths added to the child's; nodes with no loaded species below are dropped.
- **Exact:** pruning PANTHER's full PTHR11863 tree this way reproduces, node for node, the pruned tree PANTHER's own API returns for the same species (tested).
- **Node map:** every collapsed node maps to the kept node it collapsed onto, so a PTN pruned from the stored tree still resolves.

How leaves are mapped to loaded genes:
- **Identifiers tried:** PANTHER names leaves `SPECIES|DB=ID|UniProtKB=ACC`. The provider ID (HGNC, MGI, SGD, PomBase, WormBase, FlyBase, dictyBase, TAIR) is tried first, then the UniProt accession, using explicit identifier links only.
- **Same species only:** a match must be in the same species. A leaf that matches several genes (for example, histone H4's shared UniProt accession) is recorded as ambiguous, not guessed.

Family records:
- **Cached families:** families with repository files gain `has_tree`, `tree_leaf_count`, and the genes, taxa and search text of their tree.
- **Tree-only families:** every other family with a loaded species in its tree becomes a `PANTHER family` record. These have status `UNREVIEWED`, no cached inventory, and their scope says the record comes from the tree.
- **Search:** the symbols of a tree's mapped genes, its subfamily names, and the IBA-cited and PAINT node IDs are added to family search text, so a gene symbol or a pasted PTN finds its family whether or not the family has a cached record.

IBA annotations cite PAINT's nodes in with/from:
- **Gain:** a node cited by a positive IBA.
- **NOT IBA rows usually cite two nodes:** the ancestor where the function was gained and the descendant where it was lost. ROR1, for example, cites the receptor kinase root and its own lineage node. Only a cited node with no other cited node of the same annotation below it is the **loss**; the ancestor is recorded as **context**, not drawn as a second loss.
- **Pruned nodes:** a cited node collapsed by pruning, often a lineage-specific loss node, is drawn at the kept node it collapsed onto. `/panther/PTN…` for such a node opens that kept node.
- **Ancestry comes from the full tree:** pruning collapses nodes downward, so a cited gain ancestor can land on the retained loss node itself. The build records each node's depth in the unpruned tree and uses it to order cited nodes placed on the same kept node, so the ancestor stays context.

`report.json` → `panther` records:
- the PANTHER and PAINT releases;
- per species: classified genes, mapped genes, tree leaves (unmapped and ambiguous), and whether the reference ortholog file covers it;
- tree counts, including `missing_trees`: the PAINT file's family count minus the trees kept, which confirms the early-stopped fetch got every tree;
- IBA-cited nodes in the pruned trees, collapsed onto kept nodes, or not placed, plus gain, loss and context counts. With the GO GAFs current in November 2026 (UniProt human GAF generated 2026-07-28), every one of the 14,467 nodes cited for human, budding yeast and fission yeast is in the 19.0 trees;
- a check that every ortholog call joins two leaves at a speciation node.

## Relationships

- **Orthologs** are PANTHER's reference-genome calls where that file covers both species; LDO marks the least diverged ortholog. It covers human, mouse, worm, fly, budding and fission yeast, Dictyostelium and Arabidopsis. For pairs involving Neurospora or poplar, a speciation node at the last common ancestor is the ortholog call, shown as "Ortholog (tree)" without LDO. The two genes must be from different species.
- **Paralogs** meet at a duplication node.
- **Xenologs** meet at a horizontal-transfer node.
- **Homologs:** leaves of covered species that meet at a speciation node without a PANTHER call are listed only as homologs. So are two genes of one species that meet at a speciation node, in any species: orthologs diverged with their species, and PANTHER's ortholog file has no same-species pair. They are not called paralogs, because the tree has no duplication at that node.

Only the event at the last common ancestor is used. A node's event does not say which child lineage received a horizontal transfer, so "a transfer anywhere on the path" cannot be decided from the tree alone.

Example: in PTHR11863 (sterol desaturase), pruned to loaded species, the root is a horizontal-transfer node. SC5D and yeast ERG3 meet at the opisthokont speciation node `PTN000221192` and are least diverged orthologs. SC5D and the fly or other human family members meet at the root, so they are xenologs.

## Pages

**Family Tree tab** (`/families/{id}`, opened at a node with `?node=PTN…`), drawn by `web/tree.js`, AmiGO's own SVG renderer:
- **Tree:** cladogram or branch lengths; circles, squares and diamonds for speciation, duplication and horizontal transfer; subfamily bands.
- **Annotation grid:** one column per GO term. ● columns are terms placed at ancestral nodes by IBA; the rest have experimental evidence among loaded genes. Cells show experimental, IBA, other curated, IEA and NOT. A cell counts annotations to the term or a more specific term; NOT counts negations of the term or a broader term.
- **Gains and losses:** clicking a column marks where it was gained (IBA) or lost (NOT IBA) and shades the genes below.
- **Navigation:** collapse and expand clades (large trees open with subfamilies collapsed), search, and zoom with the buttons or Ctrl+wheel.
- **Keyboard:** arrow keys move between nodes, Enter opens a gene or collapses a clade, Home and End jump.
- **Alternatives and export:** a table version of the tree, and SVG and PNG export.

**Gene Evolution tab**:
- **Family line** with the subfamily and PANTHER version.
- **Relatives table**, filterable by relationship, showing each relative's last common ancestor node.
- **Comparison matrix:** the gene and its loaded orthologs as columns, LDOs first. Rows are terms with experimental evidence for any column, or IBA for this gene. ★ marks genes cited as IBA seeds. A filter shows terms this gene has only by IBA while an ortholog has experimental evidence.
- **Compact tree** focused on the gene.
- **Ancestral nodes** cited by the gene's IBA annotations.

**PANTHER links**: `/panther/{PTN…|PTHR…}` resolves an ID to the local family tree, opened at the node. If the build has no record for it, the link goes to PANTHER.

API: `/api/evolution/genes/{id}`, `/api/evolution/families/{id}`, `/api/evolution/nodes/{ptn}`.

Nothing here creates, removes or changes GO annotations.
