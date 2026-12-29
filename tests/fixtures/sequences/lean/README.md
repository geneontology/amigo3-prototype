# Lean sequence-search fixture

Small stand-ins for the upstream files `amigo3 fetch-sequence-data` downloads
(see `tests/test_sequence_search.py`):

- `panther-mini.tar.gz`: PANTHER families PTHR36450 and PTHR42942 from the TreeGrafter
  data of PANTHER 19.0 (https://www.pantherdb.org), with their PAINT annotations of
  2026-08-28; copied from the test data of https://github.com/matthiasblum/treegrafter
  (`tests/data/panther.tar.gz`). The test presses the HMMs and repacks them in the
  layout of PANTHER's `PANTHER19.0_data_trees_hmms_only.tar.gz`.
- `Pfam-A-mini.hmm`: Pfam 39.0 models PF01035 and PF13192 (CC0), from `Pfam-A.hmm.gz`.
- `Pfam-A.clans-mini.tsv`: their rows of `Pfam-A.clans.tsv.gz`.
- `interpro-mini.xml`, `interpro2go-mini`: the InterPro 111.0 entries of those
  signatures (abstracts and other members trimmed) and their InterPro2GO rows.
