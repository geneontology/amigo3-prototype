# AmiGO 3 help

These notes describe what AmiGO 3 shows, how it is built and how it is run. They are
also built into the app under **Help** (`/help`), where record identifiers such as
`GO:0006281` or `RHEA:57720` link to their live pages and each page lists featured
examples from the build you are using.

Start with the [project README](../README.md) for an illustrated tour, or with the
[featured examples](exemplars.yaml): records, searches and views that show each feature
off well, with what to look at once you are there.

## Records and search

- [View profiles](profiles.md): choosing what pages show from the View menu, as Standard, GO Central or any combination of features, and the search defaults features bring.
- [Loaded annotation species](species.md): which species are loaded, their sources, strains and identifiers.
- [Reactions and GO associations](reactions.md): every Rhea reaction, its chemicals, and how GO terms associate with it in either direction; neighboring reactions through non-currency chemicals; term features on reaction pages; cell differentiation targets.
- [GO term patterns](patterns.md): GO-plus logical definitions classified by LinkML pattern classes, shown as definition cards on term pages and as GO terms on chemical and cell type pages.
- [PANTHER trees and orthologs](panther.md): families, pruned gene trees, PAINT annotations and ortholog relationships.
- [GO rule checks](go-rules.md): annotations checked against go-site rules, labelled rather than filtered.
- [Rules and mappings](rules-and-mappings.md): curated rules and SSSOM mappings as records, with their conditions and assessments.
- [Sequence annotation](sequence-annotation.md): paste protein sequences to find identical UniProtKB proteins, their PANTHER family and PAN-GO and InterPro2GO terms, under Sequences.
- [Preloaded external annotations](predictions.md): external annotation sets compared with the loaded GO annotations, under Predictions.
- [Quantitative facets](quantitative-facets.md): structural measures of GO-CAMs and modules as range sliders and histograms.

## GO-CAMs and modules

- [The GO landscape](landscape.md): every GO term on a text-embedding map, colored by annotations, GO-CAMs and reviews, to find regions of GO without GO-CAMs.
- [GO-CAM networks and model neighborhoods](megamodels.md): every GO-CAM as one network, and expanding a model into its neighbours.
- [GO-CAM spatial scenes](spatial-scenes.md): drawing a model's activities in their cellular compartments.
- [Three additional spatial scene samples](spatial-samples.md): more models through the membrane template.
- [GO-CAM gene network](gene-network.md): the GO-CAM corpus projected onto a species' genes, as used by network enrichment.
- [Module satisfiability and gap filling](satisfiability.md): which steps of a module a species' annotations realize, and candidate genes for the gaps.
- [Module dynamics](dynamics.md): a module's signed connections simulated and perturbed as a Boolean network.

## Analysis

- [Understanding network enrichment](../src/amigo3/web/network-enrichment-help.html): the reader's guide to GO-CAM neighborhood enrichment (in the app only).
- [Agentic research chat](chat.md): asking questions of the loaded data through an agent; [chat membership and usage tiers](chat-access.md) covers who may use hosted chat and how much.
- [Gene-set screen for network illustrations](network-enrichment-illustrations.md) and its [study-derived follow-up](study-derived-network-illustrations.md): which gene sets make good network enrichment examples.
- [Network neighborhood experiments](network-neighborhood-experiments.md): how the neighborhood targets were chosen.
- [RefSeq GO versus UniProt-GOA](refseq-go-comparison.md): the P. putida KT2440 comparison pilot.

## Design, running and deployment

- [Implementation decisions](design.md)
- [Solr cores and schema](solr.md): one core per build, how its fields come from the LinkML schema, and how queries map onto it.
- [External predictions design](external-predictions.md), [sequence annotation design](sequence-annotation-design.md) and [advanced views](advanced-views.md): proposals and ideas to revisit.
- [Initial end-to-end run](verification.md): what was checked against real data, and how.
- [AWS deployment](deployment.md), [deploying from a laptop](deployment-laptop.md), [sizing and cost notes](deployment-costs.md) and [optional GitHub login](login.md).

## Adding to these pages

Write ordinary GitHub Markdown in `docs/` and link it from this page; a test checks
that every doc is listed here. Link to other docs and to images with relative paths,
and to a heading with its GitHub anchor (`reactions.md#api-and-queries`): both work on
GitHub and in the app. To feature a record, add it to
[exemplars.yaml](exemplars.yaml) and name the doc that explains it.
