"""Load and validate the personal YAML database (data/profile.yaml).

The profile is the single source of truth for facts on the CV. Loading it
strictly, failing early with a readable message, keeps a typo in the YAML
from turning into a confusing LLM or LaTeX error later in the pipeline.
"""

from __future__ import annotations

import logging
from collections import Counter
from pathlib import Path

import yaml
from pydantic import ValidationError

from .models import Profile

log = logging.getLogger(__name__)


class ProfileError(Exception):
    """The profile file is missing, malformed, or inconsistent."""


def load_profile(path: Path) -> Profile:
    """Read the YAML file at ``path`` and return a validated ``Profile``."""
    if not path.exists():
        raise ProfileError(
            f"Profile not found: {path}\n"
            "Copy data/profile.example.yaml to data/profile.yaml and fill it in."
        )

    # safe_load only builds plain dicts/lists/strings, never arbitrary Python
    # objects. An empty file yields None, hence the `or {}`.
    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    # Pydantic checks types and required fields, and (because the models use
    # extra="forbid") rejects misspelled keys such as `hightlights`.
    try:
        profile = Profile.model_validate(raw)
    except ValidationError as exc:
        raise ProfileError(f"Invalid profile {path}:\n{exc}") from exc

    # The LLM refers to entries only by id, and rendering looks them up by id,
    # so ids must be unique across experiences, projects and education alike.
    ids = [e.id for e in profile.experiences] + [p.id for p in profile.projects] + [
        e.id for e in profile.education
    ]
    dupes = [i for i, n in Counter(ids).items() if n > 1]
    if dupes:
        raise ProfileError(f"Duplicate ids in {path}: {', '.join(dupes)}")
    if profile.personal.photo:
        # Existence is checked at render time (render.copy_photo), with a
        # warning instead of an error: the API replaces the photo with an
        # uploaded file, and a CV without a photo is still a usable result.
        profile.personal.photo = str(path.parent / profile.personal.photo)
    log.debug(
        "Loaded profile %s: %d experiences, %d projects, %d education entries, %d skills",
        path, len(profile.experiences), len(profile.projects), len(profile.education),
        len(profile.all_skills()),
    )
    return profile
