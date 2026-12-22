"""Command-line interface: `autocv <command>`.

Built with Click. Each command is a function decorated with @main.command();
its options become function arguments. Note that a command's docstring is
also its `--help` text, so internal explanations go in # comments instead.

This module is a thin layer: it parses arguments and calls into
pipeline.py (shared with the HTTP API) and the other modules, which hold the
real logic.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import click

from . import PROJECT_ROOT
from .database import ProfileError, load_profile
from .job import JobError
from .llm import DEFAULT_MODEL, EFFORTS, LLMError
from .log import setup_logging
from .pipeline import rerender, run_build
from .render import RenderError
from .templates import TemplateError, list_templates

# Output convention: a command's *result* (PDF path, template list, validation
# summary) goes to stdout with click.echo, so scripts can rely on it whatever
# the log level. Everything else (progress, warnings, debug detail) goes
# through logging, to stderr and to the run's run.log.
log = logging.getLogger(__name__)

DEFAULT_PROFILE = PROJECT_ROOT / "data" / "profile.yaml"
DEFAULT_OUTPUT = PROJECT_ROOT / "output"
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
    # The env var lets the Docker image default to /in/profile.yaml.
    envvar="AUTOCV_PROFILE",
    show_envvar=True,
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
    # The env var lets the Docker image default to /out.
    envvar="AUTOCV_OUT",
    show_envvar=True,
    help="Folder in which each run gets its own subfolder.",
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
    result = run_build(profile, job, template, model, effort, out, compile_=not no_compile)
    _echo_output(result.output)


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
    _echo_output(rerender(tailored, profile, template, out or tailored.parent, not no_compile))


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


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True, help="Address to listen on.")
@click.option("--port", default=8000, show_default=True, type=int, help="Port to listen on.")
@click.option(
    "--keep-runs/--no-keep-runs",
    default=True,
    show_default=True,
    envvar="AUTOCV_KEEP_RUNS",
    show_envvar=True,
    help="Keep each build's run folder under AUTOCV_OUT, or delete it once "
    "the zip has been sent.",
)
def serve(host: str, port: int, keep_runs: bool) -> None:
    """Run the HTTP API (open /docs in a browser for usage).

    For local use only: the API has no authentication, and every build
    spends money on the configured LLM API key.
    """
    # Imported here: fastapi/uvicorn are an optional extra, and every other
    # command should work without them.
    try:
        import uvicorn

        from .server import create_app
    except ImportError as exc:
        raise click.ClickException(
            "The HTTP API needs the 'server' extra: run `uv sync --extra server` "
            "(or `pip install 'autocv[server]'`)."
        ) from exc
    if host not in {"127.0.0.1", "localhost", "::1"}:
        # Normal inside Docker (0.0.0.0), where the port mapping limits access.
        log.warning(
            "Listening on %s: the API has no authentication, so only publish "
            "this port to your own machine.", host
        )
    log.info("API docs at http://%s:%d/docs", "127.0.0.1" if host == "0.0.0.0" else host, port)
    uvicorn.run(create_app(keep_runs=keep_runs), host=host, port=port)


def _echo_output(path: Path) -> None:
    # The command's result, on stdout (see the output convention above).
    click.echo(f"{'PDF' if path.suffix == '.pdf' else 'TeX'}: {path}")


if __name__ == "__main__":
    main()
