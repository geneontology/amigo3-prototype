"""AmiGO 3: integration, search projections, and generic faceting."""

import os

__version__ = "0.1.0"
# The public source repository that pages link to.
REPOSITORY = os.environ.get("AMIGO3_REPOSITORY_URL") or "https://github.com/geneontology/amigo3-prototype"
BRANCH = "main"
