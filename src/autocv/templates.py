"""Template discovery.

A template is a directory under ``templates/`` containing:

* ``template.tex.j2`` - the LaTeX source with Jinja2 placeholders, using
  LaTeX-safe delimiters: ``((( var )))``, ``((* block *))``, ``((# comment #))``.
* ``template.yaml`` (optional) - metadata:
    description: shown by ``autocv templates``
    engine: pdflatex | xelatex | lualatex   (default pdflatex)
    guidance: extra instructions for the LLM, e.g. length limits that keep
              this layout on one page.

Any other files in the directory (.cls, fonts, images) are copied next to the
generated .tex before compiling.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from . import PROJECT_ROOT

TEMPLATES_DIR = PROJECT_ROOT / "templates"
TEMPLATE_FILE = "template.tex.j2"  # a folder without this file is ignored
DEFAULT_TEMPLATE = "modern"
# pdflatex is the classic choice; xelatex/lualatex are needed for templates
# that load system fonts (fontspec) or need full Unicode.
ENGINES = {"pdflatex", "xelatex", "lualatex"}


class TemplateError(Exception):
    """A template is missing or its template.yaml is invalid."""


@dataclass(frozen=True)  # frozen: a loaded template is read-only
class Template:
    """One template folder plus its metadata from template.yaml."""

    name: str  # the folder name, used with --template
    path: Path
    description: str = ""
    engine: str = "pdflatex"
    guidance: str = ""

    @property
    def source(self) -> Path:
        """Path to the template.tex.j2 file."""
        return self.path / TEMPLATE_FILE


def _load(path: Path) -> Template:
    """Build a Template from a folder, reading template.yaml if present."""
    meta_file = path / "template.yaml"
    meta = yaml.safe_load(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    meta = meta or {}  # an empty template.yaml loads as None
    engine = meta.get("engine", "pdflatex")
    if engine not in ENGINES:
        raise TemplateError(f"{path.name}: engine must be one of {sorted(ENGINES)}")
    return Template(
        name=path.name,
        path=path,
        description=meta.get("description", ""),
        engine=engine,
        guidance=(meta.get("guidance") or "").strip(),
    )


def list_templates(root: Path = TEMPLATES_DIR) -> list[Template]:
    """All valid templates under ``root``, sorted by name."""
    if not root.exists():
        return []
    return [_load(p) for p in sorted(root.iterdir()) if (p / TEMPLATE_FILE).exists()]


def get_template(name: str, root: Path = TEMPLATES_DIR) -> Template:
    """Load one template by folder name; the error lists the valid names."""
    path = root / name
    if not (path / TEMPLATE_FILE).exists():
        available = ", ".join(t.name for t in list_templates(root)) or "none"
        raise TemplateError(f"Template '{name}' not found. Available: {available}")
    return _load(path)
