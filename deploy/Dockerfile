# Install dependencies on the build runner, never on the serving EC2 host. Each one has a
# linux/amd64 wheel or is pure Python, so this needs no compiler. If one comes to need a
# toolchain, take it from an image pinned like these.
# Images are pinned by digest; docs/deployment.md says how to update them. uv is the
# version CI uses.
FROM ghcr.io/astral-sh/uv:0.12.3@sha256:2d890623d310b57771ce840f0da5eed5fc6d657da05ffaa45d82797b53fa3abc AS uv
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS base

FROM base AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy
WORKDIR /opt/amigo3
COPY pyproject.toml uv.lock README.md ./
COPY src/ src/
COPY schema/ schema/
COPY docs/ docs/
RUN uv sync --frozen --no-dev --no-editable --extra chat --extra sequence-search

FROM base
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libxrender1 libxext6 libexpat1 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home amigo3
COPY --from=build /opt/amigo3/.venv /opt/amigo3/.venv
ENV PATH="/opt/amigo3/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
# Fail the image build if API imports need a missing runtime library.
RUN python -c "import amigo3.api"
CMD ["amigo3", "--data", "/data", "serve", "--host", "0.0.0.0", "--solr", "http://solr:8983/solr"]
