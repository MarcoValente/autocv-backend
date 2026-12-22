# autocv in a container: Python, the app and a minimal TeX Live, so nothing
# but Docker is needed on the host. One image, two uses, normally run through
# docker-compose.yml (see the README):
#
#   docker compose run --rm cli build --job /in/jobs/job.pdf   # CLI
#   docker compose up --build                                  # HTTP API
#
# Secrets are never baked in: Compose passes API keys from .env at run time.

FROM python:3.12-slim-bookworm

# tzdata lets `-e TZ=Europe/Zurich` set the clock used in run folder names
# (the default is UTC).
# TeX: just what the bundled templates use (article class, geometry, enumitem,
# titlesec, xcolor, hyperref, tikz, paracol, Latin Modern and TeX Gyre fonts)
# plus latexmk. A template needing more packages may need extra texlive-*
# packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        latexmk \
        lmodern \
        tex-gyre \
        texlive-fonts-recommended \
        texlive-latex-extra \
        texlive-latex-recommended \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

# Contact icons (fontawesome5). Debian only ships it inside
# texlive-fonts-extra, which adds 1.4 GB; this fetches just the package
# (under 1 MB) from the frozen TeX Live 2022 archive (Debian bookworm's TeX
# Live version), checks it against a pinned SHA-256, and unpacks it into the
# local TeX tree.
ARG FONTAWESOME5_URL=https://ftp.math.utah.edu/pub/tex/historic/systems/texlive/2022/tlnet-final/archive/fontawesome5.tar.xz
ARG FONTAWESOME5_SHA256=4d85aab86f679d360e7c7c812a055d9c03dd658e31bccfca4a97604497b0cc1c
RUN python -c "import hashlib, io, sys, tarfile, urllib.request; \
data = urllib.request.urlopen(sys.argv[1], timeout=120).read(); \
digest = hashlib.sha256(data).hexdigest(); \
sys.exit(f'fontawesome5: checksum mismatch ({digest})') if digest != sys.argv[2] else None; \
tarfile.open(fileobj=io.BytesIO(data)).extractall('/usr/local/share/texmf', filter='data')" \
        "$FONTAWESOME5_URL" "$FONTAWESOME5_SHA256" \
    && rm -rf /usr/local/share/texmf/tlpkg \
    && mktexlsr /usr/local/share/texmf \
    && updmap-sys --enable Map=fontawesome5.map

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
