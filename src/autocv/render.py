"""Render a TailoredCV into a template and compile it to PDF.

Two steps:
1. render_tex: fill the Jinja2 template with the CV data -> LaTeX source.
2. compile_pdf: run latexmk on that source -> PDF.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import time
from pathlib import Path

import jinja2
import yaml
from markupsafe import Markup

from .models import Profile, TailoredCV
from .templates import TEMPLATE_FILE, Template

log = logging.getLogger(__name__)

# Characters with special meaning in LaTeX, and how to print them literally.
# Without this, "R&D" or "50%" in the profile would break compilation
# (& is a table column separator, % starts a comment).
_LATEX_SPECIALS = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
# One regex matching any of those characters. Replacing in a single pass
# matters: replacing "\" first and then "{" one by one would mangle the braces
# of the "\textbackslash{}" just inserted.
_LATEX_RE = re.compile("|".join(re.escape(k) for k in _LATEX_SPECIALS))


class RenderError(Exception):
    """The template failed to render or LaTeX failed to compile."""


def latex_escape(value: str) -> str:
    """Make arbitrary text safe to print inside a LaTeX document."""
    return _LATEX_RE.sub(lambda m: _LATEX_SPECIALS[m.group()], value)


def _finalize(value):
    # Jinja calls this on every ((( ... ))) result just before printing it.
    # Every string printed by a template is escaped, except values already
    # marked safe (via the `url` or `raw` filters). Doing it here means template
    # authors can't forget to escape something.
    if value is None:
        return ""
    if isinstance(value, Markup):
        return value
    if isinstance(value, str):
        return latex_escape(value)
    return value


def _url(value: str | None) -> Markup:
    """For \\href{...}{}: hyperref takes URLs mostly raw; only % and # need escaping."""
    if not value:
        return Markup("")
    return Markup(value.replace("%", r"\%").replace("#", r"\#"))


def _strip_scheme(value: str | None) -> str:
    """Display form of a URL: "https://www.example.com/" -> "example.com"."""
    return re.sub(r"^https?://(www\.)?", "", value or "").rstrip("/")


def make_env(template_dir: Path) -> jinja2.Environment:
    """Create a Jinja2 environment configured for writing LaTeX."""
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(template_dir)),
        # Jinja's default {{ }} / {% %} / {# #} clash with LaTeX, which uses
        # braces everywhere and % for comments. These parenthesis-based
        # delimiters almost never appear in real LaTeX.
        block_start_string="((*",
        block_end_string="*))",
        variable_start_string="(((",
        variable_end_string=")))",
        comment_start_string="((#",
        comment_end_string="#))",
        line_statement_prefix=None,
        # Remove the newline/indentation left behind by ((* if *)) / ((* for *))
        # lines, so the generated .tex has no stray blank lines (which LaTeX
        # would treat as paragraph breaks).
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        # A typo like ((( persnal.name ))) raises an error instead of
        # silently printing nothing.
        undefined=jinja2.StrictUndefined,
        finalize=_finalize,
        # Jinja's autoescape is for HTML; LaTeX escaping is done by _finalize.
        autoescape=False,
    )
    # Filters usable in templates as ((( value | name ))).
    env.filters["url"] = _url
    env.filters["raw"] = Markup  # print as-is, for intentional LaTeX
    env.filters["strip_scheme"] = _strip_scheme
    return env


def build_context(cv: TailoredCV, profile: Profile) -> dict:
    """Merge LLM wording with profile facts. Facts never come from the LLM.

    The returned dict holds the variables a template can use: personal,
    headline, summary, experiences, projects, education, skills, languages.
    """
    # Look-up tables: id -> profile entry.
    exps = {e.id: e for e in profile.experiences}
    projs = {p.id: p for p in profile.projects}
    edus = {e.id: e for e in profile.education}
    return {
        "personal": profile.personal,
        "headline": cv.headline,
        "summary": cv.summary,
        # For each entry the LLM selected (in its chosen order), take all the
        # facts from the profile (title, organization, dates, ...) and add
        # only the LLM's rephrased bullets on top.
        "experiences": [
            {**exps[t.id].model_dump(), "bullets": t.bullets} for t in cv.experiences
        ],
        "projects": [{**projs[t.id].model_dump(), "bullets": t.bullets} for t in cv.projects],
        "education": [edus[i] for i in cv.education_ids],
        "skills": cv.skills,
        "languages": profile.languages,
    }


# Raw input material on profile entries. The tailored profile leaves it out:
# the LLM's bullets and skill groups replace it.
_INPUT_ONLY = {"highlights", "description", "tags", "skills"}


