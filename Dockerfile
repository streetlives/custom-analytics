# STREET-37: container image for the private-subnet AWS Fargate deployment.
#
# Runs uvicorn directly: no Proximo SOCKS wrapper (the task gets its own
# egress path), no `fastapi run` (that CLI is a dev convenience from
# fastapi[standard] and adds nothing in production).
#
# psycopg2-binary is used instead of psycopg2: the Fargate image has no
# Heroku-provided libpq to build against, and the binary wheel works on
# both slim containers and the Heroku buildpack. Verified TLS comes from
# libpq's sslmode=verify-full (see db.py) + the ca-certificates installed
# below, which the RDS Proxy's public ACM chain and Google's APIs both
# chain to.
FROM python:3.12-slim

# ca-certificates: required for verified TLS to the RDS Proxy (public ACM
# chain) and to Google APIs. curl is for local smoke/debug only.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies first so Docker layer-caches them independently of
# application code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Application code. .dockerignore keeps credentials, CSVs, the venv, tests
# and the Heroku-only Proximo/Dante files out of the image.
COPY db.py ga4.py main.py metrics.py ./
COPY static ./static

# Run as an unprivileged user; -u lets Kubernetes-style runAsNonRoot /
# Fargate task-role checks pass without a fixed uid assumption.
RUN useradd --system --create-home --uid 10001 analytics
USER 10001

EXPOSE 8000

# healthz does not touch Postgres or Google, so the container reports
# healthy as soon as the app process is up.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
