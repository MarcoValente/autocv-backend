# AutomaticCV

Tailor a LaTeX CV to a job description. You keep all your experience in one
YAML database; an LLM (Claude, OpenAI, or any OpenAI-compatible model) picks
and rephrases the relevant parts for a given job, and the result is rendered
into one of your LaTeX templates and compiled to PDF.

The LLM never supplies facts: it only chooses entries from your database (by
`id`) and rewords their bullets. Titles, employers and dates are always taken
from your database, and any reference to an entry or skill that isn't there is
rejected.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and a TeX distribution with `latexmk`
(e.g. MacTeX). uv installs the right Python version (3.12) for the project.

```bash
uv sync
cp data/profile.example.yaml data/profile.yaml   # then fill in your data
uv run autocv validate
```

Commands below use `uv run`. Alternatively, activate the environment once per
terminal with `source .venv/bin/activate` and drop the `uv run` prefix. Without
uv, `pip install -e .` also works (dependencies are declared in
`pyproject.toml`; there is no `requirements.txt`).

Credentials:

- Claude: `ant auth login` (browser sign-in), or set `ANTHROPIC_API_KEY`.
- OpenAI: set `OPENAI_API_KEY`. For an OpenAI-compatible server (e.g. a local
  model), also set `OPENAI_BASE_URL`.

Variables must be exported (`export OPENAI_API_KEY=...`), or `autocv` won't
see them. To keep keys in a file instead, pass it explicitly:
`autocv build --env-file .env ...`. No file is loaded unless you ask, and
variables already exported in the shell take precedence over the file.
`.env` is gitignored.

## Your profile database

`data/profile.yaml` holds everything the LLM can use. Put more in it than fits
on one CV: the point is to let the model choose.

- Each experience, project and education entry needs a unique `id`.
- `highlights` are candidate bullets; `description` is free-text context the
  model may draw extra details from.
- Only facts written here can appear on a generated CV.

See `data/profile.example.yaml` for the full format. Your profile and any job
descriptions you put in `data/jobs/` are gitignored, so they stay private.

## Usage

```bash
# Tailor + compile (default model: anthropic:claude-opus-5-5)
uv run autocv build --job path/to/job.pdf

# Choose model / template / effort (effort: low|medium|high|xhigh|max)
uv run autocv build --job job.pdf --model anthropic:claude-fable-5-2 --effort high
uv run autocv build --job job.pdf --model openai:<model-id>
uv run autocv build --job job.pdf --template simple

# No LLM: full profile verbatim (for template development, no cost)
uv run autocv build --job job.pdf --model offline

# Write only cv.tex, skip LaTeX (for debugging a template)
uv run autocv build --job job.pdf --no-compile

# Re-render after hand-editing tailored.json or changing the template
uv run autocv render output/<run>/tailored.json --template simple

uv run autocv templates   # list templates
uv run autocv validate    # check data/profile.yaml
uv run autocv build -h    # all options

# More or less output (global options go before the command)
uv run autocv -v build --job job.pdf   # debug: timings, tokens, full prompts
uv run autocv -q build --job job.pdf   # warnings and errors only
```

Set `AUTOCV_MODEL` to change the default model. The job description can be a
`.pdf` with a text layer or a `.txt` file (scanned PDFs need OCR first).

The result (the PDF path) is printed on stdout; progress messages go to stderr.
The default level is INFO; use `-v`, `-q` or `AUTOCV_LOG_LEVEL`
(`DEBUG`, `INFO`, `WARNING`, `ERROR`) to change it.

Each run writes `output/<job>-<timestamp>/` with:

- `job.txt`: the text the model was given
- `tailored.json`: the model's answer, including a `rationale` explaining its
  choices and any gaps versus the job. You can edit it and re-render.
- `tailored-profile.yaml`: the tailored CV as one readable file: the selected
  entries with their titles, organizations and dates, the rewritten bullets,
  skill groups and the rationale. It mirrors exactly what the PDF shows.
- `cv.tex` and `cv.pdf`
- `run.log`: a detailed (DEBUG) log of the run, whatever the console level:
  timings, token usage, LaTeX output, and the full prompts and model replies.
  Like everything in `output/`, it contains your personal data.

