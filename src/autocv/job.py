"""Read the target job description (PDF or plain text) into a string.

The text is extracted locally rather than sending the PDF itself to the LLM,
so every provider (Claude, OpenAI, local models) receives identical input.
"""

from __future__ import annotations

import logging
from pathlib import Path

from pypdf import PdfReader

log = logging.getLogger(__name__)


class JobError(Exception):
    """The job description is missing or has no readable text."""


def read_job_description(path: Path) -> str:
    """Return the text of a .pdf job ad, or the contents of any other file."""
    if not path.exists():
        raise JobError(f"Job description not found: {path}")

    if path.suffix.lower() == ".pdf":
        reader = PdfReader(str(path))
        # extract_text() returns None/"" for pages without a text layer
        # (e.g. images), so fall back to "" to keep the join working.
        text = "\n\n".join((page.extract_text() or "") for page in reader.pages)
    else:
        # Anything else (.txt, .md, ...) is treated as plain text.
        text = path.read_text(encoding="utf-8")

    text = text.strip()
    if not text:
        # Typical for scanned PDFs: pypdf reads embedded text, it does not OCR.
        raise JobError(
            f"No text could be extracted from {path}. If it is a scanned PDF, "
            "OCR it first or paste the description into a .txt file."
        )
    log.debug("Read job description %s: %d characters", path, len(text))
    return text
