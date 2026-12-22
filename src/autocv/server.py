"""HTTP API for autocv (`autocv serve`), built with FastAPI.

Meant for local use: there is no authentication, and every request spends
money on the server's LLM API key. `autocv serve` binds to 127.0.0.1 by
default, and docker-compose.yml publishes the port on localhost only.

Endpoints:
* GET  /health     -> {"status": "ok"}
* GET  /templates  -> available templates
* POST /build      -> multipart form (profile, job, optional photo/template/
                      model/effort/compile); returns the run folder as a zip.
* GET  /docs       -> interactive API documentation (FastAPI built-in)

Each build runs the same pipeline as `autocv build` (pipeline.run_build). By
default the run folder is also kept on the server, under AUTOCV_OUT; with
keep_runs=False (`autocv serve --no-keep-runs`, AUTOCV_KEEP_RUNS=false) it is
built in a temporary folder that is deleted once the zip is made.

Needs the optional `server` extra (fastapi, uvicorn, python-multipart).
"""

from __future__ import annotations

import io
import logging
import os
import tempfile
import threading
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from . import PROJECT_ROOT
from .database import ProfileError
from .job import JobError
from .llm import EFFORTS, LLMError
from .pipeline import run_build
from .render import PHOTO_SUFFIXES, RenderError
from .templates import DEFAULT_TEMPLATE, TemplateError, list_templates

log = logging.getLogger(__name__)

# How each expected error maps to an HTTP status. 422: the request's inputs
# are wrong. 502: the upstream LLM API failed or misbehaved. 500: LaTeX failed.
_ERROR_STATUS = {
    ProfileError: 422,
    JobError: 422,
    TemplateError: 422,
    LLMError: 502,
    RenderError: 500,
}


def _job_filename(upload_name: str | None) -> str:
    # read_job_description picks the parser from the file suffix, so keep
    # .pdf; anything else is read as plain text. The client's file name is
    # never used as a path (it could contain "../").
    return "job.pdf" if Path(upload_name or "").suffix.lower() == ".pdf" else "job.txt"


def _zip_folder(folder: Path) -> bytes:
    # CV run folders are small (a PDF and a few text files), so building the
    # zip in memory is fine.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(folder))
    return buffer.getvalue()


def create_app(out_root: Path | None = None, keep_runs: bool = True) -> FastAPI:
    """Build the FastAPI app; run folders go to ``out_root`` (default:
    $AUTOCV_OUT, else the project's output/ folder), or, with
    ``keep_runs=False``, are deleted after each response's zip is made."""
    out_root = out_root or Path(os.environ.get("AUTOCV_OUT") or PROJECT_ROOT / "output")
    app = FastAPI(
        title="autocv",
        description="Tailor a LaTeX CV to a job description with an LLM. "
        "Local use only: no authentication.",
    )
    # One build at a time: builds are slow and costly anyway, and run.log is
    # recorded by a handler on the shared `autocv` logger, which would mix
    # messages from concurrent runs.
    build_lock = threading.Lock()

    for exc_type, status in _ERROR_STATUS.items():
        # Bind status per handler (default argument), not the loop variable.
        def handler(request: Request, exc: Exception, status: int = status) -> JSONResponse:
            log.warning("Request failed (%d): %s", status, exc)
            return JSONResponse(status_code=status, content={"error": str(exc)})

        app.add_exception_handler(exc_type, handler)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/templates")
    def templates() -> list[dict]:
        return [
            {"name": t.name, "engine": t.engine, "description": t.description}
            for t in list_templates()
        ]

    # A plain `def` (not async): FastAPI runs it in a worker thread, so the
    # long, blocking LLM call and latexmk don't stall the server.
    @app.post(
        "/build",
        response_class=Response,
        responses={200: {"content": {"application/zip": {}}, "description": "Run folder as a zip"}},
    )
    def build(
        profile: UploadFile = File(..., description="Profile YAML (same format as data/profile.yaml)"),
        job: UploadFile = File(..., description="Job description, .pdf or .txt"),
        photo: UploadFile | None = File(
            None, description="Optional photo (.jpg, .png or .pdf), for templates that show one"
        ),
        template: str = Form(DEFAULT_TEMPLATE),
        model: str | None = Form(None, description="provider:model; default: $AUTOCV_MODEL or the built-in default"),
        effort: str | None = Form(None, description=f"One of {', '.join(EFFORTS)}"),
        compile: bool = Form(True, description="false: skip LaTeX, return cv.tex only"),
    ) -> Response:
        if effort is not None and effort.lower() not in EFFORTS:
            return JSONResponse(
                status_code=422,
                content={"error": f"Invalid effort '{effort}'. Use one of: {', '.join(EFFORTS)}."},
            )
        # The uploads only need to exist while the pipeline reads them; the
        # run folder (with job.txt) is what is kept, unless keep_runs is off,
        # in which case it is built inside the same temporary folder.
        with tempfile.TemporaryDirectory(prefix="autocv-build-") as tmp:
            profile_path = Path(tmp) / "profile.yaml"
            profile_path.write_bytes(profile.file.read())
            job_path = Path(tmp) / _job_filename(job.filename)
            job_path.write_bytes(job.file.read())
            # The profile's own `photo:` path means nothing on the server, so
            # only an uploaded photo is used. Like the job file, the client's
            # file name only contributes its (checked) suffix.
            photo_path = None
            if photo is not None and photo.filename:
                suffix = Path(photo.filename).suffix.lower()
                if suffix not in PHOTO_SUFFIXES:
                    return JSONResponse(
                        status_code=422,
                        content={"error": f"Photo must be one of: {', '.join(sorted(PHOTO_SUFFIXES))}."},
                    )
                photo_path = Path(tmp) / f"upload-photo{suffix}"
                photo_path.write_bytes(photo.file.read())

            with build_lock:
                result = run_build(
                    profile_path, job_path, template, model,
                    effort.lower() if effort else None,
                    out_root if keep_runs else Path(tmp) / "runs",
                    compile_=compile,
                    # Name the run folder after the uploaded file, not "job".
                    name=Path(job.filename or "job").stem,
                    photo=photo_path,
                )
            # Zipped before the temporary folder is deleted. run_build has
            # already closed run.log, so nothing holds files open.
            content = _zip_folder(result.run_dir)
        if keep_runs:
            log.info("Build finished: %s", result.run_dir)
        else:
            log.info("Build finished: %s (run folder not kept)", result.run_dir.name)
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{result.run_dir.name}.zip"',
                "X-Autocv-Run": result.run_dir.name,
            },
        )

    return app
