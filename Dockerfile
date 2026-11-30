# StmtForge Cloud – slim production image (website, PWA API, Claude connector).
# Excludes the Streamlit dashboard / Plotly stack, which the cloud never uses.
# syntax=docker/dockerfile:1.7
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY deploy/requirements-cloud.txt .
RUN python -m venv /venv && /venv/bin/pip install -r requirements-cloud.txt
COPY pyproject.toml README.md LICENSE MANIFEST.in ./
COPY src ./src
RUN /venv/bin/pip install --no-deps . \
 && find /venv -name "__pycache__" -prune -exec rm -rf {} + \
 && find /venv -name "tests" -path "*site-packages*" -prune -exec rm -rf {} +

# Card rules come from the public, versioned rules repo (pin with CARDS_REF).
FROM alpine/git:2.47.2 AS cards
ARG CARDS_REF=main
RUN git clone --depth 1 --branch ${CARDS_REF} https://github.com/madhav921/stmtforge-cards-db /cards

FROM python:3.13-slim
LABEL org.opencontainers.image.source="https://github.com/madhav921/Card-Statement-Analyser" \
      org.opencontainers.image.description="StmtForge Cloud" \
      org.opencontainers.image.licenses="MIT"
RUN useradd --system --uid 10001 --home /app stmtforge && mkdir -p /app/data && chown stmtforge /app/data
COPY --from=build /venv /venv
COPY --from=cards /cards/rules/cards /opt/stmtforge/cards
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    STMTFORGE_CARDS_DIR=/opt/stmtforge/cards STMTFORGE_ENV=prod PORT=8000
WORKDIR /app
USER stmtforge
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s \
  CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2).status==200 else 1)"
CMD ["stmtforge-cloud", "serve"]
