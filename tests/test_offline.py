"""Offline tests: no Tsenta login, no Claude calls. The end-to-end test needs tectonic + pdftotext.

  .venv/bin/python -m unittest discover -s tests
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import find  # noqa: E402
import tailor  # noqa: E402

EXAMPLE = os.path.join(ROOT, "profile.example", "resume.tex")
CFG = json.load(open(os.path.join(ROOT, "config.example.json")))
HAVE_TEX = bool(shutil.which("tectonic") and shutil.which("pdftotext"))


class Edits(unittest.TestCase):
    def test_apply_edits(self):
        t, bad = tailor.apply_edits("a b c", [{"find": "b", "replace": "B"}, {"find": "x", "replace": "y"}])
        self.assertEqual(t, "a B c")
        self.assertEqual(len(bad), 1)

    def test_skip_and_hold(self):
        cfg = {"skip_titles": ["\\bIT\\b", "Help ?Desk"], "hold_companies": ["acme"]}
        self.assertTrue(find.skip_reason(cfg, "IT Support Analyst"))
        self.assertIsNone(find.skip_reason(cfg, "Data Scientist, Credit"))   # "it" inside words never matches
        self.assertTrue(find.skip_reason(cfg, "helpdesk technician"))
        self.assertTrue(find.held(cfg, "Acme Corp"))
        self.assertFalse(find.held(cfg, "Acmeville Ltd"))


@unittest.skipUnless(HAVE_TEX, "needs tectonic and pdftotext")
class Checks(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.base = open(EXAMPLE).read()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_check(self, tex):
        with open(os.path.join(self.dir, "resume.tex"), "w") as f:
            f.write(tex)
        return tailor.check(CFG, [self.base], tex, self.dir)

    def test_unchanged_passes(self):
        c = self.run_check(self.base)
        self.assertTrue(c["ok"], c["problems"])
        self.assertEqual(c["pages"], 1)

    def test_invented_number_and_employer_fail(self):
        tex = self.base.replace("cutting stockouts by 12\\%", "cutting stockouts by 47\\%")
        tex = tex.replace("\\textit{Example Retail Co.}", "\\textit{Famous Big Company}")
        c = self.run_check(tex)
        self.assertFalse(c["ok"])
        joined = " ".join(c["problems"])
        self.assertIn("new numbers", joined)
        self.assertIn("not in your résumés", joined)


@unittest.skipUnless(HAVE_TEX, "needs tectonic and pdftotext")
class MockLoop(unittest.TestCase):
    """The whole loop with the fake Tsenta and fake Claude, in a temp data folder, applying switched on."""

    def test_loop_once(self):
        data = tempfile.mkdtemp()
        cfg_path = os.path.join(data, "config.json")
        cfg = json.loads(json.dumps(CFG))
        cfg["profile_dir"] = "profile.example"
        cfg["apply"] = {"submit": True, "review": False}
        with open(cfg_path, "w") as f:
            json.dump(cfg, f)
        env = {**os.environ, "TSENTA_LOOP_DATA": data}
        run = lambda *a: subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "--mock", "--config", cfg_path,
                                         *a], capture_output=True, text=True, env=env, timeout=600)  # noqa: E731
        r = run("loop", "--once")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = run("list").stdout
        self.assertIn('"applied": 2', out)
        self.assertIn('"skipped": 1', out)
        shutil.rmtree(data)


if __name__ == "__main__":
    unittest.main()
