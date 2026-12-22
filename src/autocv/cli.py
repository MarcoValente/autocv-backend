"""Command-line interface: `autocv <command>`.

Built with Click. Each command is a function decorated with @main.command();
its options become function arguments. Note that a command's docstring is
also its `--help` text, so internal explanations go in # comments instead.

This module is a thin layer: it parses arguments and calls into the other
modules (database, job, llm, tailor, render), which hold the real logic.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from pathlib import Path

import click

from . import PROJECT_ROOT
from .database import ProfileError, load_profile
from .job import JobError, read_job_description
from .llm import DEFAULT_MODEL, LLMError, get_provider
from .log import run_log, setup_logging
from .models import Profile, TailoredCV
from .render import RenderError, compile_pdf, render_tex, tailored_profile_yaml
from .tailor import tailor, validate_tailored
from .templates import Template, TemplateError, get_template, list_templates

# Output convention: a command's *result* (PDF path, template list, validation
# summary) goes to stdout with click.echo, so scripts can rely on it whatever
# the log level. Everything else (progress, warnings, debug detail) goes
# through logging, to stderr and to the run's run.log.
log = logging.getLogger(__name__)

DEFAULT_PROFILE = PROJECT_ROOT / "data" / "profile.yaml"
DEFAULT_OUTPUT = PROJECT_ROOT / "output"
EFFORTS = ["low", "medium", "high", "xhigh", "max"]
LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"]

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
            # The traceback is only interesting with -v (or in run.log, where
            # run_log has already recorded it for errors during a run).
            if not getattr(exc, "_autocv_logged", False):
                log.debug("Command failed", exc_info=True)
            # ClickException prints "Error: <message>" and exits with code 1.
            raise click.ClickException(str(exc)) from exc


def _log_level(verbose: bool, quiet: bool) -> int:
    # Flags win over the environment variable, which suits Docker and CI
    # (`-e AUTOCV_LOG_LEVEL=DEBUG`) without changing the command line.
    if verbose and quiet:
        raise click.UsageError("--verbose and --quiet can't be used together.")
    if verbose:
        return logging.DEBUG
    if quiet:
        return logging.WARNING
    name = os.environ.get("AUTOCV_LOG_LEVEL", "INFO").upper()
    if name not in LOG_LEVELS:
        raise click.UsageError(
            f"Invalid AUTOCV_LOG_LEVEL '{name}'. Use one of: {', '.join(LOG_LEVELS)}."
        )
    return getattr(logging, name)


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
@click.option("-v", "--verbose", is_flag=True, help="Show debug messages (timings, tokens, prompts).")
@click.option("-q", "--quiet", is_flag=True, help="Show only warnings and errors.")
def main(verbose: bool, quiet: bool) -> None:
    """Tailor a LaTeX CV to a job description with an LLM.

    Log level: -v / -q, or AUTOCV_LOG_LEVEL (DEBUG, INFO, WARNING, ERROR).
    Each build also writes a detailed run.log into its output folder.
    """
    setup_logging(_log_level(verbose, quiet))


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
    # Everything from here on is also recorded in out_dir/run.log.
    with run_log(out_dir):
        log.debug("Run folder: %s (profile %s, job %s, template %s)", out_dir, profile, job, template)
        (out_dir / "job.txt").write_text(job_text, encoding="utf-8")

        # 3. Ask the LLM.
        log.info("Tailoring with %s:%s ...", provider.name, provider.model)
        cv = tailor(prof, job_text, tmpl, provider)
        # Save the LLM's answer: it can be hand-edited and re-rendered later
        # with `autocv render`, without paying for another LLM call.
        (out_dir / "tailored.json").write_text(cv.model_dump_json(indent=2), encoding="utf-8")

        # 4. Fill the template and compile the PDF.
        _render(cv, prof, tmpl, out_dir, compile_=not no_compile)
        log.info("Rationale: %s", cv.rationale)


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
    """Shared by `build` and `render`: write cv.tex, tailored-profile.yaml and,
    unless disabled, cv.pdf."""
    tex = render_tex(cv, profile, template)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Written before compiling, so it exists even if LaTeX fails.
    yaml_path = out_dir / "tailored-profile.yaml"
    yaml_path.write_text(tailored_profile_yaml(cv, profile), encoding="utf-8")
    log.debug("Wrote %s", yaml_path)
    if compile_:
        click.echo(f"PDF: {compile_pdf(tex, template, out_dir)}")
    else:
        tex_path = out_dir / "cv.tex"
        tex_path.write_text(tex, encoding="utf-8")
        click.echo(f"TeX: {tex_path}")


if __name__ == "__main__":
    main()
