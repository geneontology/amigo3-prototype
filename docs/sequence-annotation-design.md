# Sequence annotation from the web

Design proposal, 2026-11-25. Built so far (see [sequence annotation](sequence-annotation.md)):
phase 0 (exact match, PAN-GO and InterPro2GO for the matched protein); InterProScan at
EMBL-EBI or locally for new sequences, with TreeGrafter graft nodes resolved to PAN-GO
terms, per-term evidence and confidence, optional BLAST against Swiss-Prot, and
asynchronous jobs; and the `annotate_sequences` chat tool. PANTHER's own
`graftsequence` API still returned nothing on 2026-11-27, so placement comes from
InterProScan's TreeGrafter step. DIAMOND, Foldseek, ARBA, LLM and agent backends remain
proposals.

A user pastes or uploads protein sequences (FASTA) and gets back functional
annotation that lives inside AmiGO 3: predicted GO terms linked to term pages,
PANTHER family and tree-node placements linked to the family **Tree** tab,
closest characterized homologs linked to gene pages, a "show in landscape" overlay
([landscape, PR #168](https://github.com/cmungall/amigo3/pull/168)), and a chat
tool that can run or read the same analysis. Every run gets a short, shareable ID
and a JSON twin, reusing the query store and twin middleware from
[#166](https://github.com/cmungall/amigo3/pull/166).

The central choice is to treat each annotation method as a **backend** that turns
a sequence into typed evidence (family placements, domain hits, homolog hits, term
predictions), and to let AmiGO do what it already does well: resolve those to
loaded records, roll them up over the ontology and compare sources. Methods differ
wildly in cost, latency and trustworthiness, so the page shows each method's
output separately and labels it, and any consensus is a derived view with its
rule shown.

## What AmiGO 3 already has

Checked against `main` at `414797f`:

| Asset | Where | Relevance |
|---|---|---|
| PANTHER 19.0 families, subfamilies, pruned trees, ortholog calls | `panther.py`, [panther.md](panther.md) | Target pages for family/node placements |
| IBA annotations with their cited PTN nodes (`panther_iba`) | `panther.py`, `evolution.py` | Where PAN-GO gains/losses sit on the tree |
| `PAINT_TreeGrafter_Annotations_TOTAL.txt.gz` (already fetched) | source `panther_nodes` | Every tree node's AN → PTN, subfamily, **GO terms and protein class**. Only the AN, subfamily and PTN columns are parsed today. |
| Rhea reactions and `rhea2go` | [reactions.md](reactions.md) | EC/Rhea predictions resolve to reaction and GO pages |
| ARBA rules, InterPro/Pfam proposals, SSSOM mappings as records | [rules-and-mappings.md](rules-and-mappings.md) | Link a fired rule or InterPro2GO mapping to its record and review |
| `method` facet on IEA rows (InterPro2GO, ARBA, …) | `annotation_methods.yaml` | Same vocabulary for predicted-term provenance |
| External annotation sets and set comparison | [predictions.md](predictions.md), [external-predictions.md](external-predictions.md) | Comparison of a run against a baseline, and of methods against each other |
| Persistent query store (`QueryStore`), 20-char base32 IDs, per-address rate limit | `queries.py` | Run IDs and admission control |
| JSON twins | `twins.py` | `/sequences/q/{id}` answers JSON at the same URL |
| Hosted chat with budgets, structured tools sized for agents | [chat-access.md](chat-access.md), `chat_tools.py`, `agent_tools.py` | `annotate_sequences` / `sequence_annotation` tools |
| Landscape term coordinates | PR #168 | Plot a run's predicted terms on the GO map |

There are no sequences in the build: GPI/GAF give identifiers, not residues. The
preview host is a single `t3.large` (2 vCPU, 8 GB, burstable), which rules out
running heavy searches there for public traffic.

### Observations from probing the services (2026-11-25)

- **The PAINT node file already carries PAN-GO terms per node.** A line reads
  `PTHR10000:AN0 ⇥ PTHR10000:SF8  GO:0000287;GO:0005829;GO:0016791;  PC00195; ⇥ PTN000000084`.
  In the first 28,010 lines, 26,961 carry GO terms. Given a graft node or a
  subfamily, the terms PANTHER would assign are a local lookup; no extra download
  is needed.
- **PANTHER's `graftsequence` API returned nothing.** `POST` and `GET`
  `https://www.pantherdb.org/services/oai/pantherdb/graftsequence` with human p53
  (P04637) answered HTTP 200 in about 0.1 s with `"error": ""` and only the echoed
  parameters, no family, node or tree. GFP gave the same. Either the service is
  currently disabled or it needs a parameter its clients don't document. Ask the
  PANTHER team before building on it; until then it cannot carry the first step.
- **Exact matches are cheap.** UniProt's UniParc search by checksum
  (`query=checksum:<MD5>`) returned `UPI000002ED67` and P04637 for p53. The
  InterPro API (`/interpro/api/entry/panther/protein/uniprot/P04637/`) returned
  the PANTHER family and subfamily (`PTHR11447:SF6`) with match coordinates.
  Many pasted sequences will be existing UniProt proteins, so an exact-match
  pass answers them in seconds with curated data and no search at all.

## Methods, in tiers

| Tier | Method | Gives | Runs where | Latency | Notes |
|---|---|---|---|---|---|
| 0 | **Exact match** (UniParc MD5 → UniProtKB; loaded GPI/PANTHER IDs) | Identity to an existing protein, its curated GO, its PANTHER subfamily | UniProt/InterPro REST | seconds | Not a prediction. If the protein is a loaded gene, link straight to its gene page. |
| 1 | **PANTHER family + PAN-GO** | Family, subfamily, graft node (PTN), GO terms at that node, protein class | Phase 0: from exact match. Phase 1: InterProScan's PANTHER/TreeGrafter step at EBI. Later: `graftsequence` if it works, or local TreeGrafter | seconds to minutes | Best fit for AmiGO: everything resolves to existing family/tree pages and IBA records |
| 1 | **InterProScan** (EBI Job Dispatcher `iprscan5`) | Domains/families from all member DBs, InterPro2GO terms, PANTHER subfamily | EBI | 1–10 min per sequence, async | Free; EBI asks clients to keep ≤30 jobs in flight and requires a contact email (the site's, never the user's) |
| 1 | **DIAMOND/BLAST homology** to reviewed and loaded proteins | Closest characterized homologs; GO transferred from their experimental annotations | Our host (DIAMOND, small DB) or EBI NCBI-BLAST/`ncbiblast` | seconds (DIAMOND) to minutes | Target DB: Swiss-Prot plus loaded species' proteomes, with only experimental (EXP/IDA/IPI/IMP/IGI/IEP, HTP) and IBA annotations transferred |
| 1 | **Foldseek** | Structural neighbours | search.foldseek.com, only when a structure is uploaded or an AlphaFold model exists for the exact match | minutes | Later; useful for remote homologs where sequence search fails |
| 2 | **InterPro2GO** | GO from InterPro entries | Local, from InterProScan output | instant | Mapping file is small; load it as a source and link each term to its mapping record |
| 2 | **ARBA / UniRule** | GO, EC, keywords from rule conditions | Not executed by AmiGO today; take UniProt's output for exact matches | — | AmiGO shows ARBA rules as records but does not run them. Executing them needs InterPro hits plus taxonomy, which tier 1 provides; leave for later. |
| 2 | **EC / Rhea mapping** | Reactions and their GO terms | Local (`rhea2go`, EC→Rhea) | instant | Applies when a method gives an EC number (UniProt, eggNOG, ProtNLM) |
| 3 | **Direct LLM inference** (`ai4curation/seqfun-annotator`) | Free-text function, GO terms, confidence | User's API key or a metered server key | 10–60 s | Pluggable backend; clearly labelled; off by default |
| 4 | **Agentic** (research chat; `ai4curation/protein-function-agent`) | Narrative with cited evidence, using tiers 0–3 as tools | Hosted chat budget, or a Claude managed agent | minutes | The chat reads the same run records the page shows |

Both ai4curation repositories are README-only today, so tiers 3 and 4 are designed
as interfaces, not integrations.

### How the reference tools present results

- **UniProt** separates curated statements from automatic ones and always names
  the rule or system behind an automatic statement (ARBA, UniRule, InterPro2GO).
  The lesson is provenance per statement, visible without clicking.
- **InterPro** (and InterProScan's HTML) draws a domain-architecture track: one
  row per entry type (family, domain, repeat, site), member-database signatures
  nested under their InterPro entry, then GO terms listed under the entries that
  imply them. The track is the single most readable element; copy its layout.
- **PANNZER2** gives GO predictions with a positive predictive value estimate per
  term, a description line chosen from homolog descriptions, and the homolog list
  that supports each prediction. A calibrated score and the supporting homologs
  together make predictions checkable.
- **eggNOG-mapper** reports the seed ortholog, the orthologous group at a chosen
  taxonomic level, and annotations (GO, EC, KEGG, COG category) inherited from
  that group, with the narrowest taxonomic scope stated. PANTHER subfamily + graft
  node plays the same role here and should state its taxonomic range the same way.
- **DeepFRI** shows per-term scores against a threshold and saliency per residue
  (which residues drove the prediction). Residue-level attribution is attractive,
  but most backends here cannot give it; reserve a track for it.
- **ProtNLM** (UniProt's name predictions) is shown in UniProt as a
  predicted name with its model and a "may be inaccurate" label, never mixed into
  curated names. That is the right precedent for LLM output.

## Where compute runs

Three places, chosen per method:

1. **Remote public services (EBI, UniProt, InterPro, PANTHER, Foldseek).** The
   default for the public site. Cost to us is near zero; the costs are latency,
   the services' fair-use limits, and sending the user's sequence to a third party.
   The page says which services a run will contact before it starts.
2. **Our host.** Cheap lookups (exact match against loaded IDs, PAINT node terms,
   InterPro2GO, `rhea2go`, consensus) always run locally. DIAMOND against a
   ~600k-sequence target DB (Swiss-Prot plus loaded proteomes, a few hundred MB)
   is affordable for small inputs on the preview host. TreeGrafter and full
   InterProScan are not: they need the 3 GB HMM library, HMMER and EPA-ng/RAxML, and
   minutes of CPU per sequence. A self-hosted deployment can opt in through
   configuration; a local `amigo3 annotate` CLI runs the same backends offline.
3. **The user's own API key, in the browser.** For tier 3 only. The page calls the
   LLM provider directly with a key the user pastes, held in memory (or
   `sessionStorage` if they choose) and never sent to AmiGO. Our server supplies
   the prompt, the run's tier 0–2 evidence as context, and validates the returned
   term IDs against the pinned ontology when the browser posts the result back.
   Signed-in members with a chat allowance may instead use the server key, charged
   to their existing daily budget in `BudgetLedger`.

## Runs, IDs and storage

A run is a new query kind, `sequences`, in `QueryStore`:

- **Normalized parameters:** the list of sequences (uppercased, whitespace and
  terminal `*` stripped, validated against the amino-acid alphabet), each with its
  FASTA header kept as a label, plus (later) the selected methods and an optional
  taxon. Order and labels are part of the hash: a label is the user's own text, and
  one ID shared across users would show one user's labels to another. Results are
  shared per sequence instead, through the lookup cache.
- **ID and URL:** the existing 20-char base32 content hash; page `/sequences/q/{id}`,
  twin `/api/queries/{id}/result` through the existing twin route.
- **Results are cached per (sequence MD5, method, method version)**, in a SQLite
  table beside the query store, not per run. A run is a list of sequence MD5s plus
  methods, so a protein pasted in two runs is searched once and a method upgrade
  invalidates only its own rows. The build ID is recorded beside each result, as
  enrichment queries do, because resolution to loaded genes and terms depends on
  the build.
- **Jobs:** each (MD5, method) is a job with state `queued | running | done |
  failed | skipped`, an external job ID (EBI) where relevant, and timestamps. A
  small in-process worker (asyncio task in `serve`) polls remote jobs; no new
  queue service. The page polls the twin until every job settles and renders
  partial results as they arrive, so the cheap tiers show within seconds.
- **Retention:** sequences may be unpublished. A run URL is unguessable (100 bits),
  but anyone holding it can open it; say so on the form. Runs expire with the query
  store's least-recently-used eviction; add an explicit "delete this run" button
  that removes the run and any result rows no other run references.

## Data model

Additions to the LinkML schema, kept small:

| Class | Fields |
|---|---|
| `SequenceRun` | id, created_build, methods, sequences (MD5, label, length), status |
| `MethodResult` | sequence MD5, method, method version, source (service URL or local), job state, raw-output hash, started/finished |
| `FamilyPlacement` | family_id, subfamily_id, graft PTN (when known), taxon range, score/e-value, how placed (exact match, TreeGrafter, HMM only) |
| `DomainHit` | signature (member DB + accession), InterPro entry, start/end, score, type |
| `HomologHit` | subject (UniProt accession, loaded gene_id if mapped), identity, coverage, e-value, characterized? (has experimental GO) |
| `TermPrediction` | GO term, aspect, method, evidence ECO code (automatic assertion for all of these; the method field says which), score, calibrated (yes/no), support (list of placements/hits/rules it came from), qualifier/relation, NOT |

`TermPrediction.support` points at the placement, hit, mapping or rule that
produced it, so every term on the page can answer "why?" with a link: the PTN node
on the tree, the InterPro entry and its InterPro2GO mapping record, the homolog's
experimental annotation, or the LLM's rationale text.

Predictions never enter the default annotation counts, enrichment inputs or the
landscape's coverage counts. A run can be exported as a GAF and compared with
[`/predictions`](predictions.md) machinery, which already handles "external set
against baseline" without claiming the evidence is the same.

## Result page

One page per run, one card per sequence (a selector when there are many):

```
>my_protein_1  393 aa   ·  Exact match: UniProtKB P04637 (TP53, human)  → gene page
──────────────────────────────────────────────────────────────────────────────
Domains     |==PTHR11447:SF6 cellular tumor antigen p53=====================|
            |   [P53 DNA-binding  IPR011615]      [tetramerisation IPR010991]|
            0        100        200        300   393
Family      PANTHER PTHR11447 › SF6  ·  graft node PTN00… (Euteleostomi)  → tree
            [Open in family tree at this node]   protein class PC00…
──────────────────────────────────────────────────────────────────────────────
Predicted GO terms            Methods                       Agree   Score
 DNA-binding TF activity      PAN-GO ● InterPro2GO ● Homol ●  3/3   …
 apoptotic process            PAN-GO ●             Homol ●  2/3
 nucleus                      PAN-GO ● InterPro2GO ●        2/3
 …                            LLM ◌ (labelled, off by default)
 [ rows | grouped by aspect | on the GO landscape ]  [ GAF ] [ TSV ] [ JSON ]
──────────────────────────────────────────────────────────────────────────────
Closest characterized homologs
 SPAC…  fission yeast  41% id, 88% cov, 1e-60   12 experimental annotations → gene
──────────────────────────────────────────────────────────────────────────────
Methods: exact match ✓ 0.4 s · PANTHER ✓ · InterProScan ⟳ running (EBI job …) · DIAMOND ✓
```

- **Domains track:** InterPro layout, member signatures under their entries,
  hover for coordinates and scores, click to the InterPro entry. Empty until
  InterProScan returns; exact matches fill it immediately from the InterPro API.
- **Family:** the placement in words, with the taxonomic range of the graft node,
  and a link that opens `/families/{PTHR}?node=PTN…` with the grafted position
  marked as a ghost leaf. Without a graft node (exact match, HMM-only), the link
  opens the subfamily root and says so.
- **Predicted terms:** one row per GO term, a dot per method that predicts it or a
  descendant, rolled up with the existing closure tables. Terms link to term pages;
  each dot opens its support. Redundant ancestors are collapsed by default (most
  specific per branch), as the gene page's annotation rollup does. Negative PAN-GO
  (NOT at a loss node) shows as a struck dot, not silently dropped.
- **Landscape link:** "Show these terms on the GO landscape" opens `/landscape`
  with the run's terms as a highlighted selection, colored by number of agreeing
  methods. This is also a quick check on whether the predictions sit in
  well-annotated regions or in GO-CAM gaps.
- **Closest characterized homologs:** top hits that have experimental annotations,
  linked to gene pages and their **Evolution** tab, with the terms each contributes.
- **Method status line:** every method, its state, timing and service, so a slow
  EBI job is visible rather than mysterious.

## Comparison and consensus

Methods are not independent: PAN-GO, InterPro2GO and homology transfer often
derive from the same few experimental annotations. Counting agreeing methods as
votes overstates confidence, so:

- The default view is **per-method columns**; agreement is shown, not scored.
- A **consensus** toggle applies a stated rule: keep a term when a tree-based or
  rule-based method (PAN-GO, InterPro2GO, ARBA) predicts it, or when two methods of
  different kinds do; drop it when any method asserts NOT at a more specific
  compatible node. The rule text sits above the list.
- Where a method's output is a refinement of another's (PAN-GO gives "kinase
  activity", homology gives "MAP kinase activity"), the comparison reuses the
  [external predictions](external-predictions.md) categories: same, more specific,
  less specific, unrelated.
- Calibrated scores are a later addition: use the CAFA-style benchmark already
  sketched in AIGR's `FUNCTION_PREDICTION_EVALUATION.md` (hold out experimentally
  annotated loaded proteins, run each method, measure precision per method and
  score band). Until then, show raw scores with their units and no implied
  probabilities.

## LLM inference (tier 3)

`seqfun-annotator` plugs in as a backend with the same interface as the others:
`annotate(sequences, context) -> list[TermPrediction | FreeTextFunction]`. Controls:

- **Off by default**, enabled per run with a checkbox that names the model and
  where the request goes (the user's key, or the server key charged to their
  allowance). Anonymous users can use only their own key.
- **Labelled everywhere**: a distinct hollow marker, automatic-assertion ECO
  evidence, "LLM" in the method column, and excluded from consensus unless the
  user opts in.
- **Two modes, shown separately**: sequence only, and sequence plus the run's tier
  0–2 evidence. The difference between them is itself informative and is the
  experiment the fable sequence-to-function work cares about.
- **Validation**: returned GO IDs are checked against the pinned ontology;
  unknown or obsolete IDs are shown as rejected, not fixed up. A free-text function
  is kept as text and never mapped to terms by string matching.
- **Negative control**: a "shuffled sequence" control run (same composition,
  residues permuted) is offered beside the real one, so users can see what the
  model says about a sequence with no function.

## Chat tool and agentic tier

Two tools for MCP (`chat_tools.py`) and hosted chat (`agent_tools.py`), sized for
agents like `enrichment_themes`:

- `annotate_sequences(fasta, methods=["exact","panther","interpro","homology"])`
  creates or reuses a run and returns its ID and URL immediately; it does not
  block on EBI.
- `sequence_annotation(run_id, sequence=None, detail="summary")` returns the
  current state: per sequence, the placement, top domains, terms with methods and
  support, homologs, pending jobs. `detail="full"` adds raw hits.

The research chat then does the agentic tier with no new machinery: it can open
the family tree, read the homologs' gene reviews (`gene_reviews`), check whether
the predicted terms are in GO-CAMs, and write a narrative that cites the run. A
"Discuss in chat" button on the run page starts a chat seeded with the run ID.
`protein-function-agent` fits later as an alternative backend for that button: a
Claude managed agent given the same two tools over the public API, whose report is
stored as a `MethodResult` of kind `agent_report` and shown as a labelled section.

Hosted chat sends tool results to Anthropic; the chat page already says so, and a
run shared into chat inherits that disclosure.

## Cost and abuse limits

- **Admission** reuses `QueryStore.admit` (new IDs per address per window), with
  separate, lower caps for sequence runs.
- **Input caps for anonymous users:** 10 sequences per run, 5,000 residues per
  sequence, 50 kB of FASTA. Signed-in users: 100 sequences. Larger sets belong to
  the CLI or to a self-hosted instance.
- **EBI fair use:** a global semaphore of at most 25 concurrent EBI jobs across
  the site, a per-run cap, and queueing beyond that, so one user cannot push the
  site past EBI's 30-job guidance. One site-owned contact email in configuration.
- **Local CPU:** DIAMOND runs in a bounded worker pool (one process on the preview
  host) with a per-sequence timeout; heavy local backends are disabled by config.
- **LLM spend:** never on an anonymous user's behalf; members spend their existing
  chat allowance; per-run token ceilings.
- **Cache hits are free**, as they are for enrichment queries: repeats of a
  stored run or sequence cost no admission.

## Phased plan

**Phase 0 — exact match and PAN-GO from the family (cheapest useful step).**
No async jobs, no new compute.
1. Parse the GO and protein-class columns of the PAINT node file that the build
   already fetches into `panther_node_terms (ptn, family_id, an, subfamily_id, go_id, protein_class)`.
   This also gives family pages "terms at this node" for free.
2. `/sequences` form: paste FASTA (≤10 sequences), validate, store as a
   `sequences` query.
3. For each sequence: MD5 → UniParc → UniProtKB accessions; if any maps to a loaded
   gene, link the gene page; get the PANTHER family/subfamily from the InterPro API;
   look up PAN-GO terms at the subfamily root in `panther_node_terms`; show the
   InterPro domain track from the same API.
4. Result page with the family, domains, PAN-GO terms (with the "from subfamily,
   no graft node" caveat), links into tree and landscape; JSON twin; tests with
   recorded API responses.

Phase 0 handles only sequences already in UniProt, which is honest about its
reach and still covers a large share of what people paste. It proves the run ID,
twin, page and linking before any slow method exists.

**Phase 1 — novel sequences.** Async job table and worker; InterProScan at EBI
(InterPro domains, InterPro2GO, PANTHER subfamily via TreeGrafter, which gives the
graft node if InterProScan reports it); InterPro2GO loaded as a source and linked
to mapping records; PAN-GO terms at the graft node; ghost leaf on the tree. Ask the
PANTHER team whether `graftsequence` is coming back, and add it as a faster
placement backend if so.

**Phase 2 — homology.** DIAMOND against Swiss-Prot plus loaded proteomes (built as
an optional build artifact), experimental-GO transfer, closest characterized
homolog section, method comparison and the consensus toggle, GAF export into
`/predictions` comparisons. `amigo3 annotate` CLI over the same backends.

**Phase 3 — chat and LLM.** `annotate_sequences` / `sequence_annotation` tools,
"Discuss in chat"; `seqfun-annotator` backend with the controls above once the
package has a stable interface.

**Phase 4 — structure, rules, agents, calibration.** Foldseek for uploaded
structures and AlphaFold models; ARBA execution if worth it; `protein-function-agent`
reports; benchmark-based score calibration per method.

## Open questions

- Is PANTHER's `graftsequence` service intended to work, and with what
  parameters? It decides whether placement needs EBI at all.
- Does EBI's InterProScan JSON include the PANTHER graft node (AN/PTN) or only the
  subfamily? Check on one job in Phase 1; if only the subfamily, the tree link
  opens at the subfamily root.
- Which target DB for homology transfer: Swiss-Prot alone, or Swiss-Prot plus every
  protein with experimental GO in loaded GAFs? The latter links better into AmiGO
  but needs sequences for loaded genes, which the build does not have yet.
- Should anonymous users get InterProScan at all, or only Phase 0 lookups, with
  remote jobs behind sign-in?
- Nucleotide input (translate, or ORF-call) is out of scope; say so on the form.
