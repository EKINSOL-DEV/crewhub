# Base images are pinned by digest (the tag stays for the reader): a moved tag cannot change what is built. The digests are
# the multi-arch index of each tag; move them on purpose, with scripts/check_dockerfile_pins.py as the guard.
FROM python:3.13-slim@sha256:7c61056e61ac89e852de05f3dc6fa51a6dd2181797bceed46aa725dd7cb2cd3b
COPY --from=ghcr.io/astral-sh/uv:0.12.16@sha256:adc68cd785ca65ea25c0611043b0a00b4ea3a22e1b54102fc084406d888082ee /uv /usr/local/bin/uv
# The container runs with a read-only root filesystem: compile the venv and src at build time.
ENV UV_COMPILE_BYTECODE=1
RUN useradd -u 1000 -m crewhub
WORKDIR /app/services/api
COPY --chown=crewhub:crewhub services/api/pyproject.toml services/api/uv.lock ./
RUN uv sync --locked --no-install-project
COPY --chown=crewhub:crewhub services/api/src ./src
RUN uv sync --locked && .venv/bin/python -m compileall -q src
# config/ holds the seed and link config (added by later tasks); the directory may be empty.
COPY --chown=crewhub:crewhub config /app/config
# The agent skills served by GET /api/skills/{name} (CHL_SKILLS_DIR overrides the path).
COPY --chown=crewhub:crewhub skills /app/skills
# CL-259: the plugins (one folder each, installed by a deploy); CHL_PLUGINS_DIR overrides the path.
COPY --chown=crewhub:crewhub plugins /app/plugins
# Import gate: the package loads from the image layout with no secret or mount present.
RUN .venv/bin/python -c "import crewhub_loops.serve; print('import ok')"
# The slim image has no system zoneinfo: the burn-up's Brussels days come from the `tzdata` package.
RUN .venv/bin/python -c "import zoneinfo; zoneinfo.reset_tzpath(to=[]); zoneinfo.ZoneInfo('Europe/Brussels'); print('tz ok')"
# /state, /data/uploads, /known (CL-962: one small note, compose.local.yaml) and the socket dir are mounts; pre-own them so
# SQLite (WAL) can write and the API never runs as root: a new volume takes the owner of the folder in the image.
RUN mkdir -p /state /data/uploads /known /run/crewhub-loops && chown -R crewhub:crewhub /app /state /data/uploads /known /run/crewhub-loops
USER crewhub
ENV PATH="/app/services/api/.venv/bin:${PATH}"
# nginx reaches the API over the Compose network.
ENV CHL_HOST=0.0.0.0
# CL-859 W3c: no bytecode is ever written at run time (the venv and src were compiled above). A bundled built-in's package is
# pinned by a hash of EVERY file in its folder, so a stray `__pycache__` under /app/plugins would make it not genuine at the next start.
# Set after the compile steps (they must write bytecode); the image's own default, so it holds for every way the image runs.
ENV PYTHONDONTWRITEBYTECODE=1
EXPOSE 8000
# The venv's python directly, not `uv run`: `uv run` re-syncs on start, which a read-only rootfs refuses.
CMD ["python", "-m", "crewhub_loops.serve"]
