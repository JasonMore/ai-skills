from pathlib import Path
import importlib.util
import re
import sys
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
SKILL_FILE = SKILL_DIR / "SKILL.md"
SCRIPT = SKILL_DIR / "scripts" / "dream.py"

SPEC = importlib.util.spec_from_file_location("dream_for_structure", SCRIPT)
assert SPEC and SPEC.loader
dream = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = dream
SPEC.loader.exec_module(dream)


def docs():
    return [SKILL_FILE, *(SKILL_DIR / "references").glob("*.md")]


def subcommands():
    parser = dream.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    return set(action.choices)


class SkillStructureTest(unittest.TestCase):
    def test_skill_file_stays_under_200_lines(self):
        self.assertLess(len(SKILL_FILE.read_text().splitlines()), 200)

    def test_frontmatter_has_expected_name(self):
        text = SKILL_FILE.read_text()
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("\nname: dream\n", text)

    def test_local_markdown_links_exist(self):
        text = SKILL_FILE.read_text()
        links = re.findall(r"\[[^\]]+\]\(([^)]+\.md)\)", text)
        self.assertGreater(len(links), 0)
        for link in links:
            with self.subTest(link=link):
                self.assertTrue((SKILL_DIR / link).is_file())

    def test_docs_and_script_do_not_use_en_or_em_dashes(self):
        for path in [*docs(), SCRIPT]:
            with self.subTest(path=path.name):
                text = path.read_text()
                self.assertNotIn("\N{EN DASH}", text)
                self.assertNotIn("\N{EM DASH}", text)

    def test_nightly_prompt_has_the_marker_the_scan_skips(self):
        text = (SKILL_DIR / "references" / "nightly-prompt.md").read_text()
        block = re.search(r"```text\n(.*?)\n```", text, re.S)
        self.assertIsNotNone(block)
        self.assertEqual(dream.MARKER, "[dream-run]")
        self.assertTrue(block.group(1).startswith(dream.MARKER + " "))

    def test_every_documented_command_exists(self):
        known = subcommands()
        used = set()
        for path in docs():
            used |= set(re.findall(r"(?:\$DREAM|dream\.py) ([a-z][a-z-]+)", path.read_text()))
        self.assertTrue(used)
        self.assertLessEqual(used, known)

    def test_every_command_is_documented_in_the_skill(self):
        text = SKILL_FILE.read_text()
        for command in subcommands():
            with self.subTest(command=command):
                self.assertIn("`%s" % command, text)

    def test_skill_describes_the_dotfiles_safety_checks(self):
        text = SKILL_FILE.read_text()
        for phrase in ("branch --show-current", "status --porcelain", "pull --ff-only", "<!-- dream:start -->", "at most 30"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)
        self.assertNotIn("store_memory", text)
        self.assertNotIn("--force-with-lease", text)

    def test_skill_tells_the_agent_to_judge_every_pair(self):
        text = SKILL_FILE.read_text()
        self.assertIn("Judge every pair", text)
        self.assertIn("Never skip a pair because its score is 0", text)
        self.assertNotIn("scan --all", text)
        self.assertEqual(dream.build_parser().parse_args(["scan"]).min_score, 0)

    def test_documented_markers_match_the_script(self):
        text = (SKILL_DIR / "references" / "schema.md").read_text()
        self.assertIn(dream.BLOCK_START, text)
        self.assertIn(dream.BLOCK_END, text)
        self.assertIn("The cap is %d." % dream.DEFAULT_CAP, text)


if __name__ == "__main__":
    unittest.main()
