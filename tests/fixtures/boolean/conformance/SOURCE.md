# Boolean-model conformance fixtures (vendored)

Copied verbatim from ai-gene-review `models/boolean/conformance/cases/` at commit
`3224e3765` (ai4curation/ai-gene-review#5525, as merged to main). Do not edit them here:
they are the contract the translator port (`src/amigo3/boolean.py`) and the browser
engine (`src/amigo3/web/boolean-engine.js`) must meet, and they are maintained upstream
with `scripts/build_boolean_conformance.py`. Format and cases are described in the
upstream `models/boolean/conformance/README.md`.

To update, copy the `cases/` directory from the new upstream commit, change the commit
above, and run `pytest tests/test_boolean_conformance.py`.
