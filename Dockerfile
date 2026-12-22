# autocv in a container: Python, the app and a minimal TeX Live, so nothing
# but Docker is needed on the host. One image, two uses:
#
#   docker build -t autocv .
#   # CLI
#   docker run --rm -e OPENAI_API_KEY -v ./in:/in:ro -v ./output:/out \
#       autocv build --job /in/job.pdf --model openai:<model-id>
#   # HTTP API (see docker-compose.yml)
#   docker run --rm -p 127.0.0.1:8000:8000 -v ./output:/out autocv serve --host 0.0.0.0
#
# Secrets are never baked in: pass API keys at run time (-e / --env-file).

FROM python:3.12-slim-bookworm

# tzdata lets `-e TZ=Europe/Zurich` set the clock used in run folder names
# (the default is UTC).
# TeX: just what the bundled templates use (article class, geometry, enumitem,
# titlesec, xcolor, hyperref, Latin Modern fonts) plus latexmk. A template
# needing more packages may need texlive-full or extra texlive-* packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        latexmk \
        lmodern \
        texlive-fonts-recommended \
        texlive-latex-extra \
        texlive-latex-recommended \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

# Same uv as used for development; it installs the exact versions in uv.lock.
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first, in their own layer: code changes then rebuild in
# seconds instead of reinstalling every package.
COPY pyproject.toml uv.lock ./
# The `server` extra adds the HTTP API (fastapi, uvicorn).
RUN uv sync --locked --no-dev --extra server --no-install-project

# The app keeps its source layout under /app, because autocv finds its
# templates relative to the source tree (PROJECT_ROOT in src/autocv/__init__.py).
# data/ only holds the fictional examples (see .dockerignore); with tests/
# they let the test suite run inside the image.
COPY src ./src
COPY templates ./templates
COPY data ./data
COPY tests ./tests
RUN uv sync --locked --no-dev --extra server

# Run as an unprivileged user. /in is where users mount their inputs, /out
# where run folders are written.
RUN useradd --create-home --uid 1000 autocv \
    && mkdir -p /in /out \
    && chown autocv:autocv /out
USER autocv

ENV PATH="/app/.venv/bin:$PATH" \
    AUTOCV_PROFILE=/in/profile.yaml \
    AUTOCV_OUT=/out

EXPOSE 8000
ENTRYPOINT ["autocv"]
CMD ["--help"]
