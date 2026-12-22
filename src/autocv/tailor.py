"""Ask the LLM to tailor the profile to a job, and check it stayed truthful.

Flow: build the prompt (profile + job + template guidance) -> ask the provider
for a TailoredCV -> check every id and skill it used exists in the profile ->
if not, tell the model what was wrong and ask once more.
"""

from __future__ import annotations

import logging

import yaml

from .llm import LLMError, Provider
from .models import Profile, TailoredCV
from .templates import Template

log = logging.getLogger(__name__)

# The standing instructions sent with every request. This is the main lever
# for output quality: edit it to change tone, length or selection strategy.
# Template-specific limits belong in a template's `guidance` instead.
SYSTEM_PROMPT = """\
You are an expert CV writer. You tailor a candidate's CV to a specific job.

You receive the candidate's full profile (YAML) and a job description. Return
a TailoredCV that selects and phrases the most relevant material.

Truthfulness rules (these matter more than anything else):
- Use only facts present in the profile. Never invent employers, titles,
  dates, metrics, technologies, degrees or achievements.
- Reference experiences, projects and education strictly by their `id`.
  Titles, organizations and dates are filled in from the profile afterwards.
- You may rephrase, merge, reorder or shorten bullets, and surface details from
  an entry's `description`, to mirror the job's vocabulary, as long as every
  claim is supported by that same entry.
- Skill items must be skills that appear in the profile; you may regroup them.

Selection guidance:
- Order experiences and projects by relevance to the job, but keep recent roles
  unless clearly irrelevant.
- Prefer concrete, results-oriented bullets starting with a strong verb.
- Write the summary in the third-person-implied CV style (no "I").
- Write in the language of the job description.
- `rationale` is for the candidate only: briefly explain your choices and point
  out any job requirements the profile does not cover.
"""


def build_user_prompt(profile: Profile, job_text: str, template: Template) -> str:
    """Assemble the per-request message: profile, job ad, template guidance."""
    # The profile is sent as YAML: compact and easy for models to read.
    # exclude_none drops empty optional fields; sort_keys=False keeps the
    # order the user wrote; allow_unicode keeps accents readable (é, not \xe9).
    # The photo is left out: it's a local file path, useless to the model.
    profile_yaml = yaml.safe_dump(
        profile.model_dump(exclude_none=True, exclude={"personal": {"photo"}}),
        sort_keys=False,
        allow_unicode=True,
    )
    # XML-style tags clearly separate the inputs, so the model can't confuse
    # text in the job ad with the candidate's own data.
    parts = [
        "<profile>\n" + profile_yaml + "</profile>",
        "<job_description>\n" + job_text + "\n</job_description>",
    ]
    if template.guidance:
        parts.append("<template_guidance>\n" + template.guidance + "\n</template_guidance>")
    return "\n\n".join(parts)


def validate_tailored(cv: TailoredCV, profile: Profile) -> list[str]:
    """Return a list of problems; empty means the CV only references real data.

    This is the code-side guard against invented content. It can check ids
    and skills exactly; the wording of bullets can't be checked mechanically,
    which is why the system prompt insists on using profile facts only.
    """
    problems: list[str] = []
    # Sets of everything that legitimately exists, for fast membership tests.
    exp_ids = {e.id for e in profile.experiences}
    proj_ids = {p.id for p in profile.projects}
    edu_ids = {e.id for e in profile.education}
    # Skills are compared case-insensitively ("python" matches "Python").
    known_skills = {s.lower() for s in profile.all_skills()}

    for entry in cv.experiences:
        if entry.id not in exp_ids:
            problems.append(f"Unknown experience id: {entry.id}")
    for entry in cv.projects:
        if entry.id not in proj_ids:
            problems.append(f"Unknown project id: {entry.id}")
    for eid in cv.education_ids:
        if eid not in edu_ids:
            problems.append(f"Unknown education id: {eid}")
    for group in cv.skills:
        for item in group.items:
            if item.lower() not in known_skills:
                problems.append(f"Skill not in profile: {item}")
    return problems


def tailor(
    profile: Profile,
    job_text: str,
    template: Template,
    provider: Provider,
    max_retries: int = 1,
) -> TailoredCV:
    """Return a TailoredCV for this job that only references real profile data.

    Raises LLMError if the model still references unknown data after
    ``max_retries`` corrections.
    """
    user = build_user_prompt(profile, job_text, template)
    # Full prompts are logged at DEBUG only: they contain the whole profile.
    log.debug("System prompt:\n%s", SYSTEM_PROMPT)
    # One initial attempt plus up to max_retries corrections.
    for attempt in range(max_retries + 1):
        log.debug("User prompt (attempt %d):\n%s", attempt + 1, user)
        cv = provider.generate(system=SYSTEM_PROMPT, user=user, schema=TailoredCV)
        problems = validate_tailored(cv, profile)
        if not problems:
            log.debug(
                "Selected %d experiences, %d projects, %d education entries, %d skill groups",
                len(cv.experiences), len(cv.projects), len(cv.education_ids), len(cv.skills),
            )
            return cv
        log.warning(
            "LLM answer referenced unknown data (attempt %d of %d):\n- %s",
            attempt + 1, max_retries + 1, "\n- ".join(problems),
        )
        if attempt < max_retries:
            # Append the problems to the prompt so the next attempt knows
            # exactly what to fix (rather than repeating the same mistake).
            user += (
                "\n\nYour previous answer referenced data that is not in the profile:\n- "
                + "\n- ".join(problems)
                + "\nFix these and answer again."
            )
    raise LLMError("LLM output still references unknown data:\n- " + "\n- ".join(problems))
