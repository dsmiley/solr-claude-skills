import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

PICK = str(pathlib.Path(__file__).with_name("pick.py"))


class PickTest(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.git("init", "-q", "-b", "target")
        self.git("config", "user.name", "me")
        self.git("config", "user.email", "me@example.org")
        self.git("config", "commit.gpgsign", "false")
        self.commit("base", "base")
        self.git("switch", "-q", "-c", "main")
        self.change = self.commit("change", "change (#1)", "--author=them <them@example.org>")
        self.git("switch", "-q", "target")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, content, message, *args):
        (self.dir / "file").write_text(content + "\n")
        self.git("add", "file")
        self.git("commit", "-q", "-m", message, *args)
        return self.git("rev-parse", "HEAD")

    def pick(self, *args):
        return json.loads(subprocess.run(
            [sys.executable, PICK, *args], cwd=self.dir, check=True, capture_output=True,
            text=True).stdout)

    def test_conflict_leaves_target_untouched(self):
        head = self.commit("other", "other")
        result = self.pick("pick", self.change, "target")
        branch = f"backport/target/1-{self.change[:12]}"
        self.assertEqual(
            ({"result": "conflict", "branch": branch, "files": ["file"]}, head, branch),
            (result, self.git("rev-parse", "target"), self.git("branch", "--show-current")))

    def test_reopen_keeps_author(self):
        head = self.git("rev-parse", "HEAD")
        self.assertEqual({"result": "clean"}, self.pick("pick", self.change, "target"))
        message_file = self.pick("reopen", "target")["message_file"]
        self.assertEqual(head, self.git("rev-parse", "target"))
        self.git("commit", "-q", "-F", message_file)
        self.assertEqual("them change (#1)", self.git("log", "-1", "--format=%an %s"))


if __name__ == "__main__":
    unittest.main()
