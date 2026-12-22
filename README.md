# autocv

Tailor a LaTeX CV to a job description. You keep all your experience in one
YAML database; an LLM (Claude, OpenAI, or any OpenAI-compatible model) picks
and rephrases the relevant parts for a given job, and the result is rendered
into one of your LaTeX templates and compiled to PDF.

The LLM never supplies facts: it only chooses entries from your database (by
`id`) and rewords their bullets. Titles, employers and dates are always taken
from your database, and any reference to an entry or skill that isn't there is
rejected.

autocv runs in Docker: the image bundles Python, autocv and TeX Live, so
Docker (with Compose, included in Docker Desktop) is all you need. It can be
used two ways: as a command-line tool, one run per command, or as a small
local web API.

## Setup

```bash
cp data/profile.example.yaml data/profile.yaml   # then fill in your data
docker compose build
docker compose run --rm cli validate              # check your profile
```

Put your API keys in a `.env` file in the project folder (it is gitignored):

```bash
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...
# optional: OPENAI_BASE_URL=... for an OpenAI-compatible server,
#           AUTOCV_MODEL=... to change the default model
```

Docker Compose reads `.env` and passes the keys to the container at run time;
they are never built into the image. Only the key for the provider you use is
needed. Claude's browser sign-in (`ant auth login`) doesn't work in a
container, so Claude needs `ANTHROPIC_API_KEY`.

## Your profile database

`data/profile.yaml` holds everything the LLM can use. Put more in it than fits
on one CV: the point is to let the model choose.

- Each experience, project and education entry needs a unique `id`.
- `highlights` are candidate bullets; `description` is free-text context the
  model may draw extra details from.
- Only facts written here can appear on a generated CV.

See `data/profile.example.yaml` for the full format. Your profile and any job
descriptions you put in `data/jobs/` are gitignored, so they stay private.

## Command line

Run commands with `docker compose run --rm cli <command>` from the project
folder. The container sees your `data/` folder as `/in` and writes results to
`output/`, so put job descriptions in `data/jobs/` and refer to them as
`/in/jobs/<file>`:

```bash
# Tailor + compile (default model: anthropic:claude-opus-5-5)
docker compose run --rm cli build --job /in/jobs/job.pdf

# Choose model / template / effort (effort: low|medium|high|xhigh|max)
docker compose run --rm cli build --job /in/jobs/job.pdf --model anthropic:claude-fable-5-2 --effort high
docker compose run --rm cli build --job /in/jobs/job.pdf --model openai:<model-id>
docker compose run --rm cli build --job /in/jobs/job.pdf --template sidebar

# No LLM: full profile verbatim (for template development, no cost)
docker compose run --rm cli build --job /in/jobs/job.pdf --model offline

# Write only cv.tex, skip LaTeX (for debugging a template)
docker compose run --rm cli build --job /in/jobs/job.pdf --no-compile

# Re-render after hand-editing tailored.json or changing the template
docker compose run --rm cli render /out/<run>/tailored.json --template sidebar

docker compose run --rm cli templates   # list templates
docker compose run --rm cli build -h    # all options

# More or less output (global options go before the command)
docker compose run --rm cli -v build --job /in/jobs/job.pdf   # debug: timings, tokens, full prompts
docker compose run --rm cli -q build --job /in/jobs/job.pdf   # warnings and errors only
```

To save typing, define an alias (it works from inside the project folder):
`alias autocv='docker compose run --rm cli'`, then `autocv build --job /in/jobs/job.pdf`.

- `data/profile.yaml` is the default profile; pass `--profile /in/other.yaml`
  for another file in `data/`.
- The job description can be a `.pdf` with a text layer or a `.txt` file
  (scanned PDFs need OCR first).
- The result is printed on stdout as a path inside the container:
  `/out/<run>/cv.pdf` is `output/<run>/cv.pdf` on your machine. Progress
  messages go to stderr; the default level is INFO; use `-v`, `-q` or
  `AUTOCV_LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, `ERROR`) to change it.
- Run folder names use UTC unless you set `TZ` in `.env`, e.g. `TZ=Europe/Zurich`.
- After changing the code (or pulling updates), rebuild with
  `docker compose build`.
- On Linux, add `--user "$(id -u):$(id -g)"` after `run` so the output files
  belong to you.

Each run writes `output/<job>-<timestamp>/` with:

- `job.txt`: the text the model was given
- `tailored.json`: the model's answer, including a `rationale` explaining its
  choices and any gaps versus the job. You can edit it and re-render.
- `tailored-profile.yaml`: the tailored CV as one readable file: the selected
  entries with their titles, organizations and dates, the rewritten bullets,
  skill groups and the rationale. It mirrors exactly what the PDF shows.
- `cv.tex` and `cv.pdf` (plus `photo.<ext>` when the CV has a photo)
- `run.log`: a detailed (DEBUG) log of the run, whatever the console level:
  timings, token usage, LaTeX output, and the full prompts and model replies.
  Like everything in `output/`, it contains your personal data.

## Templates and photo

Choose a layout with `--template` (`docker compose run --rm cli templates`
lists them):

- `modern` (default): single column, sans-serif, contact icons, optional
  photo in the header. Applicant-tracking systems (the software behind most
  online job portals) read it reliably, so it's the safe choice for portals.
- `sidebar`: two columns with a tinted sidebar holding the photo, contact
  details, skills and languages. More visual; some tracking systems read
  two-column PDFs out of order, so prefer it for CVs sent to a person.
- `simple`: the original plain serif layout, no icons or photo.

Each template tells the LLM how much text fits (e.g. shorter bullets for the
narrower `sidebar` column), so tailor for the template you'll use: switching
templates later with `render` keeps the same wording.

To add a photo, put the image (`.jpg`, `.png` or `.pdf`) in `data/` and name
it in your profile, relative to the profile file:

```yaml
personal:
  name: ...
  photo: photo.jpg
