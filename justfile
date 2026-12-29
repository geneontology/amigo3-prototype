default:
    @just --list

fetch:
    uv run amigo3 fetch

build *args:
    uv run amigo3 build {{args}}

# Data for the lean local sequence-search backend (PANTHER + Pfam, about 9 GB), then
# serve with AMIGO3_SEQUENCE_BACKEND=lean AMIGO3_SEQUENCE_DATA=data/sequence-search.
sequence-data *args:
    uv run --extra sequence-search amigo3 fetch-sequence-data {{args}}

solr:
    docker compose up -d

# Alternative when Docker isn't running; requires Java 17+.
solr-local:
    uv run python scripts/solr_local.py start

solr-stop:
    uv run python scripts/solr_local.py stop

# Publish, then delete builds and cores outside retention (see docs/species.md).
publish:
    uv run amigo3 publish
    uv run amigo3 prune --apply

# Embed every GO term, project to 2D and count coverage for the current build (docs/landscape.md).
landscape *args:
    uv run --extra landscape amigo3 landscape {{args}}

# Private settings, Terraform state and releases live outside the checkout.
[positional-arguments]
aws *args:
    uv run python deploy/laptop.py "$@"

# Report old builds and Solr cores; add --apply to delete them.
prune *args:
    uv run amigo3 prune {{args}}

# Local testing includes chat and every feature (the GO Central view); install
# claude-agent-acp as described in README. Pass --profile public to see the default.
serve *args:
    uv run --extra chat --extra sequence-search amigo3 serve --chat-command 'claude-agent-acp' --profile go_central {{args}}

local *args:
    uv run --extra chat --extra sequence-search amigo3 serve --backend duckdb --chat-command 'claude-agent-acp' --profile go_central {{args}}

check:
    uv run ruff check .
    uv run ruff format --check .
    uv run --extra chat --extra sequence-search --extra landscape mypy
    # The chat extra is needed by the auth/private-site chat tests, and sequence-search by the lean backend tests, and landscape by its tests, as in CI.
    uv run --extra chat --extra sequence-search --extra landscape pytest

# Lint the browser scripts. They need no build step; npm is used only for this check.
lint-js:
    npm ci --prefix tests/js --no-audit --no-fund
    npm run --prefix tests/js lint

# Captioned feature tours of a running server: screenshots in docs/images; MP4s and GIFs in showcase/.
showcase *args:
    uv run python scripts/showcase.py {{args}}

# Regenerate raster favicons from web/favicon.svg; requires rsvg-convert and ImageMagick.
[working-directory: 'src/amigo3/web']
favicons:
    rsvg-convert -w 32 favicon.svg -o favicon.png
    rsvg-convert -w 180 -b white favicon.svg -o apple-touch-icon.png
    rsvg-convert -w 192 favicon.svg -o icon-192.png
    rsvg-convert -w 512 favicon.svg -o icon-512.png
    magick -background none -density 384 favicon.svg -define icon:auto-resize=48,32,16 favicon.ico

# A small, reproducible build for docs screenshots (config/demo.yaml): three species,
# all of Rhea, GO-plus, CL, PANTHER, and GO-CAMs/modules/reviews from an AIGR checkout,
# plus its GO landscape.
demo repository:
    uv run amigo3 --data data-demo fetch --config config/demo.yaml
    uv run amigo3 --data data-demo build --config config/demo.yaml --repository {{repository}}
    uv run --extra landscape amigo3 --data data-demo landscape

demo-serve *args:
    uv run --extra chat --extra sequence-search amigo3 --data data-demo serve --backend duckdb --profile go_central {{args}}
