"""Command-line interface: `autocv <command>`.

Built with Click. Each command is a function decorated with @main.command();
its options become function arguments. Note that a command's docstring is
also its `--help` text, so internal explanations go in # comments instead.

This module is a thin layer: it parses arguments and calls into the other
modules (database, job, llm, tailor, render), which hold the real logic.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import click

from . import PROJECT_ROOT
from .database import ProfileError, load_profile
from .job import JobError, read_job_description
from .llm import DEFAULT_MODEL, LLMError, get_provider
from .models import Profile, TailoredCV
from .render import RenderError, compile_pdf, render_tex
from .tailor import tailor, validate_tailored
from .templates import Template, TemplateError, get_template, list_templates

DEFAULT_PROFILE = PROJECT_ROOT / "data" / "profile.yaml"
DEFAULT_OUTPUT = PROJECT_ROOT / "output"
EFFORTS = ["low", "medium", "high", "xhigh", "max"]

# Errors we expect in normal use (bad profile, missing file, API problem, LaTeX
# failure). They get a one-line message; anything else is a real bug and is
# allowed to show a full traceback.
_DOMAIN_ERRORS = (ProfileError, JobError, LLMError, RenderError, TemplateError)


class _Group(click.Group):
    """Turns expected domain errors into a clean `Error: ...` and exit code 1."""

    # invoke() runs whichever subcommand was chosen, so wrapping it here
    # covers every command without a try/except in each one.
    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except _DOMAIN_ERRORS as exc:
            # ClickException prints "Error: <message>" and exits with code 1.
            raise click.ClickException(str(exc)) from exc


def _slug(text: str) -> str:
    """Filesystem-friendly name: "ML Engineer (Zurich)" -> "ml-engineer-zurich"."""
    return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower() or "job"


def _template_names() -> list[str]:
    # Read from templates/ when the module loads, so --template only accepts
    # folders that exist, and a new template folder is picked up automatically.
    return [t.name for t in list_templates()]


# Reusable options --------------------------------------------------------------
# An option defined once here can decorate several commands, keeping their
# names, defaults and help text identical.

profile_option = click.option(
    "--profile",
    type=click.Path(path_type=Path, dir_okay=False),
    default=DEFAULT_PROFILE,
    show_default="data/profile.yaml",
    help="Personal YAML database.",
)
template_option = click.option(
    "--template",
    type=click.Choice(_template_names()),
    default="simple",
    show_default=True,
)
no_compile_option = click.option(
    "--no-compile", is_flag=True, help="Write cv.tex only, skip latexmk."
)


def _load_env_file(ctx: click.Context, param: click.Parameter, path: Path | None) -> None:
    # Opt-in only: nothing is loaded unless --env-file is given, so secrets in
    # a .env never reach the process by accident.
    if path is None:
        return
    # Imported here so the dependency is only touched when the option is used.
    from dotenv import load_dotenv

    # override=False: variables already exported in the shell win over the
    # file, matching the usual dotenv convention.
    load_dotenv(path, override=False)


env_file_option = click.option(
    "--env-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    # Eager options are processed before the others, so variables from the
    # file are already set when Click resolves envvar-backed options such as
    # --model (AUTOCV_MODEL). expose_value=False keeps it out of the
    # command's arguments: its only job is the side effect.
    is_eager=True,
    expose_value=False,
    callback=_load_env_file,
    help="Load environment variables (e.g. OPENAI_API_KEY) from this file. "
    "Variables already set in the shell take precedence.",
)


# Commands ----------------------------------------------------------------------


# `main` is the `autocv` command itself (the entry point in pyproject.toml);
# the subcommands below attach to it. cls=_Group adds the error handling.
@click.group(cls=_Group, context_settings={"help_option_names": ["-h", "--help"]})
def main() -> None:
    """Tailor a LaTeX CV to a job description with an LLM."""


@main.command()
@click.option(
    "--job",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
    help="Job description (.pdf or .txt).",
)
@template_option
@click.option(
    "--model",
    envvar="AUTOCV_MODEL",
    default=DEFAULT_MODEL,
    show_default=True,
    show_envvar=True,
    help="provider:model, e.g. anthropic:claude-fable-5-2, openai:<id>, offline.",
)
@click.option(
    "--effort",
    type=click.Choice(EFFORTS, case_sensitive=False),
    default=None,
    help="Reasoning effort (anthropic default: high; openai: model default).",
)
@click.option(
    "--out",
    type=click.Path(file_okay=False, path_type=Path),
    default=DEFAULT_OUTPUT,
    show_default="output/",
)
@no_compile_option
@profile_option
@env_file_option
def build(
    job: Path,
    template: str,
    model: str,
    effort: str | None,
    out: Path,
    no_compile: bool,
    profile: Path,
) -> None:
    """Tailor a CV to a job description and compile it."""
    # 1. Load all inputs first, so a bad profile or file fails before any
    #    (paid) LLM call is made.
    prof = load_profile(profile)
    tmpl = get_template(template)
    job_text = read_job_description(job)
    provider = get_provider(model, profile=prof, effort=effort)

    # 2. Each run gets its own timestamped folder, so earlier CVs are never
    #    overwritten. job.txt records exactly what the model was given.
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = out / f"{_slug(job.stem)}-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "job.txt").write_text(job_text, encoding="utf-8")

    # 3. Ask the LLM. Progress messages go to stderr (err=True) so that stdout
    #    holds only the result path, which is handy in scripts.
    click.echo(f"Tailoring with {provider.name}:{provider.model} ...", err=True)
    cv = tailor(prof, job_text, tmpl, provider)
    # Save the LLM's answer: it can be hand-edited and re-rendered later with
    # `autocv render`, without paying for another LLM call.
    (out_dir / "tailored.json").write_text(cv.model_dump_json(indent=2), encoding="utf-8")

    # 4. Fill the template and compile the PDF.
    _render(cv, prof, tmpl, out_dir, compile_=not no_compile)
    click.echo(f"\nRationale: {cv.rationale}", err=True)


@main.command()
@click.argument("tailored", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@template_option
@click.option(
    "--out",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Output directory [default: next to TAILORED].",
)
@no_compile_option
@profile_option
def render(
    tailored: Path, template: str, out: Path | None, no_compile: bool, profile: Path
) -> None:
    """Re-render an existing tailored.json without calling an LLM.

    Useful after hand-editing tailored.json or changing a template.
    """
    prof = load_profile(profile)
    tmpl = get_template(template)
    cv = TailoredCV.model_validate_json(tailored.read_text(encoding="utf-8"))
    # Re-check ids: the file may have been hand-edited, or the profile changed
    # since it was generated (e.g. an experience id was renamed).
    problems = validate_tailored(cv, prof)
    if problems:
        raise LLMError("tailored.json references unknown data:\n- " + "\n- ".join(problems))
    _render(cv, prof, tmpl, out or tailored.parent, compile_=not no_compile)


@main.command()
def templates() -> None:
    """List available templates."""
    for t in list_templates():
        click.echo(f"{t.name:20} [{t.engine}] {t.description}")


@main.command()
@profile_option
def validate(profile: Path) -> None:
    """Validate the profile database."""
    p = load_profile(profile)
    click.echo(
        f"OK: {p.personal.name} - {len(p.experiences)} experiences, "
        f"{len(p.projects)} projects, {len(p.education)} education entries"
    )


def _render(cv: TailoredCV, profile: Profile, template: Template, out_dir: Path, compile_: bool) -> None:
    """Shared by `build` and `render`: write cv.tex and, unless disabled, cv.pdf."""
    tex = render_tex(cv, profile, template)
    if compile_:
        click.echo(f"PDF: {compile_pdf(tex, template, out_dir)}")
    else:
        out_dir.mkdir(parents=True, exist_ok=True)
        tex_path = out_dir / "cv.tex"
        tex_path.write_text(tex, encoding="utf-8")
        click.echo(f"TeX: {tex_path}")


if __name__ == "__main__":
    main()
