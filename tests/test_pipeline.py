import logging
import shutil
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

import yaml
from click.testing import CliRunner

from autocv import PROJECT_ROOT
from autocv.cli import main
from autocv.database import ProfileError, load_profile
from autocv.llm import LLMError, get_provider
from autocv.models import SkillGroup, TailoredCV, TailoredEntry
from autocv.pipeline import run_build
from autocv.pipeline import render_outputs
from autocv.render import (
    _date,
    compile_pdf,
    copy_photo,
    latex_escape,
    render_tex,
    tailored_profile_yaml,
)
from autocv.tailor import build_user_prompt, tailor, validate_tailored
from autocv.templates import DEFAULT_TEMPLATE, get_template, list_templates

EXAMPLE_PROFILE = PROJECT_ROOT / "data" / "profile.example.yaml"
EXAMPLE_JOB = PROJECT_ROOT / "data" / "jobs" / "example-job.txt"
HAS_LATEXMK = shutil.which("latexmk") is not None

# The HTTP API is an optional extra; its tests are skipped without it.
try:
    import io
    import zipfile

    from fastapi.testclient import TestClient

    from autocv.server import create_app

    HAS_SERVER = True
except ImportError:
    HAS_SERVER = False


def _write_png(path: Path) -> Path:
    """Write a tiny valid PNG (a 2x3 grey image), standing in for a photo."""
    w, h = 2, 3
    raw = b"".join(b"\x00" + b"\x80\x80\x80" * w for _ in range(h))

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    return path


