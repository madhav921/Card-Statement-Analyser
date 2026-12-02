FROM apify/actor-python:3.13
COPY deploy/requirements-cloud.txt /tmp/req.txt
RUN pip install --no-cache-dir -r /tmp/req.txt "apify>=3.0" \
 && git clone --depth 1 https://github.com/madhav921/stmtforge-cards-db /opt/cards
COPY pyproject.toml README.md LICENSE MANIFEST.in ./
COPY src ./src
RUN pip install --no-cache-dir --no-deps .
ENV STMTFORGE_CARDS_DIR=/opt/cards/rules/cards
RUN useradd --system --uid 10001 stmtforge
USER stmtforge
CMD ["python", "-m", "stmtforge.mcp.apify_main"]
