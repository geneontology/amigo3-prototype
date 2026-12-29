# Sequence annotation

**Sequences** (`/sequences`) takes protein sequences, pasted as FASTA or uploaded as
a file. Each sequence is annotated along one of three paths:

| Path | When | What it gives |
|---|---|---|
| **Exact match** | An identical protein is in UniProtKB | That protein, its loaded gene, its PANTHER subfamily (from the build, or UniProtKB), its InterPro entries |
| **Grafted** | Not in UniProtKB; InterProScan places it in a PANTHER subfamily and TreeGrafter grafts it into the tree | The family, subfamily and graft node, and the PAN-GO terms at that node; InterPro entries |
| **Domains only** | Not in UniProtKB; InterProScan finds InterPro entries but no PANTHER family | InterPro entries and their InterPro2GO terms |

Each sequence's card shows:

- **Identity:** for an exact match, the UniProtKB entries with an identical sequence,
  reviewed entries first. If one of them is a loaded gene, the result leads with it and
  links to its gene page and **Evolution** tab.
- **PANTHER family and subfamily**, linked to the family's **Tree** tab when this build
  has the family. For a grafted sequence, the graft node links to its place on that tree
  (`/panther/PTN…`), with the HMM score and E-value.
- **InterPro entries** drawn along the sequence, one row per entry type (family, domain,
  homologous superfamily, repeat, site), each linked to InterPro. Overlapping entries of
  one type are stacked. Signatures that no InterPro entry integrates are listed below.
- **Predicted GO terms**, one row per term, from two methods:
  - **PAN-GO:** the GO terms PANTHER assigns at a tree node, from its TreeGrafter
    annotations. For a grafted sequence these are the terms at the graft node, which is
    what PAN-GO itself would assign. For an exact match, or a subfamily assigned without a
    graft node, the meter shows how many of the subfamily's tree nodes carry the term:
    *all nodes* means the term holds wherever in the subfamily a sequence is placed; a
    fraction means it holds only in part of the subfamily.
  - **InterPro2GO:** the GO terms mapped to the protein's InterPro entries.
- **Nearest Swiss-Prot proteins** (optional, for sequences not in UniProtKB): the top
  BLAST hits with identity, query coverage and E-value, linked to loaded genes. They are
  context: no terms are transferred from them.

A term that a more specific listed term already implies (through is_a or part_of) is
folded away, unless it has more PAN-GO support than that term: "small ribosomal
subunit" at every node stays listed beside "mitochondrial small ribosomal subunit" at
a few. **Show broader terms** shows the folded terms. Terms link to their term pages. A
term this build's ontology does not have is listed by ID.

The predicted terms are electronic predictions. They are not added to the build's
annotations, gene pages or enrichment.

## Evidence and confidence

Every term records how it was reached (`pango.basis`: `exact`, `graft`, `subfamily` or
`family`; `interpro2go`: the InterPro entries) and a confidence:

| Confidence | Means |
|---|---|
| **high** | PAN-GO at the TreeGrafter graft node; or, for an identical protein, at every node of its subfamily |
| **medium** | PAN-GO at only some nodes of an identical protein's subfamily; at every node of a subfamily assigned by HMM score without a graft node; or InterPro2GO agreeing with PAN-GO at fewer nodes |
| **low** | InterPro2GO alone (domains only), or PAN-GO at some nodes of a subfamily assigned without a graft node |

Each sequence also has a `basis` for the card as a whole (`exact`, `graft`, `subfamily`,
`family` or `domain`), shown as a label beside its name.

## Searching new sequences

Sequences not in UniProtKB are searched with InterProScan, which runs PANTHER's HMM
scoring and TreeGrafter and reports the family, subfamily and **graft point**: a PTN
node ID, or a leaf name when the sequence grafts beside a leaf. The build's
`panther_graft_nodes` table (every node of PANTHER's PAINT node file, with each leaf's
UniProt accession) resolves either form to the node and its GO terms. A graft point
missing from the build's PANTHER release falls back to subfamily-wide terms, and the
card says so.

Searches are jobs, kept per sequence checksum and method in `sequence-jobs.sqlite` in
the server's state directory, so a protein pasted in several runs is searched once. A
runner thread in the server submits queued jobs, keeps at most 25 in flight at EMBL-EBI
(which asks clients for no more than 30 at a time), checks them every 15 seconds and
stores a compact parsed result. While a run has pending sequences the page says so,
lists each job's state and re-reads the result; the run's link can be closed and
reopened at any time. A failed or refused job (EMBL-EBI explains refusals such as a
fair-use block) is shown on the sequence's card and retried when the run is opened
again an hour later.

