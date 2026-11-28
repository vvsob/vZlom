"""Combinatorial parameter coverage and execution of self-declared generators."""
import itertools
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from countertests import common, coverage, generation, rounds
from test_strict import make_archive


class CoverageTests(unittest.TestCase):
    def test_pairwise_121_rows_for_12_mixed_axes(self):
        levels = [list(range(11 - j % 5)) for j in range(12)]
        rows = list(coverage.pairwise_rows(levels))
        self.assertEqual(len(rows), 121)
        for i, j in itertools.combinations(range(12), 2):
            self.assertEqual({(row[i], row[j]) for row in rows}, set(itertools.product(levels[i], levels[j])))

    def test_all_values_within_declared_ranges(self):
        ranges = [(-100, 100), (999, 999), (0, 10**30), (-1, 2), (10, 11), (-777, -400)]
        rows = list(coverage.parameter_rows(ranges))
        self.assertEqual(len(rows), 512)
        self.assertEqual(rows, list(coverage.parameter_rows(ranges)))
        self.assertEqual(rows[0], [lo for lo, _ in ranges])
        self.assertEqual(rows[2], [hi for _, hi in ranges])
        for row in rows:
            self.assertTrue(all(lo <= value <= hi for value, (lo, hi) in zip(row, ranges)))
        levels = coverage.selected_levels(1, 100)
        self.assertTrue({1, 2, 99, 100, 63, 64, 65} <= set(levels))

    def test_coverage_lane_uses_model_bounds_and_real_checker(self):
        with TemporaryDirectory() as tmp:
            root, archive = Path(tmp) / "run", Path(tmp) / "example.zip"
            make_archive(archive)
            pid = "2-1"
            protocol = dict(ids=[pid], target_ids=[pid], max_tokens=4096, policy="coverage16",
                            version=2, strategy=generation.PROTOCOL, archive_sha256=common.digest(archive))
            raw = iter(["first plan", "def make_cases():\n    yield '6\\n6\\n'", "second plan",
                        "def make_case(seed, scale):\n    return '6\\n6\\n'", "control values",
                        "def bounds():\n    return {'a': (6, 9), 'b': (6, 9)}\n"
                        "def build(params, rng):\n    return f\"{params['a']}\\n{params['b']}\\n\""])

            def reply(req, key):
                return {"choices": [{"message": {"content": next(raw)}}]}

            with patch.object(generation, "_credential", return_value="local"), patch.object(
                    generation, "_post", side_effect=reply) as calls:
                for _ in range(2):
                    result = rounds.evaluate(archive, root, protocol, workers=1, max_rounds=3)
                    self.assertEqual(result["own"], [pid])
                self.assertEqual(calls.call_count, 6)
            self.assertEqual(common.read(root / "rounds/03/protocol.json")["lane"], "coverage")
            self.assertEqual(common.read(root / "rounds.json")[-1]["probe_diversity"]["compared"], 4)
            self.assertEqual((root / pid / "input.txt").read_text(), "6\n9\n")