## Docker

The image bundles Python, autocv and a minimal TeX Live, so Docker is all you
need. Build it once:

```bash
docker build -t autocv .
```

Put your inputs in a folder (here `./in`, holding `profile.yaml` and the job
ad), and get each run folder back in `./output`:

```bash
docker run --rm \
  -e OPENAI_API_KEY \
  -v "$PWD/in:/in:ro" -v "$PWD/output:/out" \
  autocv build --job /in/job.pdf --model openai:<model-id>
```

- `/in/profile.yaml` is the default profile inside the container (`AUTOCV_PROFILE`);
  pass `--profile /in/other.yaml` to use another file.
- Run folders are written to `/out` (`AUTOCV_OUT`), with the same files as a
  local run (`cv.pdf`, `tailored.json`, `tailored-profile.yaml`, `run.log`, ...).
- API keys are passed at run time, never built into the image: `-e OPENAI_API_KEY`
  / `-e ANTHROPIC_API_KEY` forward them from your shell, or use Docker's own
  `--env-file .env`. `ant auth login` (browser sign-in) doesn't work in a
  container, so Claude needs `ANTHROPIC_API_KEY` there.
- `-e AUTOCV_LOG_LEVEL=DEBUG` for more output; `-e TZ=Europe/Zurich` for local
  time in run folder names (the default is UTC).
- On Linux, add `--user "$(id -u):$(id -g)"` so the output files belong to you.
- Every other command works the same way, e.g. `docker run --rm autocv templates`.

The image includes only the TeX packages the bundled templates need; a new
template using other packages may need more `texlive-*` packages in the
`Dockerfile`.

## HTTP API

`autocv serve` runs a small web API (FastAPI) that takes the same inputs as
`build` and returns the run folder as a zip. It is meant for **local use
only**: there is no authentication, and every request spends money on the
server's API key.

With Docker Compose (reads API keys from `.env`). The zip is the result: the
Compose setup sets `AUTOCV_KEEP_RUNS=false`, so each run folder is deleted
once its zip has been sent. To keep runs in `./output` instead, set it to
`"true"` and uncomment the `volumes` entry in `docker-compose.yml`:

```bash
docker compose up --build
```

Or without Docker: `uv run autocv serve` (needs the `server` extra, which
`uv sync` installs for development; elsewhere `pip install 'autocv[server]'`).
It keeps every run folder in `output/` unless you pass `--no-keep-runs` (or
set `AUTOCV_KEEP_RUNS=false`).

Then open <http://127.0.0.1:8000/docs> for interactive documentation, or:

```bash
curl -F profile=@data/profile.yaml -F job=@job.pdf \
     -F model=openai:<model-id> -o cv.zip http://127.0.0.1:8000/build
```

`POST /build` form fields: `profile` (YAML file) and `job` (`.pdf`/`.txt`)
are required; `template`, `model`, `effort` and `compile` (`false` returns
`cv.tex` only) are optional and default to the same values as the CLI.
Errors come back as JSON `{"error": "..."}` with status 422 (bad input), 502
(LLM API problem) or 500 (LaTeX failure). Builds run one at a time; a high-effort
build can take minutes, so give your client a long timeout.

## Adding a template

Create `templates/<name>/template.tex.j2`, plus optionally:

- `template.yaml` with a `description`, the LaTeX `engine` (`pdflatex`,
  `xelatex` or `lualatex`), and `guidance`: instructions sent to the LLM, e.g.
  length limits that keep this layout on one page.
- any `.cls`, font or image files the template needs.

Jinja2 uses LaTeX-safe delimiters: `((( value )))`, `((* if ... *))`,
`((# comment #))`. Values are LaTeX-escaped automatically; use
`((( url | url )))` inside `\href{}`. The new folder is picked up by
`--template <name>` automatically. See `templates/simple/` for a complete
example.

## Development

```bash
uv run python -m unittest                                    # all tests
uv run python -m unittest tests.test_pipeline.RenderTests    # one class
```

Tests use the fictional example profile and the `offline` model, so they need
no API key. Tests that compile PDFs are skipped if `latexmk` is missing.