An error in one job fails that job, with the reason on its card and in the server's log;
the others go on. A job also fails if EMBL-EBI refuses the result of a finished search,
or if its status checks have done nothing but fail for an hour; shorter interruptions are
waited out. Visitors take turns: the next job to start is the oldest one of whichever
client address has waited longest, so a large batch does not hold up a later visitor.
Addresses are held in the server's memory while their jobs are queued and not written to
the job store; jobs queued by the chat, or before a restart, take turns as one visitor
until a page shows them again.

Configure the server with environment variables:

| Setting | Effect |
|---|---|
| `AMIGO3_SEQUENCE_BACKEND` | Where new sequences are searched: `ebi` (the default), InterProScan at EMBL-EBI's Job Dispatcher; `lean`, PANTHER and Pfam on this server (below); or `interproscan`, a local InterProScan 5. |
| `AMIGO3_EBI_EMAIL` | Contact address EMBL-EBI requires on every job. There is no default: without it the `ebi` backend and BLAST are off, new sequences are not searched (exact matches still work), and the page and JSON say why. Use an address the site's operators read, never a user's. |
| `AMIGO3_SEQUENCE_DATA` | The `lean` backend's data directory, prepared by `just sequence-data` (`amigo3 fetch-sequence-data`). |
| `AMIGO3_INTERPROSCAN` | Command for a local InterProScan 5 (e.g. `/opt/interproscan/interproscan.sh`), run with `-f JSON -goterms -dp`, for the `interproscan` backend. |

Results are kept per backend output: EMBL-EBI and a local InterProScan 5 report the
same thing, so switching between them reuses finished jobs; the `lean` backend keeps
its own, per PANTHER, PAINT, Pfam and InterPro release of its data. When the data is
replaced, sequences are searched again when a run is next opened.

Stopping the server ends a running local InterProScan with everything it started; its
job starts again with the next server.

### The lean local backend

`AMIGO3_SEQUENCE_BACKEND=lean` searches new sequences on our own host, so they do not
leave the server for this step (UniProt still gets the checksum lookup) and there is
no contact address, job limit or EMBL-EBI queue. It runs the two parts of InterProScan
that matter most here:

