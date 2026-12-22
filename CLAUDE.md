# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

Python is managed by `uv` (project pins 3.12; system Python 3.9 is too old for the SDKs).

Dependencies live in `pyproject.toml` with exact pins in `uv.lock` (both committed); add them with `uv add <pkg>`, not by editing files by hand. There is deliberately no `requirements.txt`; generate one with `uv export --format requirements-txt` only if a tool demands it.

```bash
uv sync                                    # install deps
uv run python -m unittest                  # all tests (stdlib unittest, no pytest)
uv run python -m unittest tests.test_pipeline.RenderTests                                   # one class
uv run python -m unittest tests.test_pipeline.RenderTests.test_render_tex_escapes_and_merges_facts  # one test
uv run autocv build --job data/jobs/example-job.txt --model offline --profile data/profile.example.yaml
uv run autocv render output/<run>/tailored.json --template simple   # re-render, no LLM
uv run autocv validate                     # check data/profile.yaml
```

`--model offline` exercises the whole pipeline (render + latexmk) with no API calls; prefer it when testing template or rendering changes. `--no-compile` writes only `cv.tex`, which helps when debugging a template that fails in LaTeX. Compile tests are skipped (`unittest.skipUnless`) if `latexmk` is missing.

Real LLM runs need credentials: `ANTHROPIC_API_KEY` or an `ant auth login` profile for `anthropic:*`, `OPENAI_API_KEY` (plus optional `OPENAI_BASE_URL`) for `openai:*`. Locally they must be exported in the shell; autocv itself never reads `.env` (Docker Compose loads it for the containers). Claude Code's sandbox denies reading `.env` files.

Users run autocv only through Docker (README): `docker compose run --rm cli <command>` for the CLI and `docker compose up` for the API. The uv commands above are the development workflow.

Tests in `tests/test_pipeline.py` assert on content of `data/profile.example.yaml` (e.g. `Acme Analytics AG`, an `&` that must render as `\&`), so editing the example profile can break them.

## Architecture

The CLI (`cli.py`) is a Click group; `cli:main` is the console entry point. Domain exceptions (`ProfileError`, `JobError`, `LLMError`, `RenderError`, `TemplateError`) are converted to a clean `Error: ...` / exit 1 by the `_Group.invoke` override, so commands should raise those rather than printing and exiting. Tests are `unittest.TestCase` classes (shared setup via the `_TempDirMixin` / `_ProfileMixin` mixins in `tests/test_pipeline.py`); CLI tests use `click.testing.CliRunner`.

Pipeline (`pipeline.run_build`, shared by `cli.build` and the HTTP API; `cli.py` stays a thin Click layer): `database.load_profile` (YAML → `Profile`) → `job.read_job_description` (PDF/txt → text) → `tailor.tailor` (LLM → `TailoredCV`) → `pipeline.render_outputs` (`render.render_tex`, `tailored-profile.yaml`, `render.compile_pdf` via latexmk). `pipeline.rerender` backs `autocv render`. Each run gets a fresh `output/<job-stem>-<timestamp>[-N]/` folder (`pipeline._new_run_dir`).

**Core invariant: the LLM chooses and phrases, the profile supplies facts.** `TailoredCV` (in `models.py`) references profile entries only by `id` and carries just wording (headline, summary, bullets, skill grouping, rationale). `render.build_context` merges titles/organizations/dates back in from `Profile`. `tailor.validate_tailored` rejects unknown ids and skills absent from the profile, and `tailor()` retries once with the problems fed back. Keep this separation when adding fields: factual fields belong on profile models, not on `TailoredCV`. The LLM instructions are `tailor.SYSTEM_PROMPT`; `tailor.build_user_prompt` sends the profile as YAML, the job text, and the template's `guidance`. Start there when output quality is off.

**`TailoredCV` is a strict structured-output schema** sent to both Anthropic and OpenAI: every field must be required with no defaults, and no extra keys (`extra="forbid"`). Changing it changes what the providers must return.

**LLM providers** (`llm/`) implement the `Provider` protocol (`generate(system, user, schema) -> BaseModel`) and are selected by a `provider:model` string (`--model`, then `$AUTOCV_MODEL`, then `DEFAULT_MODEL` = `anthropic:claude-opus-5-5`; Click resolves this for the CLI, `llm.resolve_spec` does the same for programmatic callers) in `llm/__init__.get_provider`. Each provider uses its own official SDK with native structured outputs: Anthropic via `client.beta.messages.stream(..., output_format=schema)` with adaptive thinking, `output_config.effort` and the server-side refusal fallback (`fallbacks="default"`) on models listed in `_FALLBACK_MODELS`; OpenAI via `responses.parse(text_format=schema)`. Don't mix SDKs across provider files. `offline` builds a `TailoredCV` from the full profile.

**Templates** are folders in `templates/<name>/` discovered by `templates.py`: `template.tex.j2` (required), `template.yaml` (`description`, `engine`: pdflatex/xelatex/lualatex, `guidance` text that is injected into the LLM prompt — e.g. length limits that keep the layout on one page), and any assets (copied next to the `.tex` before compiling). Jinja uses LaTeX-safe delimiters `((( ))) ((* *)) ((# #))` with `StrictUndefined`. A `finalize` hook LaTeX-escapes every printed string, so templates must not pre-escape; use `|url` inside `\href{}`, `|date` for dates (`2022-01` → `Jan 2022`; other strings unchanged) and `|raw` for intentional LaTeX. Don't write a literal `#))` inside a template comment (it closes the comment early). Bundled: `modern` (default, `templates.DEFAULT_TEMPLATE`; single column, ATS-friendly), `sidebar` (paracol two columns, eso-pic tint), `simple` (plain serif). `modern`/`sidebar` use TeX Gyre Heros and fontawesome5; avoid letter-spacing (`\textls`) in headings, since PDF text extraction (and ATS) then reads "P R O F I L E". `tests.RenderTests.test_every_template_compiles_with_and_without_photo` compiles every template, so a new template is covered automatically.

