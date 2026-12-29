# GO-CAM edge regressions

The `*-cached.json` files preserve the model documents served by local AmiGO build
`463da048df759249` on 2026-11-18. Source hashes:

- Retromer `693b3c0900002174`: `6b3dbfb3e68145a3a6d712f2713816870cd6e4a3f5a2eccc59531bb0825eddb6`
- Yeast `YeastPathways_PWY-5177`: `b17212e5ad02973c495f8d8ddbe0aa943ededa1b25f6e9720362e0afb938c5f7`

The `*-refreshed.json` files are JSON serializations of the corresponding YAML
retrieved on 2026-11-18 from
`https://live-go-cam.geneontology.io/product/yaml/go-cam/{id}.yaml`.
Original YAML hashes:

- Retromer: `87bd78b9361fe8572b1bf4711f21a02c8ad3d449eeaa932804703dae1f82f41b`
- Yeast: `3602a9996e5970a2f1f47962284b457f886b6d8a9636faa6db4b0f887af1f901`

Retromer has 23 cached assertion records but only 11 distinct triples; the refreshed
model has 11 records. Its modification date is unchanged. Cached yeast has four
activity records sharing three IDs, no explicit edges, and three molecule-mediated
connections when records remain distinct. Refreshed yeast has four unique IDs and
three explicit edges. Original model provenance and evidence are retained.
