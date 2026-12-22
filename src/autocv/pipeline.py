"""The build pipeline, shared by the CLI (`autocv build`/`render`) and the
HTTP API (`autocv serve`).

Keeping it here, free of Click, means both front ends produce identical run
folders: job.txt, tailored.json, tailored-profile.yaml, cv.tex, cv.pdf and
run.log. Errors are raised as the domain exceptions (ProfileError, JobError,
LLMError, RenderError, TemplateError); each front end decides how to show them.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .database import load_profile
from .job import read_job_description
from .llm import LLMError, get_provider
from .log import run_log
from .models import Profile, TailoredCV
from .render import compile_pdf, copy_photo, render_tex, tailored_profile_yaml
from .tailor import tailor, validate_tailored
from .templates import Template, get_template

log = logging.getLogger(__name__)


@dataclass
class BuildResult:
    run_dir: Path
    output: Path  # cv.pdf, or cv.tex when compiling was skipped
    cv: TailoredCV


def slug(text: str) -> str:
    """Filesystem-friendly name: "ML Engineer (Zurich)" -> "ml-engineer-zurich"."""
    return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower() or "job"


def _new_run_dir(out_root: Path, name: str) -> Path:
    # Timestamped, so earlier CVs are never overwritten. Two runs in the same
    # second (likely with the API) get -2, -3, ... instead of sharing a folder.
    base = f"{slug(name)}-{datetime.now():%Y%m%d-%H%M%S}"
    out_root.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        candidate = out_root / (base if n == 1 else f"{base}-{n}")
        try:
            candidate.mkdir()  # atomic: fails if another run took the name
            return candidate
        except FileExistsError:
            continue
    raise FileExistsError(f"Could not create a unique run folder under {out_root}")


def run_build(
    profile_path: Path,
    job_path: Path,
    template: str,
    model: str | None,  # None: $AUTOCV_MODEL, else the default model
    effort: str | None,
    out_root: Path,
    compile_: bool = True,
    name: str | None = None,
    photo: Path | None = None,
) -> BuildResult:
    """Tailor a CV to a job and write a new run folder under ``out_root``.

    ``name`` sets the run folder's prefix (default: the job file's name); the
    API passes the uploaded file's original name here. ``photo`` replaces
    the profile's photo (the API's uploaded image).
    """
    # 1. Load all inputs first, so a bad profile or file fails before any
    #    (paid) LLM call is made.
    profile = load_profile(profile_path)
    if photo is not None:
        profile.personal.photo = str(photo)
    tmpl = get_template(template)
    job_text = read_job_description(job_path)
    provider = get_provider(model, profile=profile, effort=effort)

    run_dir = _new_run_dir(out_root, name or job_path.stem)
    # Everything from here on is also recorded in run_dir/run.log.
    with run_log(run_dir):
        log.debug(
            "Run folder: %s (profile %s, job %s, template %s)",
            run_dir, profile_path, job_path, template,
        )
        # job.txt records exactly what the model was given.
        (run_dir / "job.txt").write_text(job_text, encoding="utf-8")

        log.info("Tailoring with %s:%s ...", provider.name, provider.model)
        cv = tailor(profile, job_text, tmpl, provider)
        # Save the LLM's answer: it can be hand-edited and re-rendered later
        # with `autocv render`, without paying for another LLM call.
        (run_dir / "tailored.json").write_text(cv.model_dump_json(indent=2), encoding="utf-8")

        output = render_outputs(cv, profile, tmpl, run_dir, compile_)
        log.info("Rationale: %s", cv.rationale)
    return BuildResult(run_dir=run_dir, output=output, cv=cv)


def rerender(
    tailored_path: Path, profile_path: Path, template: str, out_dir: Path, compile_: bool = True
) -> Path:
    """Render an existing tailored.json again, without calling an LLM."""
    profile = load_profile(profile_path)
    tmpl = get_template(template)
    cv = TailoredCV.model_validate_json(tailored_path.read_text(encoding="utf-8"))
    # Re-check ids: the file may have been hand-edited, or the profile changed
    # since it was generated (e.g. an experience id was renamed).
    problems = validate_tailored(cv, profile)
    if problems:
        raise LLMError("tailored.json references unknown data:\n- " + "\n- ".join(problems))
    return render_outputs(cv, profile, tmpl, out_dir, compile_)


def render_outputs(
    cv: TailoredCV, profile: Profile, template: Template, out_dir: Path, compile_: bool
) -> Path:
    """Write tailored-profile.yaml and cv.tex, then compile cv.pdf unless
    ``compile_`` is false. Returns the PDF path, or the .tex path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    # Copied even with compile_=False, so cv.tex can be compiled by hand.
    photo = copy_photo(profile, out_dir)
    tex = render_tex(cv, profile, template, photo=photo)
    # Written before compiling, so it exists even if LaTeX fails.
    yaml_path = out_dir / "tailored-profile.yaml"
    yaml_path.write_text(tailored_profile_yaml(cv, profile), encoding="utf-8")
    log.debug("Wrote %s", yaml_path)
    if compile_:
        return compile_pdf(tex, template, out_dir)
    tex_path = out_dir / "cv.tex"
    tex_path.write_text(tex, encoding="utf-8")
    return tex_path
