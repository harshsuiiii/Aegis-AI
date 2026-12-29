ARG NODE=node:24.16.0-bookworm-slim@sha256:2c87ef9bd3c6a3bd4b472b4bec2ce9d16354b0c574f736c476489d09f560a203
ARG PYTHON=python:3.13.5-slim-bookworm@sha256:4c2cf9917bd1cbacc5e9b07320025bdb7cdf2df7b0ceaccb55e9dd7e30987419
FROM ${NODE} AS ui-build
WORKDIR /ui
ENV NEXT_TELEMETRY_DISABLED=1 AEGIS_STANDALONE=1
COPY apps/dashboard/package.json apps/dashboard/pnpm-lock.yaml ./
RUN npm install -g pnpm@11.25.0 && pnpm install --frozen-lockfile
COPY apps/dashboard/ ./
RUN pnpm build

FROM ${NODE} AS dashboard
WORKDIR /ui
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000 AEGIS_PACKAGED=1
COPY --from=ui-build /ui/.next/standalone ./
COPY --from=ui-build /ui/.next/static ./.next/static
USER node
CMD ["node","server.js"]

FROM ${PYTHON} AS python-build
COPY --from=ghcr.io/astral-sh/uv:0.11.23@sha256:d0a0a753ab981624b49c97abc98821c1c09f4ca69d1ef5cee69c501be3d88479 /uv /bin/uv
WORKDIR /srv
COPY pyproject.toml uv.lock ./
COPY packages packages
COPY apps/api apps/api
COPY apps/worker apps/worker
RUN uv sync --locked --no-dev --no-editable --no-cache --no-python-downloads

FROM ${PYTHON} AS backend
WORKDIR /srv
ENV PATH=/srv/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=python-build /srv/.venv .venv
COPY alembic.ini .
COPY packages/core/migrations packages/core/migrations
COPY examples examples
COPY datasets datasets
RUN install -d -o 1000 -g 1000 -m 0700 /private
USER 1000:1000
CMD ["uvicorn","aegis_api.main:create_app","--factory","--host","0.0.0.0","--port","8000","--no-access-log"]
