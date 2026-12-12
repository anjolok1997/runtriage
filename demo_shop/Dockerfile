FROM python:3.12-slim

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
COPY demo_shop ./demo_shop
RUN pip install --no-cache-dir -e . \
    && pip install --no-cache-dir "dbt-core>=1.10" "dbt-duckdb>=1.9" "dbt-postgres>=1.9" "psycopg2-binary>=2.9"

CMD ["python", "demo_shop/up.py"]