def _clean(data: dict, drop: set[str] = frozenset()) -> dict:
    """Drop the given keys and empty values, for a readable YAML file."""
    return {k: v for k, v in data.items() if k not in drop and v not in (None, "", [], {})}


def tailored_profile(cv: TailoredCV, profile: Profile) -> dict:
    """The tailored CV as one self-contained document: facts plus LLM wording.

    Unlike tailored.json (ids and wording only), this can be read on its own:
    each selected entry carries its title, organization and dates from the
    profile, followed by the rewritten bullets. Built from build_context, so
    it always shows exactly what the PDF shows.
    """
    ctx = build_context(cv, profile)
    return _clean({
        "personal": profile.personal.model_dump(exclude_none=True),
        # Stripped: a trailing newline (common in YAML block text) would
        # make the dumper write the value as an awkward quoted string.
        "headline": cv.headline.strip(),
        "summary": cv.summary.strip(),
        "experiences": [_clean(e, _INPUT_ONLY) for e in ctx["experiences"]],
        "projects": [_clean(p, _INPUT_ONLY) for p in ctx["projects"]],
        "education": [_clean(e.model_dump()) for e in ctx["education"]],
        # Same shape as the profile's `skills:` mapping (category -> items).
        "skills": {g.category: g.items for g in cv.skills},
        "languages": [lang.model_dump() for lang in profile.languages],
        "rationale": cv.rationale.strip(),
    })


def tailored_profile_yaml(cv: TailoredCV, profile: Profile) -> str:
    # Same style as the profile sent to the LLM (tailor.build_user_prompt):
    # keep the written order and readable accents.
    return yaml.safe_dump(tailored_profile(cv, profile), sort_keys=False, allow_unicode=True)


def render_tex(cv: TailoredCV, profile: Profile, template: Template) -> str:
    """Fill the template with the CV data and return the LaTeX source."""
    env = make_env(template.path)
    try:
        return env.get_template(TEMPLATE_FILE).render(**build_context(cv, profile))
    except jinja2.TemplateError as exc:
        raise RenderError(f"Template '{template.name}' failed to render: {exc}") from exc


# latexmk option that selects each engine.
_ENGINE_FLAG = {"pdflatex": "-pdf", "xelatex": "-xelatex", "lualatex": "-lualatex"}


def compile_pdf(tex: str, template: Template, out_dir: Path, stem: str = "cv") -> Path:
    """Write ``tex`` to out_dir/<stem>.tex, compile it, return the PDF path.

    latexmk is used instead of calling pdflatex directly because it reruns
    LaTeX as many times as needed (e.g. for references) automatically.
    """
    if shutil.which("latexmk") is None:
        raise RenderError("latexmk not found. Install a TeX distribution (e.g. MacTeX).")
    out_dir.mkdir(parents=True, exist_ok=True)

    # Copy template assets (.cls, fonts, images) next to the .tex.
    for item in template.path.iterdir():
        if item.name in {TEMPLATE_FILE, "template.yaml"}:
            continue
        dest = out_dir / item.name
        log.debug("Copying template asset %s", item.name)
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dest)

    tex_path = out_dir / f"{stem}.tex"
    tex_path.write_text(tex, encoding="utf-8")
    cmd = [
        "latexmk",
        _ENGINE_FLAG[template.engine],
        "-interaction=nonstopmode",  # never stop to ask for keyboard input
        "-halt-on-error",  # stop at the first error instead of limping on
        "-file-line-error",  # report errors as file:line:message
        tex_path.name,
    ]
    log.info("Compiling PDF with %s ...", template.engine)
    log.debug("Running %s in %s", " ".join(cmd), out_dir)
    started = time.perf_counter()
    # Run inside out_dir so LaTeX finds the copied assets and writes its
    # files there. Output is captured instead of flooding the terminal.
    result = subprocess.run(cmd, cwd=out_dir, capture_output=True, text=True)
    # The useful part of LaTeX's output is at the end of its .log file. Read
    # it now: on success, `latexmk -c` below deletes the .log.
    latex_log = out_dir / f"{stem}.log"
    tail = latex_log.read_text(errors="replace").splitlines()[-40:] if latex_log.exists() else []
    if result.returncode != 0:
        raise RenderError(
            f"LaTeX compilation failed (see {latex_log}).\n"
            + "\n".join(tail or [result.stdout[-3000:]])
        )
    log.debug(
        "latexmk finished in %.1fs; end of LaTeX log:\n%s",
        time.perf_counter() - started, "\n".join(tail[-15:]),
    )
    # Delete LaTeX's auxiliary files (.aux, .log, .fls, ...), keeping .tex and .pdf.
    subprocess.run(["latexmk", "-c", tex_path.name], cwd=out_dir, capture_output=True)
    return out_dir / f"{stem}.pdf"
