"""Data models.

Two families live here:

* ``Profile`` and friends: the personal database, loaded from YAML. This is the
  single source of truth for facts (titles, employers, dates, degrees).
* ``TailoredCV``: what the LLM returns. It references profile entries by ``id``
  and only supplies wording (summary, rephrased bullets, skill grouping). Facts
  are always merged back in from the profile at render time, so the model can
  choose and phrase but cannot invent an employer or a date.

``TailoredCV`` is sent to providers as a strict JSON schema, so every field is
required and there are no defaults (both Anthropic and OpenAI strict modes
require that).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


# --------------------------------------------------------------------------- #
# Personal database
# --------------------------------------------------------------------------- #


class _Strict(BaseModel):
    """Base class: unknown keys are an error instead of being silently dropped.

    For the profile this catches typos in the YAML (`hightlights:`); for
    TailoredCV it adds `additionalProperties: false` to the JSON schema, which
    strict structured-output modes require.
    """

    model_config = ConfigDict(extra="forbid")


class Personal(_Strict):
    name: str
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    website: str | None = None
    linkedin: str | None = None
    github: str | None = None
    # Image file (.jpg, .png or .pdf), relative to the profile file. Templates
    # that support a photo show it; it is never sent to the LLM.
    photo: str | None = None


class Experience(_Strict):
    id: str
    title: str
    organization: str
    location: str | None = None
    start: str  # free-form, e.g. "2021-03" or "Mar 2021"
    end: str = "Present"
    description: str | None = Field(
        default=None, description="Context for the LLM; not printed verbatim."
    )
    highlights: list[str] = []
    skills: list[str] = []
    tags: list[str] = []


class Education(_Strict):
    id: str
    degree: str
    institution: str
    location: str | None = None
    start: str | None = None
    end: str | None = None
    details: list[str] = []


class Project(_Strict):
    id: str
    name: str
    url: str | None = None
    start: str | None = None
    end: str | None = None
    description: str | None = None
    highlights: list[str] = []
    skills: list[str] = []
    tags: list[str] = []


class Language(_Strict):
    language: str
    level: str


class Profile(_Strict):
    personal: Personal
    summary: str | None = None
    experiences: list[Experience] = []
    education: list[Education] = []
    projects: list[Project] = []
    skills: dict[str, list[str]] = {}
    languages: list[Language] = []

    def all_skills(self) -> set[str]:
        """Every skill named anywhere: the skills section plus per-entry skills.

        Used to check that the LLM only lists skills the candidate has.
        """
        found = {s for items in self.skills.values() for s in items}
        for entry in [*self.experiences, *self.projects]:
            found.update(entry.skills)
        return found


# --------------------------------------------------------------------------- #
# LLM output
# --------------------------------------------------------------------------- #


# The Field(description=...) texts below are not just documentation: they are
# copied into the JSON schema the model receives, so they act as instructions.


class TailoredEntry(_Strict):
    id: str = Field(description="id of an experience or project from the profile.")
    bullets: list[str] = Field(
        description="Bullets for this entry, rephrased for the job. Facts must "
        "come from the profile entry's highlights/description."
    )


class SkillGroup(_Strict):
    category: str
    items: list[str]


class TailoredCV(_Strict):
    headline: str = Field(description="Short professional title under the name.")
    summary: str = Field(description="2-4 sentence profile tailored to the job.")
    experiences: list[TailoredEntry] = Field(
        description="Selected experiences, most relevant first."
    )
    projects: list[TailoredEntry] = Field(description="Selected projects, may be empty.")
    education_ids: list[str] = Field(description="ids of education entries to include.")
    skills: list[SkillGroup] = Field(
        description="Skill groups to print; items must exist in the profile."
    )
    rationale: str = Field(
        description="For the user only, not printed: why these choices fit the job."
    )
