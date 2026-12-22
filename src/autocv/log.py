"""Logging setup for autocv.

Modules log through ``logging.getLogger(__name__)``, which puts them all under
the ``autocv`` logger. Only that logger is configured here, never the root
logger, so chatter from httpx and the provider SDKs stays out of the output.

Two destinations:
* the console (stderr), at the level the user picked (-v / -q);
* a ``run.log`` in each run's output folder, always at DEBUG, so every CV
  keeps a full record of how it was produced (see ``run_log``).
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOGGER_NAME = "autocv"
_SIMPLE = "%(levelname)s: %(message)s"
_DETAILED = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(level: int = logging.INFO) -> None:
    """Send autocv's log messages to stderr at ``level``."""
    logger = logging.getLogger(LOGGER_NAME)
    # The logger lets everything through; each handler filters by its own
    # level. That way run.log gets DEBUG even when the console shows INFO.
    logger.setLevel(logging.DEBUG)
    # Don't hand messages on to the root logger (which might print them again).
    logger.propagate = False
    # Replace the console handler from any earlier call instead of adding a
    # second one. The new handler is bound to the *current* sys.stderr, which
    # matters when click's CliRunner swaps it during tests.
    for handler in [h for h in logger.handlers if getattr(h, "_autocv_console", False)]:
        logger.removeHandler(handler)
    console = logging.StreamHandler(sys.stderr)
    console._autocv_console = True  # type: ignore[attr-defined]
    console.setLevel(level)
    # Timestamps and module names only help when debugging.
    console.setFormatter(logging.Formatter(_DETAILED if level <= logging.DEBUG else _SIMPLE))
    logger.addHandler(console)


@contextmanager
def run_log(out_dir: Path) -> Iterator[Path]:
    """Also write every autocv log message (DEBUG and up) to out_dir/run.log."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "run.log"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter(_DETAILED))
    logger = logging.getLogger(LOGGER_NAME)
    # Without setup_logging (e.g. library use) the logger would default to
    # WARNING and the file would miss the DEBUG lines.
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        yield path
    except Exception as exc:
        # Record why the run failed while run.log is still attached; the CLI
        # then shows only the one-line "Error: ..." on the console.
        logger.debug("Run failed", exc_info=True)
        exc._autocv_logged = True  # type: ignore[attr-defined]
        raise
    finally:
        logger.removeHandler(handler)
        handler.close()
