"""Exercise round-robin constructors and content-based cross-round diversity."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from countertests import common, diverse, generation, rounds
from test_strict import make_archive


class DiverseTests(unittest.TestCase):
    def test_families_and_prior_ac(self):
        with TemporaryDirectory() as tmp:
            root, archive = Path(tmp) / "run", Path(tmp) / "example.zip"
            make_archive(archive)
            pid = "2-1"
            protocol = dict(ids=[pid], target_ids=[pid], max_tokens=4096, policy="diverse16",
                            version=2, strategy=generation.PROTOCOL, archive_sha256=common.digest(archive))
            raw = iter(["first plan", "def make_cases():\n    yield '6\\n6\\n'", "another plan",
                        "def cases_a(seed, scale):\n    return '6\\n6\\n'\n"
                        "def cases_b(seed, scale):\n    return '8\\n8\\n'\n"
                        "def cases_c(seed, scale):\n    return '6\\n9\\n'"])

            def reply(req, key):
                return {"choices": [{"message": {"content": next(raw)}}]}

            with patch.object(generation, "_credential", return_value="local"), patch.object(
                    generation, "_post", side_effect=reply) as calls:
                for _ in range(2):
                    self.assertEqual(rounds.evaluate(archive, root, protocol, workers=1, max_rounds=2)["own"], [pid])
                self.assertEqual(calls.call_count, 4)
            summary = common.read(root / "rounds/02/probe-diversity.json")[pid]
            self.assertEqual(summary, dict(requested=3, compared=3, previously_ac=1, new_ac=1,
                                           repeated_ac_fallback=0))
            row = common.read(root / "rounds.json")[-1]
            self.assertEqual(row["lane"], "diverse")
            self.assertEqual(row["probe_diversity"], summary)
            self.assertEqual((root / pid / "input.txt").read_text(), "6\n9\n")

    def test_even_rotation(self):
        calls = []

        def function(name):
            def construct(seed, scale):
                calls.append((name, seed, scale))
                return name
            return construct

        source = "\n".join(f"def cases_{name}(seed, scale):\n    return callbacks['{name}'](seed, scale)" for name in "abc")
        selected = []
        def select(candidates, **kwargs):
            selected.extend(next(candidates) for _ in range(9))
            return ""
        exec(diverse.compile_constructor(source), dict(select_case=select, callbacks={n: function(n) for n in "abc"}))
        self.assertEqual(selected, list("abcbcacab"))
        self.assertEqual(len(set(calls)), 9)
