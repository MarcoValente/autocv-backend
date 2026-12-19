"""A fake backend that needs no API: it returns the whole profile unchanged."""

from __future__ import annotations

from ..models import Profile, SkillGroup, TailoredCV, TailoredEntry
from .base import LLMError, T


class OfflineProvider:
    """No-LLM backend: includes everything from the profile verbatim.

    Useful for developing templates and for tests, without API calls or cost.
    Select it with ``--model offline``.
    """

    name = "offline"

    def __init__(self, model: str, profile: Profile):
        self.model = model
        # Unlike real providers, this one needs the profile up front, because
        # it builds the answer from it instead of asking a model.
        self.profile = profile

    def generate(self, *, system: str, user: str, schema: type[T]) -> T:
        # The prompts are ignored; this stub only knows how to build a CV.
        if schema is not TailoredCV:
            raise LLMError("OfflineProvider can only produce TailoredCV.")
        p = self.profile
        # Build exactly what an LLM would return, but with every entry
        # included and the original bullets kept word for word.
        return TailoredCV(  # type: ignore[return-value]
            headline=p.experiences[0].title if p.experiences else "",
            summary=p.summary or "",
            experiences=[TailoredEntry(id=e.id, bullets=e.highlights) for e in p.experiences],
            projects=[TailoredEntry(id=x.id, bullets=x.highlights) for x in p.projects],
            education_ids=[e.id for e in p.education],
            skills=[SkillGroup(category=k, items=v) for k, v in p.skills.items()],
            rationale="Offline mode: full profile, no tailoring.",
        )
