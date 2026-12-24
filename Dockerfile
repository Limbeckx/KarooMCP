FROM python:3.12.8-alpine3.21 AS builder
WORKDIR /app
RUN pip install --no-cache-dir 'uv==0.14.0'
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
ENV UV_PROJECT_ENVIRONMENT=/venv
RUN uv sync --frozen --no-dev --no-editable --python /usr/local/bin/python

FROM python:3.12.8-alpine3.21
RUN addgroup -S app && adduser -S -G app -h /app app
COPY --from=builder /venv /venv
WORKDIR /app
RUN mkdir /app/data && chown app:app /app/data
USER app
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 HAMMERHEAD_HOST=0.0.0.0 HAMMERHEAD_PORT=3001 HAMMERHEAD_DATA_DIR=/app/data
EXPOSE 3001
VOLUME ["/app/data"]
ENTRYPOINT ["hammerhead-karoo-mcp"]
