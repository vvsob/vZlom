"""Verify adaptive routing, data boundaries and real differential selection."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import adaptive, families, generation, rounds, search
from countertests.common import digest, read, write_json


class AdaptiveTests(unittest.TestCase):
    def test_repair_feedback_is_own_and_bounded(self):
        with TemporaryDirectory() as temp:
            previous = Path(temp)
            item = previous / "2-1"
            write_json(item / "code/response.json", {"content": "z" * 5000, "finish_reason": "length"})
            write_json(item / "plan/response.json", {"content": "p" * 4000})
            write_json(item / "verdict.json", {"status": "invalid_input", "detail": "invalid line count",
                       "preview": "ILLEGAL INPUT", "against": {"2-2": {"status": "RE", "output": "OTHER"}}})
            ctx = adaptive.context("2-1", previous, 2, {"2-1": {"action": "construct", "mode": "parameterized"}})
            self.assertEqual(ctx["action"], "repair")
            self.assertEqual(ctx["mode"], "parameterized")
            self.assertNotIn("diagnostic", ctx["observation"])
            self.assertNotIn("invalid line count", str(ctx))
            self.assertLessEqual(len(ctx["evidence"]["previous_code_excerpt"]), 2200)
            self.assertNotIn("ILLEGAL INPUT", str(ctx))
            self.assertNotIn("OTHER", str(ctx))

    def test_filter_screens_locally_and_requires_both_functions(self):
        src = ("def make_case(seed):\n    return str(seed) + '\\n'\n"
               "def worth_probing(data):\n    return 100 if int(data) == 3123 else 0")
        self.assertEqual(search.compile_constructor("def make_case(seed): return str(seed)", "filter"), "")
        code = search.compile_constructor(src, "filter")
        seen = []
        def select(items):
            seen.extend(items)
            return ""
        exec(code, {"select_case": select, "print": lambda *args, **kwargs: None})
        self.assertEqual(seen[0], "3123\n")
        self.assertEqual(len(set(seen)), 32)

    def test_low_diversity_uses_wide_budget_and_measured_evidence(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "archive.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("2/statement.md", "Лимиты первого этапа: 2 секунды CPU, 256 МиБ.\n"
                           "Найдите НОД.\n**Ввод**\n```\n12\n14\n```\n**Вывод**\n```\n2\n```\n")
                z.writestr("2/2-correct.py", "# PRIVATE_REFERENCE\nimport math\nprint(math.gcd(int(input()),int(input())))")
                z.writestr("2/2-1.py", "print(min(int(input()),int(input())))")
            out = root / "run"
            ids = ["2-1"]
            protocol = dict(ids=ids, target_ids=ids, policy="adaptive", version=2, strategy=generation.PROTOCOL,
                            max_tokens=4096, archive_sha256=digest(archive))
            def post(request, key):
                system, user = (m["content"] for m in request["messages"])
                self.assertNotIn("PRIVATE_REFERENCE", user)
                if system.startswith(search.CODE_PREFIX):
                    if "Implement make_case(seed, scale)" in user:
                        content = "def make_case(seed, scale):\n    return '6\\n6\\n'"
                    else:
                        content = "def make_case(seed):\n    return '6\\n6\\n' if not seed else '6\\n9\\n'"
                else:
                    if "Previous local execution status" in user:
                        self.assertIn("previous_code_excerpt", user)
                        self.assertIn('"reference_stdout_prefix": "6', user)
                        self.assertIn('"distinct_requested_inputs": 1', user)
                        self.assertIn("192 real candidate pairs", user)
                    content = "My own plan."
                return {"choices": [{"message": {"content": content}}]}
            with patch.object(generation, "_credential", return_value="test"), patch.object(
                    generation, "_post", side_effect=post) as api:
                for _ in range(2):
                    result = rounds.evaluate(archive, out, protocol, workers=1, jobs=1, max_rounds=3)
                    self.assertEqual(result["own"], ids)
                    self.assertEqual(api.call_count, 4)
            folder = rounds.round_dir(out, 2)
            self.assertEqual(read(folder / "protocol.json")["adaptive_choices"]["2-1"]["action"], "wide")
            oracle = read(folder / "2-1/verdict.json")["oracles"]
            self.assertEqual(oracle["budget"], families.WIDE_BUDGET)
            self.assertEqual(oracle["runs"], dict(reference=2, submission=2))