class _TempDirMixin:
    """Gives each test a fresh temporary directory as self.tmp."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class _ProfileMixin:
    """Loads the example profile, the simple template and an offline CV."""

    def setUp(self):
        super().setUp()
        self.profile = load_profile(EXAMPLE_PROFILE)
        self.template = get_template("simple")
        self.offline_cv = get_provider("offline", profile=self.profile).generate(
            system="", user="", schema=TailoredCV
        )


class DatabaseTests(_TempDirMixin, unittest.TestCase):
    def test_example_profile_loads(self):
        profile = load_profile(EXAMPLE_PROFILE)
        self.assertTrue(profile.personal.name)
        self.assertTrue(profile.experiences)

    def test_duplicate_ids_rejected(self):
        bad = self.tmp / "p.yaml"
        bad.write_text(
            "personal: {name: X}\n"
            "experiences:\n"
            "  - {id: a, title: T, organization: O, start: '2020'}\n"
            "  - {id: a, title: T, organization: O, start: '2021'}\n"
        )
        with self.assertRaisesRegex(ProfileError, "Duplicate"):
            load_profile(bad)

    def test_photo_path_is_relative_to_profile(self):
        path = self.tmp / "p.yaml"
        path.write_text("personal: {name: X, photo: me.png}\n")
        self.assertEqual(load_profile(path).personal.photo, str(self.tmp / "me.png"))


class TemplateTests(unittest.TestCase):
    def test_templates_discovered(self):
        names = {t.name for t in list_templates()}
        self.assertLessEqual({"simple", "modern", "sidebar"}, names)
        self.assertIn(DEFAULT_TEMPLATE, names)


class _FakeProvider:
    """Returns an invalid CV first, then a valid one, to exercise the retry."""

    name, model = "fake", "fake"

    def __init__(self, good):
        self.calls = []
        self.good = good

    def generate(self, *, system, user, schema):
        self.calls.append(user)
        if len(self.calls) == 1:
            return self.good.model_copy(update={"education_ids": ["bogus"]})
        return self.good


class TailorTests(_ProfileMixin, unittest.TestCase):
    def test_validate_flags_invented_data(self):
        cv = TailoredCV(
            headline="h",
            summary="s",
            experiences=[TailoredEntry(id="made-up", bullets=["x"])],
            projects=[],
            education_ids=["nope"],
            skills=[SkillGroup(category="c", items=["Python", "COBOL"])],
            rationale="",
        )
        problems = validate_tailored(cv, self.profile)
        self.assertIn("Unknown experience id: made-up", problems)
        self.assertIn("Unknown education id: nope", problems)
        self.assertIn("Skill not in profile: COBOL", problems)
        self.assertFalse(any("Python" in p for p in problems))

    def test_tailor_retries_with_feedback(self):
        fake = _FakeProvider(self.offline_cv)
        # assertLogs also keeps the retry warning out of the test output.
        with self.assertLogs("autocv.tailor", level="WARNING") as logs:
            self.assertEqual(tailor(self.profile, "job", self.template, fake), self.offline_cv)
        self.assertIn("Unknown education id: bogus", fake.calls[1])
        self.assertIn("Unknown education id: bogus", logs.output[0])

    def test_prompt_leaves_out_photo(self):
        self.profile.personal.photo = "/secret/path/me.jpg"
        prompt = build_user_prompt(self.profile, "job", self.template)
        self.assertNotIn("me.jpg", prompt)
        self.assertIn("Alex Example", prompt)

    def test_unknown_provider(self):
        with self.assertRaises(LLMError):
            get_provider("nope:x", profile=self.profile)


class RenderTests(_ProfileMixin, _TempDirMixin, unittest.TestCase):
    def test_latex_escape(self):
        self.assertEqual(
            latex_escape("R&D 50% #1 a_b $5 {x} ~ ^ \\"),
            r"R\&D 50\% \#1 a\_b \$5 \{x\} \textasciitilde{} \textasciicircum{} \textbackslash{}",
        )

    def test_render_tex_escapes_and_merges_facts(self):
        tex = render_tex(self.offline_cv, self.profile, self.template)
        self.assertIn(r"\&", tex)  # "gradient-boosted models & feature store"
        self.assertIn("Acme Analytics AG", tex)  # organization comes from profile
        self.assertIn(r"\href{https://github.com/alex-example}", tex)  # URLs left raw
        self.assertNotIn("(((", tex)
        self.assertNotIn("((*", tex)

    def test_tailored_profile_merges_facts_and_wording(self):
        data = yaml.safe_load(tailored_profile_yaml(self.offline_cv, self.profile))
        first = data["experiences"][0]
        # Facts come from the profile, bullets from the (here offline) LLM.
        self.assertEqual(first["organization"], "Acme Analytics AG")
        self.assertEqual(first["bullets"], self.offline_cv.experiences[0].bullets)
        # Raw input material is replaced by the tailored wording.
        self.assertNotIn("highlights", first)
        self.assertEqual(
            data["skills"], {g.category: g.items for g in self.offline_cv.skills}
        )
        self.assertEqual(data["rationale"], self.offline_cv.rationale)

    def test_date_filter(self):
        self.assertEqual(_date("2022-01"), "Jan 2022")
        self.assertEqual(_date("2019-12-31"), "Dec 2019")
        # Anything that isn't YYYY-MM(-DD) is printed as written.
        for value in ("2019", "Present", "Spring 2020", "2020-13", ""):
            self.assertEqual(_date(value), value)
        tex = render_tex(self.offline_cv, self.profile, self.template)
        self.assertIn("Jan 2022", tex)
        self.assertNotIn("2022-01", tex)

    def test_photo_copied_and_used(self):
        self.profile.personal.photo = str(_write_png(self.tmp / "me.png"))
        out = self.tmp / "run"
        self.assertEqual(copy_photo(self.profile, out), "photo.png")
        self.assertTrue((out / "photo.png").exists())
        tex = render_tex(self.offline_cv, self.profile, get_template("modern"), photo="photo.png")
        self.assertIn(r"\roundphoto{photo.png}", tex)
        # The host path is not part of the tailored profile.
        self.assertNotIn("photo", yaml.safe_load(
            tailored_profile_yaml(self.offline_cv, self.profile))["personal"])

    def test_missing_photo_warns_and_is_skipped(self):
        self.profile.personal.photo = str(self.tmp / "missing.jpg")
        with self.assertLogs("autocv.render", level="WARNING") as logs:
            output = render_outputs(
                self.offline_cv, self.profile, get_template("modern"), self.tmp, compile_=False
            )
        self.assertIn("Photo not found", logs.output[0])
        self.assertNotIn("roundphoto{", output.read_text())

    @unittest.skipUnless(HAS_LATEXMK, "latexmk not installed")
    def test_compile_pdf(self):
        tex = render_tex(self.offline_cv, self.profile, self.template)
        pdf = compile_pdf(tex, self.template, self.tmp)
        self.assertTrue(pdf.exists())
        self.assertGreater(pdf.stat().st_size, 1000)

    @unittest.skipUnless(HAS_LATEXMK, "latexmk not installed")
    def test_every_template_compiles_with_and_without_photo(self):
        photo = _write_png(self.tmp / "me.png")
        for tmpl in list_templates():
            for with_photo in (False, True):
                with self.subTest(template=tmpl.name, photo=with_photo):
                    self.profile.personal.photo = str(photo) if with_photo else None
                    out = self.tmp / f"{tmpl.name}-{with_photo}"
                    pdf = render_outputs(self.offline_cv, self.profile, tmpl, out, compile_=True)
                    self.assertGreater(pdf.stat().st_size, 1000)


class PipelineTests(_TempDirMixin, unittest.TestCase):
    def test_runs_in_same_second_get_separate_folders(self):
        args = (EXAMPLE_PROFILE, EXAMPLE_JOB, "simple", "offline", None, self.tmp)
        first = run_build(*args, compile_=False)
        second = run_build(*args, compile_=False)
        self.assertNotEqual(first.run_dir, second.run_dir)
        self.assertEqual(first.output.name, "cv.tex")
        for run in (first, second):
            names = {f.name for f in run.run_dir.iterdir()}
            self.assertLessEqual(
                {"job.txt", "tailored.json", "tailored-profile.yaml", "cv.tex", "run.log"}, names
            )


class CliTests(_TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # The CLI installs a console handler bound to CliRunner's stderr;
        # remove it afterwards so it doesn't outlive the test.
        logger = logging.getLogger("autocv")
        saved = logger.handlers[:]
        self.addCleanup(setattr, logger, "handlers", saved)

    def invoke(self, args, **kwargs):
        return CliRunner().invoke(main, args, **kwargs)

    def _build_offline(self, *extra):
        return self.invoke(
            [*extra, "build", "--job", str(EXAMPLE_JOB), "--model", "offline",
             "--profile", str(EXAMPLE_PROFILE), "--out", str(self.tmp), "--no-compile"]
        )

    def test_result_on_stdout_logs_on_stderr(self):
        result = self._build_offline()
        self.assertEqual(result.exit_code, 0, result.output)
        # stdout is the result only, so scripts can use it.
        self.assertRegex(result.stdout, r"^TeX: .*cv\.tex\n$")
        self.assertIn("INFO: Tailoring with offline:", result.stderr)

    def test_quiet_hides_info(self):
        result = self._build_offline("-q")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stderr, "")

    def test_verbose_shows_debug(self):
        result = self._build_offline("-v")
        self.assertIn("DEBUG", result.stderr)

    def test_log_level_from_env(self):
        result = self.invoke(
            ["build", "--job", str(EXAMPLE_JOB), "--model", "offline",
             "--profile", str(EXAMPLE_PROFILE), "--out", str(self.tmp), "--no-compile"],
            env={"AUTOCV_LOG_LEVEL": "warning"},
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stderr, "")

    def test_invalid_log_level(self):
        result = self.invoke(["templates"], env={"AUTOCV_LOG_LEVEL": "loud"})
        self.assertEqual(result.exit_code, 2)
        self.assertIn("AUTOCV_LOG_LEVEL", result.output)

    def test_run_log_written(self):
        # run.log records DEBUG detail even at the default console level.
        result = self._build_offline()
        self.assertEqual(result.exit_code, 0, result.output)
        (run_dir,) = self.tmp.iterdir()
        run_log = (run_dir / "run.log").read_text(encoding="utf-8")
        self.assertIn("DEBUG", run_log)
        self.assertIn("Tailoring with offline:", run_log)

    def test_build_writes_tailored_profile(self):
        result = self._build_offline()
        self.assertEqual(result.exit_code, 0, result.output)
        (run_dir,) = self.tmp.iterdir()
        data = yaml.safe_load((run_dir / "tailored-profile.yaml").read_text(encoding="utf-8"))
        self.assertEqual(data["personal"]["name"], "Alex Example")

    @unittest.skipUnless(HAS_LATEXMK, "latexmk not installed")
    def test_build_offline(self):
        result = self.invoke(
            ["build", "--job", str(EXAMPLE_JOB), "--model", "offline",
             "--profile", str(EXAMPLE_PROFILE), "--out", str(self.tmp)]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        (run_dir,) = self.tmp.iterdir()
        self.assertTrue((run_dir / "cv.pdf").exists())
        self.assertTrue((run_dir / "tailored.json").exists())

    def test_model_from_env(self):
        result = self.invoke(
            ["build", "--job", str(EXAMPLE_JOB), "--profile", str(EXAMPLE_PROFILE),
             "--out", str(self.tmp), "--no-compile"],
            env={"AUTOCV_MODEL": "offline"},
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Tailoring with offline:", result.output)

    def test_domain_error_is_clean(self):
        result = self.invoke(["validate", "--profile", str(self.tmp / "missing.yaml")])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Error: Profile not found", result.output)
        self.assertNotIn("Traceback", result.output)

    def test_rejects_unknown_template(self):
        result = self.invoke(
            ["build", "--job", str(EXAMPLE_JOB), "--template", "nope", "--model", "offline"]
        )
        self.assertEqual(result.exit_code, 2)
        self.assertIn("nope", result.output)



@unittest.skipUnless(HAS_SERVER, "server extra (fastapi) not installed")
class ServerTests(_TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(create_app(out_root=self.tmp))

    def _post_build(self, profile_bytes=None, **form):
        files = {
            "profile": ("profile.yaml", profile_bytes or EXAMPLE_PROFILE.read_bytes()),
            "job": ("example-job.txt", EXAMPLE_JOB.read_bytes()),
        }
        data = {"model": "offline", "compile": "false", **form}
        return self.client.post("/build", files=files, data=data)

    def test_health_and_templates(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        names = [t["name"] for t in self.client.get("/templates").json()]
        self.assertIn("simple", names)

    def test_build_returns_zip_and_keeps_run(self):
        response = self._post_build()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/zip")
        names = set(zipfile.ZipFile(io.BytesIO(response.content)).namelist())
        self.assertLessEqual(
            {"job.txt", "tailored.json", "tailored-profile.yaml", "cv.tex", "run.log"}, names
        )
        # The run folder is kept on the server and named after the upload.
        run_name = response.headers["x-autocv-run"]
        self.assertTrue(run_name.startswith("example-job-"))
        self.assertTrue((self.tmp / run_name / "tailored.json").exists())

    def test_build_without_keep_runs_leaves_nothing(self):
        out = self.tmp / "out"
        client = TestClient(create_app(out_root=out, keep_runs=False))
        response = client.post(
            "/build",
            files={
                "profile": ("profile.yaml", EXAMPLE_PROFILE.read_bytes()),
                "job": ("example-job.txt", EXAMPLE_JOB.read_bytes()),
            },
            data={"model": "offline", "compile": "false"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
        self.assertIn("tailored.json", names)
        self.assertFalse(out.exists())

    def test_uploaded_photo_is_used(self):
        photo = _write_png(self.tmp / "me.png").read_bytes()
        files = {
            "profile": ("profile.yaml", EXAMPLE_PROFILE.read_bytes()),
            "job": ("example-job.txt", EXAMPLE_JOB.read_bytes()),
            "photo": ("me.png", photo),
        }
        response = self.client.post(
            "/build", files=files, data={"model": "offline", "compile": "false"}
        )
        self.assertEqual(response.status_code, 200, response.text)
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        self.assertEqual(archive.read("photo.png"), photo)
        self.assertIn(r"\roundphoto{photo.png}", archive.read("cv.tex").decode())

    def test_photo_with_wrong_type_is_422(self):
        files = {
            "profile": ("profile.yaml", EXAMPLE_PROFILE.read_bytes()),
            "job": ("example-job.txt", EXAMPLE_JOB.read_bytes()),
            "photo": ("me.gif", b"GIF89a"),
        }
        response = self.client.post("/build", files=files, data={"model": "offline"})
        self.assertEqual(response.status_code, 422)

    def test_invalid_profile_is_422(self):
        with self.assertLogs("autocv.server", level="WARNING"):
            response = self._post_build(profile_bytes=b"personal: [not, a, mapping]\n")
        self.assertEqual(response.status_code, 422)
        self.assertIn("Invalid profile", response.json()["error"])

    def test_invalid_effort_and_template_are_422(self):
        self.assertEqual(self._post_build(effort="extreme").status_code, 422)
        with self.assertLogs("autocv.server", level="WARNING"):
            response = self._post_build(template="nope")
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
