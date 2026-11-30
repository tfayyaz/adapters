# Agent container: clients for every DAB engine, in place of DAB's list_db / query_db /
# execute_python tools. PostgreSQL and MongoDB run as their own read-only services
# (docker-compose.yaml); SQLite and DuckDB files are mounted read-only under /data.
# Python and client versions follow DAB's environment.yaml (python 3.12, duckdb 1.3.1,
# pandas 2.3.0, psycopg2 2.9.9, pyarrow 22.0.0, pymongo 4.13.2).
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ARG TARGETARCH
ENV DEBIAN_FRONTEND=noninteractive
RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
      amd64) duck=amd64; mongo=x64 ;; \
      arm64) duck=arm64; mongo=arm64 ;; \
      *) echo "unsupported architecture ${TARGETARCH}"; exit 1 ;; \
    esac; \
    apt-get update && apt-get install -y --no-install-recommends \
      sqlite3 postgresql-client curl ca-certificates unzip bash procps; \
    rm -rf /var/lib/apt/lists/*; \
    curl -fsSL -o /tmp/duckdb.zip "https://github.com/duckdb/duckdb/releases/download/v1.3.1/duckdb_cli-linux-${duck}.zip"; \
    unzip -q /tmp/duckdb.zip -d /usr/local/bin && rm /tmp/duckdb.zip; \
    curl -fsSL "https://downloads.mongodb.com/compass/mongosh-2.3.8-linux-${mongo}.tgz" | tar xz -C /tmp; \
    mv /tmp/mongosh-2.3.8-linux-${mongo}/bin/* /usr/local/bin/ && rm -rf /tmp/mongosh-*; \
    pip install --no-cache-dir psycopg2-binary==2.9.9 pymongo==4.13.2 duckdb==1.3.1 pandas==2.3.0 pyarrow==22.0.0
WORKDIR /app
