import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        shutil.copy2(Path(__file__).resolve().parents[1] / "install", self.repo)
        self.home = root / "home"
        self.target = self.home / ".copilot" / "skills"
        self.target.mkdir(parents=True)
        for name in ("alpha", "beta", "codespace-webstorm"):
            (self.repo / "skills" / name).mkdir(parents=True)
        self.env = {**os.environ, "HOME": str(self.home), "CODESPACES": ""}

    def run_install(self, *names):
        return subprocess.run(
            ["bash", str(self.repo / "install"), *names],
            env=self.env, capture_output=True, text=True,
        )

    def test_selected_install_is_repeatable(self):
        for _ in range(2):
            result = self.run_install("alpha")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (self.target / "alpha").readlink(), self.repo / "skills" / "alpha"
            )
        self.assertFalse((self.target / "beta").exists())

    def test_dream_installs_its_local_canvas_only_when_selected(self):
        (self.repo / "skills" / "dream").mkdir()
        source = self.repo / "extensions" / "dream-dashboard"
        source.mkdir(parents=True)
        target = self.target.parent / "extensions" / source.name
        self.assertEqual(self.run_install("alpha").returncode, 0)
        self.assertFalse(target.is_symlink())
        target.mkdir(parents=True)
        self.assertIn("Conflict:", self.run_install("dream").stderr)
        self.assertFalse((self.target / "dream").is_symlink())
        target.rmdir()
        for names in [("dream",), ()]:
            result = self.run_install(*names)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(target.readlink(), source)

    def test_conflicts_stop_before_any_links_are_created(self):
        for kind in ("directory", "file", "link", "broken-link"):
            with self.subTest(kind=kind):
                target = self.target / "beta"
                if kind == "directory":
                    target.mkdir()
                    (target / "user-data").write_text("keep")
                elif kind == "file":
                    target.write_text("keep")
                else:
                    destination = self.home / kind
                    if kind == "link":
                        destination.mkdir()
                    target.symlink_to(destination)
                result = self.run_install("alpha", "beta")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Conflict:", result.stderr)
                self.assertFalse((self.target / "alpha").exists())
                if kind == "directory":
                    self.assertEqual((target / "user-data").read_text(), "keep")
                    (target / "user-data").unlink()
                    target.rmdir()
                elif kind == "file":
                    self.assertEqual(target.read_text(), "keep")
                    target.unlink()
                else:
                    self.assertEqual(target.readlink(), destination)
                    target.unlink()

    def test_invalid_selection_stops_before_install(self):
        for name in ("missing", "../outside"):
            result = self.run_install("alpha", name)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.target / "alpha").exists())

    def link_retired(self, *names):
        (self.repo / "skills" / "skill-creator").mkdir()
        retired = self.home / ".local" / "share" / "ai-skills-upstream" / "skills"
        for name in names:
            (retired / name).mkdir(parents=True)
            (self.target / name).symlink_to(retired / name)
        return retired

    def test_conflict_keeps_retired_links(self):
        retired = self.link_retired("old", "skill-creator")
        (self.target / "beta").mkdir()

        result = self.run_install()

        self.assertIn("Conflict:", result.stderr)
        for name in ("old", "skill-creator"):
            self.assertEqual((self.target / name).readlink(), retired / name)
        self.assertFalse((self.target / "alpha").exists())

    def test_subset_install_keeps_retired_link_of_unselected_skill(self):
        retired = self.link_retired("old", "skill-creator")

        result = self.run_install("alpha")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(self.target / "old"))
        self.assertEqual(
            (self.target / "skill-creator").readlink(), retired / "skill-creator"
        )
        result = self.run_install("skill-creator")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.target / "skill-creator").readlink(),
            self.repo / "skills" / "skill-creator",
        )

    def test_full_install_removes_only_links_into_retired_import(self):
        retired = self.link_retired("old", "skill-creator")
        (self.target / "broken").symlink_to(retired / "missing")
        neighbor = self.home / ".local" / "share" / "ai-skills-upstream-other"
        neighbor.mkdir()
        (self.target / "neighbor").symlink_to(neighbor)
        (self.target / "real").mkdir()

        result = self.run_install()

        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("old", "broken"):
            self.assertFalse(os.path.lexists(self.target / name))
        self.assertEqual(
            (self.target / "skill-creator").readlink(),
            self.repo / "skills" / "skill-creator",
        )
        self.assertEqual((self.target / "neighbor").readlink(), neighbor)
        self.assertTrue((self.target / "real").is_dir())
        self.assertTrue((retired / "old").is_dir())

    def test_default_install_and_codespaces_skip(self):
        self.env["CODESPACES"] = "true"
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.target / "alpha").is_symlink())
        self.assertTrue((self.target / "beta").is_symlink())
        self.assertFalse((self.target / "codespace-webstorm").exists())


if __name__ == "__main__":
    unittest.main()