**Photo**: `Personal.photo` is a path relative to the profile file (`load_profile` makes it absolute; existence isn't checked there). `pipeline.render_outputs` calls `render.copy_photo`, which copies it next to the `.tex` as `photo.<ext>` and passes that name to templates as `photo` (None if unset; missing file or bad type → warning, CV built without it). It is excluded from the LLM prompt and from `tailored-profile.yaml`. The API ignores the profile's path and uses the optional `photo` upload (`run_build(photo=...)`).

**HTTP API** (`server.py`, `autocv serve`): FastAPI app from `create_app(out_root)`; `POST /build` saves the uploads to a temp dir and calls `pipeline.run_build`, then returns the run folder as a zip (`X-Autocv-Run` header names it). With `keep_runs=False` (`serve --no-keep-runs` / `AUTOCV_KEEP_RUNS=false`, set in `docker-compose.yml`) the run folder is built inside the upload temp dir and deleted after zipping. Builds are serialized with a lock because `run.log` is a handler on the shared `autocv` logger. Domain errors map to JSON `{"error"}` via `_ERROR_STATUS` (422 input, 502 LLM, 500 LaTeX). fastapi/uvicorn/python-multipart are the optional `server` extra; the `dev` dependency group includes `autocv[server]` so plain `uv sync`/`uv run` keep them (uv removes extras that aren't requested), and the server tests skip when it's missing. Local use only: no auth; `serve` defaults to 127.0.0.1 and `docker-compose.yml` publishes on localhost only. In Claude Code's sandbox, curl to localhost is blocked; test a running API container from a second container with `--network container:<id>` (the SDKs ship `httpx2`, not `httpx`).

**Docker**: `Dockerfile` (python:3.12-slim + minimal TeX Live (Debian bookworm = TeX Live 2022) + `uv sync --locked --no-dev --extra server`; fontawesome5 is fetched from the frozen TeX Live 2022 archive with a pinned SHA-256 instead of installing the 1.4 GB `texlive-fonts-extra`) keeps the source layout under `/app` because `PROJECT_ROOT` (`src/autocv/__init__.py`) locates `templates/` relative to the source tree; don't switch to a non-editable install without changing that. `AUTOCV_PROFILE=/in/profile.yaml` and `AUTOCV_OUT=/out` set the container defaults. `docker-compose.yml` has two services sharing an `x-autocv` anchor: `autocv-api` (`serve`, `AUTOCV_KEEP_RUNS=false`, no volume) and `cli` (profile `cli`, so `up` skips it; mounts `data/`→`/in:ro`, `output/`→`/out`, `templates/`→`/app/templates:ro`). YAML `<<` merges are shallow, so a service that sets `environment` must repeat `TZ`. `.dockerignore` keeps `.env*`, `data/profile.yaml`, `data/jobs/*` and `output/` out of the build context. Inside Claude Code's sandbox, a plain `docker build .` fails (BuildKit `lstat`s the sandbox-protected `.env`) and the Docker CLI can't fetch registry tokens; pre-pull the base images through the daemon (`docker pull python:3.12-slim-bookworm`, `docker pull ghcr.io/astral-sh/uv:0.14.0`), copy the git-visible files to a staging folder (`git ls-files -co --exclude-standard | COPYFILE_DISABLE=1 tar -c -T - | tar -x -C $TMPDIR/autocv-ctx`) and build from it (`docker build -t autocv $TMPDIR/autocv-ctx`). Run the tests in the image with `docker run --rm --entrypoint python autocv -m unittest`.

## Conventions

- Tests use stdlib `unittest` (not pytest) and CLIs use Click (not argparse); this is the user's preference.
- In `cli.py`, a command's docstring is its `--help` text: keep docstrings user-facing and put implementation notes in `#` comments.
- Output: a command's result (PDF path, template list, validate summary) goes to stdout with `click.echo`; everything else uses `logging` via a module-level `log = logging.getLogger(__name__)`, never `print`. Only the `autocv` logger is configured (`log.setup_logging`), not the root logger. INFO is for progress the user wants by default, DEBUG for detail (timings, tokens, prompts, LaTeX output). `log.run_log` adds a DEBUG file handler writing `run.log` into the run folder.
- Code is commented to explain *why* (design choices, non-obvious API or LaTeX behaviour), not to restate lines. Keep new code consistent with that.

## Data

- Personal data is gitignored: `data/profile.yaml` (the user's real database) and everything in `data/jobs/` except `example-job.txt`. The committed fictional examples (`data/profile.example.yaml`, `data/jobs/example-job.txt`) are what tests use. Never copy real profile content into committed files.
- Run outputs go to `output/<job-stem>-<timestamp>/` (gitignored): `job.txt`, `tailored.json` (the LLM's answer, re-renderable with `autocv render`), `tailored-profile.yaml` (facts merged with the LLM's wording via `render.tailored_profile`, which reuses `build_context`; written by both `build` and `render`), `cv.tex`, `cv.pdf`, `run.log` (DEBUG log including full prompts, so it contains personal data).
