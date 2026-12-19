# AutomaticCV

Tailor a LaTeX CV to a job description. You keep all your experience in one
YAML database; an LLM (Claude, OpenAI, or any OpenAI-compatible model) picks
and rephrases the relevant parts for a given job, and the result is rendered
into one of your LaTeX templates and compiled to PDF.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and a TeX distribution with `latexmk`
(e.g. MacTeX).

```bash
uv sync
cp data/profile.example.yaml data/profile.yaml   # then fill in your data
uv run autocv validate
```

Credentials:

- Claude: `ant auth login` (browser sign-in), or set `ANTHROPIC_API_KEY`.
- OpenAI: set `OPENAI_API_KEY`. For an OpenAI-compatible server (e.g. a local
  model), also set `OPENAI_BASE_URL`.

## Usage

```bash
# Tailor + compile (default model: anthropic:claude-opus-5-5)
uv run autocv build --job path/to/job.pdf

# Choose model / template / effort
uv run autocv build --job job.pdf --model anthropic:claude-fable-5-2 --effort high
uv run autocv build --job job.pdf --model openai:<model-id>
uv run autocv build --job job.pdf --template simple

# No LLM: full profile verbatim (for template development)
uv run autocv build --job job.pdf --model offline

# Re-render after hand-editing tailored.json or changing the template
uv run autocv render output/<run>/tailored.json --template simple

uv run autocv templates   # list templates
```

Set `AUTOCV_MODEL` to change the default model. Each run writes
`output/<job>-<timestamp>/` with `job.txt`, `tailored.json`, `cv.tex` and
`cv.pdf`. `tailored.json` includes a `rationale` explaining the model's choices
and gaps versus the job.

## Adding a template

Create `templates/<name>/template.tex.j2` (plus optional `template.yaml` and any
`.cls`/font/image files). Jinja2 uses LaTeX-safe delimiters:
`((( value )))`, `((* if ... *))`, `((# comment #))`. Values are LaTeX-escaped
automatically; use `((( url | url )))` inside `\href{}`. See `templates/simple/`.