- **PANTHER** with [TreeGrafter](https://github.com/matthiasblum/treegrafter), InterPro's
  Python reimplementation: pyhmmer scores the sequence against PANTHER's family HMMs,
  EPA-ng (in-process) grafts it onto the best family's tree, and the graft node's PAINT
  annotations give the subfamily and PTN. Placement, graft node and PAN-GO terms are
  therefore the same as from InterProScan: for the p53 variant in the example, both
  graft at PTN002606378 in PTHR11447:SF6 with score 464.8.
- **Pfam** with pyhmmer at Pfam's gathering thresholds; of overlapping hits in one
  clan only the best is kept.

Both are mapped to InterPro entries and their InterPro2GO terms. The other InterPro
member databases (CATH-Gene3D, SUPERFAMILY, SMART, PROSITE, CDD and so on) are not run,
so a card shows fewer domains and InterPro2GO may miss terms that only those entries
carry. The card's source names the backend and the PANTHER, Pfam and InterPro releases.

Set it up with:

```bash
just sequence-data          # about 3.7 GB downloaded, 8.6 GB kept, about 15 minutes
AMIGO3_SEQUENCE_BACKEND=lean AMIGO3_SEQUENCE_DATA=data/sequence-search just serve
```

| | |
|---|---|
| Data | `data/sequence-search` (or `--dir`): PANTHER's pressed family HMMs (3.6 GB) and family trees and alignments (1 GB), per-family PAINT annotations (0.3 GB), pressed Pfam-A HMMs (3.9 GB), Pfam clans and an InterPro member table |
| Releases | PANTHER release and PAINT date from the build's `config/sources.yaml`, so graft points match the build; Pfam and InterPro current |
| Memory | under 200 MB while a search runs (170 MB measured); HMMs are read from the pressed files, not loaded |
| Time | 3-7 seconds per sequence on one core (Pfam about 2 s, PANTHER placement 1-5 s); jobs run one at a time in the server's runner thread |
| Python | the `sequence-search` extra (pyhmmer, treegrafter with pyepa-ng; Python 3.12 or later), in the app image |

To refresh (a new PANTHER release or PAINT date), delete the directory and run
`just sequence-data` again; it stops if the directory has the data of another PANTHER
release or PAINT date. An interrupted fetch can be run again: finished steps are kept, and
the step it stopped in starts over.

**Also find the nearest Swiss-Prot proteins** adds a BLAST search (`blastp` against
`uniprotkb_swissprot`, E ≤ 1e-5) at EMBL-EBI for each new sequence. It needs
`AMIGO3_EBI_EMAIL`.

## Cost and limits

The `ebi` backend is free to us, but it runs on EMBL-EBI's shared service, under
[its terms](https://www.ebi.ac.uk/about/terms-of-use/):

- **Contact email required.** EMBL-EBI asks for a real address on every job so it can
  reach the operator before blocking a client. It is the site's address
  (`AMIGO3_EBI_EMAIL`), not the user's. Until it is set, the feature is off.
- **At most 30 jobs in flight per client.** The server keeps at most 25 InterProScan
  and BLAST jobs submitted at once across all users and queues the rest, so a burst of
  runs waits rather than exceeding the limit. EMBL-EBI may still refuse jobs (a
  fair-use block); the refusal is shown on the card and the job is retried an hour
  later.
- **Speed.** An InterProScan job usually takes 1 to 10 minutes and BLAST about a
  minute; both depend on EMBL-EBI's queue, not on our host.
- **Sequences leave our server.** Every pasted sequence is sent to UniProt (checksum
  lookup) and, if it is not in UniProtKB, to EMBL-EBI's Job Dispatcher, which keeps
  jobs and results for about a week. Do not paste unpublished sequences that must stay
  private; the page says where they go.
- **Our cost** is the job store (a few kilobytes per sequence in
  `sequence-jobs.sqlite`) and a polling thread; it needs no extra memory, disk or
  instance size.

## Runs and links

Annotating stores the run in the same [query store](chat.md) as enrichment queries
and gives it a short link, `/sequences/q/{id}`, named by a hash of the sequences, their
labels and the BLAST option. Anyone with the link can open the run; the link reopens the
form with the sequences and recomputes the result on the server's current build. The
same URL answers with JSON when asked (`Accept: application/json` or `?format=json`).
**Download terms TSV** (`/api/queries/{id}/terms.tsv`) saves one row per term per
sequence with its evidence and confidence.

The CLI runs the same annotation against a build. It runs any searches in its own
process, reporting progress on stderr, and waits up to `--wait` seconds (default an
hour; `0` reports them as pending):

```bash
uv run amigo3 annotate-sequences proteins.fasta > result.json
uv run amigo3 annotate-sequences proteins.fasta --blast --format tsv > terms.tsv
```

The research chat has the same backend as a tool, `annotate_sequences(fasta, blast,
wait_seconds)`, which returns the run's JSON and link; see [chat](chat.md).

## Where the data comes from

| Data | Source | When |
|---|---|---|
| Identical proteins | [UniParc](https://www.uniprot.org/help/uniparc) search by MD5 checksum, then UniProtKB entries of that UniParc record | At request time |
| PANTHER cross-references | UniProtKB entries | At request time |
| InterPro entries for an identical protein | [InterPro API](https://www.ebi.ac.uk/interpro/api/) for the leading entry | At request time |
| InterPro entries, PANTHER placement for a new sequence | [InterProScan](https://www.ebi.ac.uk/jdispatcher/pfa/iprscan5) at EMBL-EBI, a local install, or PANTHER + Pfam on this server (`lean`) | Job |
| Nearest Swiss-Prot proteins | [NCBI BLAST](https://www.ebi.ac.uk/jdispatcher/sss/ncbiblast) at EMBL-EBI | Job |
| Loaded genes, PANTHER classification, GO term labels | This build | Pinned |
| PAN-GO terms | `panther_pango` and `panther_graft_nodes`, built from PANTHER's PAINT node file (`PAINT_TreeGrafter_Annotations_TOTAL.txt.gz`, already fetched for [PANTHER trees](panther.md)) | Pinned |

Each node row of the PAINT node file lists the GO terms TreeGrafter assigns to a
sequence grafted at that node. The build keeps every node's terms, and counts, for
every family and subfamily, how many of its nodes (in the full, unpruned tree) carry
each term. InterProScan's PANTHER release is shown with the placement; it should match
the build's.

The server checks each sequence's MD5 against UniParc, which returns the matching
residues; the checksum is recomputed from them, so a match is an identical sequence.
Lookups are cached per checksum for a week in the server's state directory
(`sequence-lookups.sqlite`, beside `queries.sqlite`). A failed lookup is reported on
that sequence's card and not cached, so reopening the link retries it.

## Limits

Up to 10 sequences and 50,000 residues per run, and 40,000 residues per sequence.
Residue numbers, whitespace and a trailing `*` are dropped. The 20 standard amino-acid
codes and `B`, `Z`, `X`, `U`, `O` and `J` are accepted; any other character is
rejected, and so is a sequence of 20 or more residues made only of `A`, `C`, `G`, `T`,
`U` and `N`, which is taken for nucleotide sequence. New runs count toward the same
per-address limit as enrichment links; reopening a stored run is free. EMBL-EBI jobs
are limited site-wide as described above.

Sequences are sent to UniProt and EMBL-EBI to look them up and search them; with the
`lean` backend, new sequences are searched on this server instead of at EMBL-EBI.
