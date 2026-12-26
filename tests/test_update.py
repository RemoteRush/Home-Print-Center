import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import update


class Updates(unittest.TestCase):
    def setUp(self):
        self.run = self.enterContext(patch.object(update, "run"))
        self.output = self.enterContext(patch.object(update, "output"))
        self.config = self.enterContext(patch.object(update.manage, "run"))
        self.config.return_value = (["docker", "compose"], {}, "home-print-center-production")

    def test_local_changes(self):
        for branch, status in [("feature", ""), ("main", " M README.md")]:
            self.output.side_effect = [branch, status]
            with self.assertRaises(ValueError):
                update.update(True, False)
        self.run.assert_not_called()

    def test_current_or_check_only(self):
        for target, check in [("old", False), ("new", True)]:
            self.output.side_effect = ["main", "", "old", target]
            update.update(True, check)
        self.config.assert_not_called()
        for args, _ in self.run.call_args_list:
            self.assertIn(args[1], ("fetch", "merge-base", "log"))

    def test_deploy(self):
        self.output.side_effect = ["main", "", "old", "new", "id", "image"]
        update.update(True, False)
        self.config.assert_called_once_with("check", production=True)
        commands = [args for args, _ in self.run.call_args_list]
        self.assertIn(("git", "merge", "--ff-only", "new"), commands)
        self.assertEqual(commands[-1][-2:], ("start", "--production"))

    def test_rollback(self):
        self.output.side_effect = ["main", "", "old", "new", "id", "image"]
        def fail(*cmd, **kwargs):
            if "start" in cmd:
                raise subprocess.CalledProcessError(1, cmd)
        self.run.side_effect = fail
        with self.assertRaises(subprocess.CalledProcessError):
            update.update(True, False)
        commands = [args for args, _ in self.run.call_args_list]
        self.assertIn(("git", "switch", "--detach", "old"), commands)
        self.assertIn("--no-build", commands[-1])
        self.assertIn("--wait", commands[-1])
