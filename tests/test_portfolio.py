"""All lanes derive their own context and exact-request cache never supplies verdicts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import common, generation, rounds, search, stress
from countertests.completion_cache import CompletionCache


class PortfolioTests(unittest.TestCase):
    def test_interleaved_lanes_rejudge_exact_raw_completions(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "example.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("2/statement.md", "Лимиты первого этапа: 2 секунды CPU, 256 МиБ.\n"
                           "Найдите НОД.\n**Ввод**\n```\n12\n14\n```\n**Вывод**\n```\n2\n```\n")
                z.writestr("2/2-correct.py", "import math\nprint(math.gcd(int(input()),int(input())))")
                z.writestr("2/2-1.py", "print(min(int(input()),int(input())))")
            protocol = dict(ids=["2-1"], target_ids=["2-1"], version=2, strategy=generation.PROTOCOL, max_tokens=4096,
                            model=generation.MODEL, endpoint=generation.ENDPOINT, archive_sha256=common.digest(archive))
            standalone, out = root / "standalone", root / "portfolio"
            single = dict(protocol, policy="search")
            common.freeze(standalone / "protocol.json", single)

            def post(req, key):
                system, user = [m["content"] for m in req["messages"]]
                if req.get("response_format") == stress.FORMAT:
                    result = json.dumps({k: ["print(6)", "print(9)"] for k in stress.SLOTS})
                elif req.get("response_format") == generation.FORMAT:
                    result = json.dumps({"python_lines": ["print(5)", "print(5)"]})
                elif system.startswith(search.CODE_PREFIX):
                    result = ("def make_cases():\n    yield '6\\n6\\n'\n"
                              "def make_case(seed, scale):\n    return f'{seed+1}\\n{seed+1}\\n'")
                else:
                    result = "My plan " + str(hash(user + system))
                return {"choices": [{"message": {"content": result}}]}

            with patch.object(generation, "_credential", return_value="test"), patch.object(
                    generation, "_post", side_effect=post) as api:
                self.assertEqual(rounds.evaluate(archive, standalone, single, workers=1, max_rounds=2)["own"], ["2-1"])
                self.assertEqual(api.call_count, 4)
                # Poison artifacts that must never influence the consumer, including compiled code.
                source = standalone / "rounds/02/2-1"
                (source / "input.txt").write_text("forged")
                (source / "verdict.json").write_text("forged")
                code_path = source / "code/response.json"
                common.write_json(code_path, dict(common.read(code_path), code="print('forged')"))
                portfolio = dict(protocol, policy="portfolio")
                cache = CompletionCache([standalone], portfolio, out)
                result = rounds.evaluate(archive, out, portfolio, workers=1, max_rounds=6, completion_cache=cache)
                self.assertEqual(result["own"], ["2-1"])
                self.assertEqual(api.call_count, 8)
                history = common.read(out / "rounds.json")
                self.assertEqual([(r["lane"], r["lane_round"]) for r in history],
                                 [("search", 1), ("default", 1), ("adaptive", 1), ("search", 2)])
                self.assertEqual((out / "2-1/input.txt").read_bytes(), b"6\n9\n")
                for stage in ("plan", "code"):
                    copied = out / "rounds/04/2-1" / stage
                    self.assertEqual(common.read(copied / "request.json"), common.read(source / stage / "request.json"))
                    reply = common.read(copied / "response.json")
                    self.assertTrue(reply["cached_from"])
                    self.assertIsNone(reply["usage"])
                    request = common.read(copied / "request.json")
                    for key, changed in (("model","other"), ("temperature",0), ("max_tokens",10),
                                         ("provider",{}), ("messages",[])):
                        self.assertIsNone(cache.lookup("2-1", stage, dict(request, **{key:changed})))
                self.assertIsNone(cache.lookup("9-1", "plan", request))
