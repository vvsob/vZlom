"""Search policy code contracts and a real local plan/code/check/retry cycle."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import generation, rounds, search, stress
from countertests.common import digest, read


class SearchPolicyTests(unittest.TestCase):
    def test_requires_callable_source(self):
        for bad in ("6\n9\n", "6 9", '["6","9"]', "print('6\\n9')"):
            self.assertEqual(search.compile_constructor(bad, "iterator"), "")
        for mode, src in (("iterator", "def make_cases():\n    yield 'ok'"),
                          ("parameterized", "def make_case(seed, scale):\n    return str(seed + scale)")):
            self.assertTrue(search.compile_constructor("```python\n" + src + "\n```", mode))

    def test_initial_text_then_structured_slots(self):
        with TemporaryDirectory() as temp:
            archive = Path(temp) / "archive.zip"
            out = Path(temp) / "run"
            with ZipFile(archive, "w") as z:
                z.writestr("2/statement.md", "Лимиты первого этапа: 2 секунды CPU, 256 МиБ.\n"
                           "Найдите НОД двух натуральных чисел.\n"
                           "**Ввод**\n```\n12\n14\n```\n**Вывод**\n```\n2\n```\n")
                z.writestr("2/2-correct.py", "import math\nprint(math.gcd(int(input()),int(input())))")
                z.writestr("2/2-1.py", "print(min(int(input()),int(input())))")
            ids = ["2-1"]
            p = dict(ids=ids, target_ids=ids, policy="search", version=2, strategy=generation.PROTOCOL,
                     max_tokens=4096, archive_sha256=digest(archive))
            def post(req, key):
                system, user = [m["content"] for m in req["messages"]]
                if system.startswith(search.CODE_PREFIX):
                    self.assertIn("My previous decision.", user)
                    if "response_format" in req:
                        self.assertEqual(req["response_format"], stress.FORMAT)
                        self.assertIn("Previous local execution status", user)
                        result = json.dumps({k: ["print(6)", "print(9)"] for k in stress.SLOTS})
                    else:
                        self.assertIn("make_cases()", user)
                        result = "def make_cases():\n    yield '6\\n6\\n'"
                else:
                    self.assertIn("180 words", system)
                    result = "My previous decision."
                return {"choices": [{"message": {"content": result}}]}
            with patch.object(generation, "_credential", return_value="test"), patch.object(
                    generation, "_post", side_effect=post) as api:
                for _ in range(2):
                    result = rounds.evaluate(archive, out, p, workers=1, jobs=1, max_rounds=3)
                    self.assertEqual(api.call_count, 4)
                    self.assertEqual(result["own"], ids)
                    self.assertEqual(read(out / "rounds.json")[-1]["round"], 2)
                    for index in (1, 2):
                        verdict = read(rounds.round_dir(out, index) / "2-1/verdict.json")
                        self.assertEqual(verdict["oracles"]["distinct_inputs"], 1)
                    self.assertEqual((out / "2-1/input.txt").read_bytes(), b"6\n9\n")
