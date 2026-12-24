"""The crew asks in an empty folder with everything closed, counts votes fairly and says who is missing."""

import contextlib
import datetime
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import crew

# Plays a tool: it answers with what it was asked, where it runs and what it finds there.
PLAYER = """
import os, sys, time
asked = sys.stdin.read()
if "SLEEP" in asked: time.sleep(30)
if "FAIL" in asked: sys.exit("limit reached")
if "WINNER?" in asked: print("WINNER: " + ("X" if "X: tea" in asked or "always X" in asked else "Y"))
else: print(os.listdir(os.getcwd()), asked)
"""


class CrewTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.player = self.folder / "player.py"
        self.player.write_text(PLAYER, encoding="utf-8")
        self.settings = self.folder / "crew.json"
        self.question = self.folder / "question.md"
        play = lambda program, model, question, empty: ([sys.executable, str(self.player)], question, {})
        for patch in (mock.patch.object(crew, "SETTINGS", self.settings), mock.patch.object(crew, "ASK", {"codex": play, "claude": play}),
                      mock.patch.object(crew.shutil, "which", lambda name: sys.executable)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_crew(self, text, *given):
        self.question.write_text(text, encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = crew.main([str(self.question), *given])
        return code, out.getvalue()

    def test_everyone_answers_from_an_empty_folder_and_the_answers_are_saved(self):
        code, said = self.run_crew("Which name, é?")
        self.assertEqual(code, 0)
        self.assertEqual(said.count("[] Which name, é?"), 2)
        self.assertIn("[] Which name, é?", (self.folder / "question-codex-1.md").read_text(encoding="utf-8"))

    def test_a_vote_that_follows_the_order_does_not_count(self):
        text = "WINNER?\nX: tea\nY: coffee\n"
        self.assertIn("codex: X\n", self.run_crew(text, "--swap")[1])
        self.assertIn("codex: undecided, it follows the order", self.run_crew("always X " + text, "--swap")[1])

    def test_only_a_chosen_letter_is_a_vote(self):
        for answer, letter in (("WINNER: Y", "Y"), ("**Winner:** x", "X"), ("WINNER: X or Y\nSorry. WINNER: Y", "Y"),
                               ("WINNER: X or Y", None), ("Both are fine", None), (None, None)):
            with self.subTest(answer=answer):
                self.assertEqual(crew.vote(answer, 1), letter)
        self.assertEqual(crew.vote("WINNER: Y", 2), "X")

    def test_swap_needs_both_lines(self):
        with self.assertRaises(SystemExit):
            self.run_crew("X: tea\n", "--swap")

    def test_no_answer_is_said_with_its_reason(self):
        code, said = self.run_crew("FAIL")
        self.assertEqual(code, 1)
        self.assertEqual(said.count("NO ANSWER: exit 1: limit reached"), 2)
        self.assertFalse((self.folder / "question-codex-1.md").exists())

    def test_a_tool_that_hangs_is_stopped(self):
        self.assertIn("NO ANSWER: no answer in 1 s", self.run_crew("SLEEP", "--only", "codex", "--limit", "1")[1])

    def test_who_is_away_missing_or_unwanted_is_not_asked(self):
        away = {"away": {"codex": "2027-01-31"}}
        self.assertEqual(list(crew.crew(away, today=datetime.date(2027, 1, 30))[0]), ["claude"])
        self.assertEqual(list(crew.crew(away, today=datetime.date(2027, 1, 31))[0]), ["codex", "claude"])
        self.assertEqual(list(crew.crew({}, without=["claude"])[0]), ["codex"])
        asked, left = crew.crew({"programs": {"codex": str(self.folder / "gone.exe")}})
        self.assertEqual((list(asked), left), (["claude"], ["codex: codex not found"]))

    def test_a_wrong_name_in_the_settings_is_refused(self):
        for given in ({"program": {}}, {"models": {"cloude": "x"}}):
            self.settings.write_text(json.dumps(given), encoding="utf-8")
            with self.subTest(given=given), self.assertRaises(SystemExit):
                crew.settings()


class LockTest(unittest.TestCase):
    def command(self, who):
        with tempfile.TemporaryDirectory() as folder:
            command, typed, env = crew.ASK[who]("tool", "model", "the question", Path(folder))
            files = {path.name: path.read_text(encoding="utf-8") for path in Path(folder).rglob("*.json")}
        return command, typed, env, files

    def test_every_tool_is_closed(self):
        command = self.command("claude")[0]
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertTrue({"--safe-mode", "--strict-mcp-config"} <= set(command))
        command = self.command("codex")[0]
        self.assertEqual(command[command.index("-s") + 1], "read-only")
        command = self.command("gemini")[0]
        closed = json.loads(command[command.index("--settings") + 1])["permissions"]
        self.assertEqual(closed["allow"], [])
        self.assertTrue({"read_file(*)", "write_file(*)", "command(*)", "mcp(*)"} <= set(closed["deny"]))
        for who in ("deepseek", "hy4"):
            command, _, env, files = self.command(who)
            self.assertEqual(json.loads(files["opencode.json"])["permissions"], [{"action": "*", "resource": "*", "effect": "deny"}])
            self.assertIn("OPENCODE_CONFIG_DIR", env)
            self.assertNotIn("--auto", command)

    def test_a_batch_file_never_gets_the_question_as_an_argument(self):
        with tempfile.TemporaryDirectory() as folder:
            batch = Path(folder) / "tool.cmd"
            batch.touch()
            for who in crew.ASK:
                in_argument = "the question" in self.command(who)[0]
                asked, left = crew.crew({"programs": {who: str(batch)}}, only=[who])
                self.assertEqual((list(asked), len(left)), ([], 1) if in_argument else ([who], 0), who)


if __name__ == "__main__":
    unittest.main()
