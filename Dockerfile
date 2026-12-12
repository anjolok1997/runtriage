# runtriage in a container: core install only (no dbt, Dagster or model SDKs).
#   docker build -t runtriage .
#   docker run --rm -v "$PWD":/work runtriage diagnose --run run.json --no-record
# Add extras at build time, e.g.  docker build --build-arg EXTRAS=mcp,sql -t runtriage .
# Not pinned to a digest: that needs a registry lookup, which has not been done. Before publishing an
# image, pin it:  FROM python:3.12-slim@sha256:<digest from `docker buildx imagetools inspect python:3.12-slim`>
FROM python:3.12-slim

ARG EXTRAS=""
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install ".${EXTRAS:+[$EXTRAS]}" && rm -rf /src

RUN useradd --create-home --uid 1000 runtriage && mkdir /work && chown runtriage /work
USER runtriage
WORKDIR /work

ENTRYPOINT ["runtriage"]
CMD ["--help"]
