"""Fixed global attempts, no cross-submission evidence, and generation limits."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from countertests import common, generation, rounds
from countertests.__main__ import main
from test_strict import make_archive


class Fast16Tests(unittest.TestCase):
    def test_fourth_round_solves_with_exploration(self):
        with TemporaryDirectory() as tmp:
            root, archive = Path(tmp) / "run", Path(tmp) / "example.zip"
            make_archive(archive)
            pid = "2-1"
            protocol = dict(ids=[pid], target_ids=[pid], version=2, strategy=generation.PROTOCOL,
                            policy="fast16", max_tokens=4096, archive_sha256=common.digest(archive))
            replies = iter([
                "first plan", "def make_cases():\n    yield '6\\n6\\n'",
                "second plan", "def make_case(seed, scale):\n    return '6\\n6\\n'",
                "third plan", "def make_case(seed):\n    return '6\\n6\\n'",
                "fourth plan", "def make_case(seed):\n    return '6\\n9\\n'",
            ])

            def reply(request, key):
                return {"choices": [{"message": {"content": next(replies)}}]}

            with patch.object(generation, "_credential", return_value="local"), patch.object(
                    generation, "_post", side_effect=reply) as calls:
                result = rounds.evaluate(archive, root, protocol, workers=1, jobs=1, max_rounds=4)
                self.assertEqual(result["own"], [pid])
                self.assertEqual(calls.call_count, 8)
                rounds.evaluate(archive, root, protocol, workers=1, jobs=1, max_rounds=4)
                self.assertEqual(calls.call_count, 8)

            one = common.read(root / "rounds/01" / pid / "plan/request.json")
            item = common.load_inputs(archive)[pid]
            standalone = generation._payload(*item, 4096, retry={"search_round": 1})
            self.assertEqual(one, standalone)
            self.assertEqual(common.read(root / "policy.json")["schedule"], [list(s) for s in rounds.FAST16])
            self.assertEqual(common.read(root / "rounds/04/protocol.json")["lane"], "explore")
            self.assertEqual(common.read(root / "rounds/03/protocol.json")["oracle_budget"]["max_runs"], 384)
            self.assertEqual((root / pid / "input.txt").read_text(), "6\n9\n")

    def test_judge_rejects_runs_without_autonomous_plan_code(self):
        with TemporaryDirectory() as tmp:
            archive = Path(tmp) / "example.zip"
            make_archive(archive)
            for version, strategy in [(1, "standalone"), (2, "standalone")]:
                with self.subTest(version=version):
                    root = Path(tmp) / str(version)
                    common.write_json(root / "protocol.json", dict(
                        version=version, strategy=strategy, ids=["2-1"], target_ids=["2-1"],
                        archive_sha256=common.digest(archive)))
                    argv = ["countertests", "judge", "--archive", str(archive), "--run-dir", str(root)]
                    with patch.object(sys, "argv", argv):
                        self.assertEqual(main(), 1)
                    self.assertFalse((root / "metrics.json").exists())

    def test_limit_and_legacy_offline_replay(self):
        with TemporaryDirectory() as tmp:
            root, archive = Path(tmp) / "old", Path(tmp) / "example.zip"
            make_archive(archive)
            protocol = dict(ids=["2-1"], target_ids=["2-1"], version=2, strategy=generation.PROTOCOL,
                            model=generation.MODEL, endpoint=generation.ENDPOINT, max_tokens=4096,
                            archive_sha256=common.digest(archive))
            common.freeze(root / "protocol.json", protocol)
            common.freeze(root / "policy.json", {"rounds": 75, "target_own": 1})
            with self.assertRaisesRegex(ValueError, "16"):
                rounds.evaluate(archive, root, protocol, workers=2, max_rounds=17)
            argv = ["countertests", "run", "--archive", str(archive), "--run-dir", str(root)]
            with patch.object(sys, "argv", argv), patch.object(rounds, "evaluate") as evaluate:
                self.assertEqual(main(), 1)
                evaluate.assert_not_called()
            common.write_json(root / "metrics.json", {"own": [], "pooled": []})
            argv[1] = "judge"
            with patch.object(sys, "argv", argv), patch.object(rounds, "evaluate") as evaluate:
                self.assertEqual(main(), 0)
                self.assertEqual(evaluate.call_args.kwargs["max_rounds"], 75)
                self.assertNotIn("workers", evaluate.call_args.kwargs)