```

Image files in `data/` are gitignored. The photo is shown by `modern` and
`sidebar` as a circle (any aspect ratio works; the centre is kept), and is
never sent to the LLM. If the file is missing, autocv warns and builds the CV
without it. Dates written as `2022-01` are printed as `Jan 2022`.

## HTTP API

A small web API (FastAPI) that takes the same inputs as `build` and returns
the run folder as a zip. It is meant for **local use only**: there is no
authentication, and every request spends money on your API key. Start it
with:

```bash
docker compose up --build
```

Then open <http://127.0.0.1:8000/docs> for interactive documentation, or:

```bash
curl -F profile=@data/profile.yaml -F job=@data/jobs/job.pdf \
     -F model=openai:<model-id> -o cv.zip http://127.0.0.1:8000/build
```

`POST /build` form fields: `profile` (YAML file) and `job` (`.pdf`/`.txt`)
are required; `photo` (`.jpg`/`.png`/`.pdf`), `template`, `model`, `effort`
and `compile` (`false` returns `cv.tex` only) are optional and default to the
same values as the command line. The server can't see files next to your
profile, so a photo must be uploaded (`-F photo=@data/photo.jpg`); the
profile's `photo:` entry is ignored. Errors come back as JSON `{"error": "..."}` with status 422 (bad
input), 502 (LLM API problem) or 500 (LaTeX failure). Builds run one at a
time; a high-effort build can take minutes, so give your client a long
timeout.

The zip is the result: the server deletes each run folder once its zip has
been sent (`AUTOCV_KEEP_RUNS=false` in `docker-compose.yml`). To keep runs in
`output/` as well, set it to `"true"` and uncomment the `volumes` entry there.
The port is published on 127.0.0.1 only, so other machines can't reach it.

## Adding a template

Create `templates/<name>/template.tex.j2`, plus optionally:

- `template.yaml` with a `description`, the LaTeX `engine` (`pdflatex`,
  `xelatex` or `lualatex`), and `guidance`: instructions sent to the LLM, e.g.
  length limits that keep this layout on one page.
- any `.cls`, font or image files the template needs.

Jinja2 uses LaTeX-safe delimiters: `((( value )))`, `((* if ... *))`,
`((# comment #))`. Values are LaTeX-escaped automatically; use
`((( url | url )))` inside `\href{}` and `((( job.start | date )))` for
`Jan 2022`-style dates. `photo` holds the photo's file name (or is empty), for
`\includegraphics{((( photo )))}`. See `templates/simple/` for a minimal
example and `templates/modern/` for icons and the photo.

The `cli` service reads `templates/` straight from the project folder, so a
new or edited template works with `--template <name>` right away (try it with
`--model offline`). The API uses the templates built into the image: run
`docker compose up --build` to pick up changes. The image includes only the
TeX packages the bundled templates need; a template using other packages may
need more `texlive-*` packages in the `Dockerfile`.

## Development

Working on autocv's code is faster without Docker. You need
[uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for the project) and,
for PDF output, a TeX distribution with `latexmk` (e.g. MacTeX). With a
smaller one such as BasicTeX, add the packages the templates use:
`tlmgr install latexmk tex-gyre fontawesome5 paracol eso-pic pgf microtype enumitem titlesec`.

```bash
uv sync                                                      # install dependencies
uv run python -m unittest                                    # all tests
uv run python -m unittest tests.test_pipeline.RenderTests    # one class
uv run autocv build --job data/jobs/example-job.txt --model offline --profile data/profile.example.yaml
uv run autocv serve                                          # the API, keeping runs in output/
```

Locally, API keys must be exported in your shell (`export OPENAI_API_KEY=...`),
and `ant auth login` works for Claude. Tests use the fictional example profile
and the `offline` model, so they need no API key; tests that compile PDFs are
skipped if `latexmk` is missing. To run them in the image instead:
`docker compose run --rm --entrypoint python cli -m unittest`.

Dependencies are declared in `pyproject.toml` and pinned in `uv.lock`, which
the Docker build also uses; add new ones with `uv add <package>`.
