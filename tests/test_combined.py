"""Exercise the default combined mode using a simulated contest API."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import __main__ as cli, combined, common, online


class CombinedTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.archive = self.root / "problems.zip"
        self.run_dir = self.root / "run"
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("1/statement.md", "Print one number.")
            archive.writestr("1/1-1.py", "print(0)")
        self.args = cli.parser().parse_args([
            "run", "--archive", str(self.archive), "--run-dir", str(self.run_dir),
        ])

    def test_default_races_both_branches_and_stops_at_server_confirmation(self):
        barrier = Barrier(2, timeout=5)

        def model(messages, tokens, key, response_format=None):
            if response_format is None:
                barrier.wait()
                return {"content": "My exact plan"}
            self.assertIn("Your generator plan\nMy exact plan", messages[-1]["content"])
            return {"content": "print(1)"}

        def platform(path, token, **kwargs):
            if path == "/api/v1/submissions":
                return {"submission_id": "sid"}
            self.assertEqual(path, "/api/v1/submissions/sid")
            return {"state": "DONE", "results": {"1-1": "HACKED"}}

        with patch.object(online, "credential", return_value="test"), \
             patch.object(online, "_model", side_effect=model) as qwen, \
             patch.object(online, "_execute_generator", return_value=("1\n", "")), \
             patch.object(online, "request_json", side_effect=platform) as api:
            cli.execute(self.args)
            cli.execute(self.args)
        self.assertEqual(self.args.policy, "combined")
        self.assertEqual(qwen.call_count, 4)
        self.assertEqual(api.call_count, 2)
        metrics = common.read(self.run_dir / "metrics.json")
        self.assertEqual(metrics["own"], ["1-1"])
        winner = metrics["first_confirmed"]["1-1"]
        self.assertEqual(winner["round"], 1)
        self.assertEqual((self.run_dir / winner["input"]).read_text(), "1\n")

    def test_each_lane_gets_ten_attempts_and_its_server_feedback(self):
        def model(messages, tokens, key, response_format=None):
            return {"content": "print(1)" if response_format else "Plan"}

        def platform(path, token, **kwargs):
            if path == "/api/v1/submissions":
                return {"submission_id": "sid"}
            return {"state": "DONE", "results": {"1-1": "NOT_HACKED"}}

        with patch.object(online, "credential", return_value="test"), \
             patch.object(online, "_model", side_effect=model) as qwen, \
             patch.object(online, "_execute_generator", return_value=("1\n", "")), \
             patch.object(online, "request_json", side_effect=platform) as api:
            cli.execute(self.args)
            cli.execute(self.args)
        self.assertEqual(qwen.call_count, 40)
        self.assertEqual(api.call_count, 2)
        for policy, mode in combined.MODES.items():
            item = self.run_dir / policy / "1-1/rounds/10/1-1"
            user = common.read(item / f"plan_{mode}/request.json")["messages"][-1]["content"]
            self.assertIn("WA = test did not break it): WA", user)
            self.assertEqual(common.read(item / "verdict.json")["status"], "WA")
