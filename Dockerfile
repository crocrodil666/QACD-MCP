# QACD-MCP — anonymous MCP lab, streamable HTTP at /mcp
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000 \
    QACD_DATA_DIR=/var/data \
    QACD_MCP_PATH=/mcp \
    QACD_TRANSPORT=streamable-http \
    QACD_STATELESS=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY qacd ./qacd
COPY tests ./tests
COPY README.md ./README.md

RUN mkdir -p /var/data
VOLUME ["/var/data"]

# runs entirely without a model key; Hermes pools simply report no_api_key
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request,os; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT','8000')}/health\").read()"

CMD ["python", "-m", "qacd.server"]
