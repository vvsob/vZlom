import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import adaptive, common, generation, judge, rounds, sandbox
from countertests.oracle_sandbox import OracleError
from countertests.oracles import ProgramPair


class RetryDiagnosticsTests(unittest.TestCase):
    def test_next_planner_gets_only_its_own_last_failure_across_strategies(self):
        with TemporaryDirectory() as tmp:
            root, archive = Path(tmp) / "run", Path(tmp) / "cases.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("2/statement.md", "Лимиты первого этапа: 2 секунды CPU, 256 МиБ.\n"
                           "НОД\n**Ввод**\n```\n6\n9\n```\n**Вывод**\n```\n3\n```")
                z.writestr("2/2-correct.py", "import math\nprint(math.gcd(int(input()),int(input())))")
                for n in (1, 2):
                    z.writestr(f"2/2-{n}.py", f"print(0) # submission-{n}")
            ids = ["2-1", "2-2"]
            protocol = dict(version=2, strategy=generation.PROTOCOL, archive_sha256=common.digest(archive),
                            ids=ids, target_ids=ids, max_tokens=4096, policy="coverage16",
                            strict_own=True, retry_diagnostics=True)

            def respond(req, key):
                system, user = (m["content"] for m in req["messages"])
                content, finish = "Model plan", "stop"
                if "Implement the supplied plan" in system:
                    if "Implement make_cases()" in user:
                        if "submission-1" in user:
                            content = "def make_cases():\n    raise NameError('private_first_error')\n    yield ''"
                        else:
                            content, finish = "def make_cases(", "length"
                    else:
                        content = "def make_case(seed, scale):\n    return '6\\n9\\n'"
                return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}

            with patch.object(generation, "_credential", return_value="test"), patch.object(
                    generation, "_post", side_effect=respond):
                result = rounds.evaluate(archive, root, protocol, workers=1, jobs=1, max_rounds=2)
            self.assertEqual(result["own"], ids)
            for i, pid in enumerate(ids):
                folder = root / "rounds/02" / pid
                user = common.read(folder / "plan/request.json")["messages"][1]["content"]
                evidence = json.loads(user.split("Most recent execution for this submission\n")[1])
                self.assertEqual(evidence["round"], 1)
                if i == 0:
                    self.assertIn("NameError: private_first_error", evidence["diagnostic"])
                else:
                    self.assertEqual(evidence["code_finish_reason"], "length")
                    self.assertNotIn("private_first_error", user)
                coder = common.read(folder / "code/request.json")["messages"][1]["content"]
                self.assertNotIn("Most recent execution", coder)
                self.assertIn(common.read(folder / "plan/response.json")["content"], coder)

    def test_full_stdin_contract_only_changes_the_retry_planner(self):
        proto = dict(policy="coverage16", ids=["2-1"], max_tokens=4096)
        for index in (1, 2):
            _, base = rounds.round_setup(proto, proto["ids"], None, index)
            _, experiment = rounds.round_setup({**proto, "stdin_plan": True}, proto["ids"], None, index)
            self.assertNotIn("stdin_plan", base["2-1"])
            self.assertEqual(bool(experiment["2-1"].get("stdin_plan")), index == 2)
        saved = []
        def answer(request, key):
            saved.append(request)
            return {"choices": [{"message": {"content": "own plan"}, "finish_reason": "stop"}]}
        with TemporaryDirectory() as tmp, patch.object(generation, "_credential", return_value="test"), patch.object(
                generation, "_post", side_effect=answer):
            generation.generate(None, Path(tmp), proto["ids"], retries=experiment,
                                items={"2-1": ("statement", "program")})
        self.assertIn("short stdin contract", saved[0]["messages"][-1]["content"])
        self.assertNotIn("short stdin contract", saved[1]["messages"][-1]["content"])
        self.assertIn("own plan", saved[1]["messages"][-1]["content"])

    def test_batch_prompt_starts_after_the_common_first_round(self):
        proto = dict(policy="coverage16", ids=["2-1"], batch_inputs_from_round=2)
        for number in (1, 2, 16):
            _, context = rounds.round_setup(proto, proto["ids"], None, number)
            self.assertEqual(context["2-1"].get("batch_instances", False), number >= 2)

    def test_validator_rejections_only_expose_status(self):
        pair = ProgramPair(SimpleNamespace(number=8, submissions={"8-1": None}), "8-1")
        with self.assertRaises(OracleError) as err:
            pair("compare", "3 1\n1 2\n1 2\n")
        self.assertEqual(str(err.exception), "invalid_input")
        self.assertEqual(pair.summary()["invalid_inputs"], 1)
        self.assertNotIn("graph is disconnected", str(pair.summary()))

    def test_latest_attempt_reuses_own_hypothesis_only_after_validation_failure(self):
        with TemporaryDirectory() as temp:
            origin = Path(temp) / "07" / "2-1"
            common.write_json(origin / "code/response.json", {"content": "model source"})
            common.write_json(origin / "plan/response.json", {"content": "model plan"})
            counts = {"distinct_inputs": 5, "distinct_valid": 0, "distinct_compared": 0, "invalid_inputs": 5}
            row = {"status": "generator_no_legal_input", "against": {}, "oracles": counts,
                   "detail": "secret checker diagnostic"}
            feedback = adaptive.latest_attempt_feedback(origin, row)
            self.assertEqual((feedback["round"], feedback["inputs_requested"], feedback["inputs_compared"]), (7, 5, 0))
            self.assertEqual(feedback["previous_generator_response"], "model source")
            self.assertEqual(feedback["previous_plan"], "model plan")
            self.assertNotIn("secret", str(feedback))
            for valid, compared, rejected in [(1, 1, 4), (1, 0, 4), (0, 0, 0)]:
                counts.update(distinct_valid=valid, distinct_compared=compared, invalid_inputs=rejected)
                self.assertNotIn("next_step", adaptive.latest_attempt_feedback(origin, row))

    def test_resource12_retries_the_stdin_format_only_after_all_inputs_were_rejected(self):
        pid = "2-1"
        with TemporaryDirectory() as temp:
            origin = Path(temp) / "01" / pid
            common.write_json(origin / "plan/response.json", {"content": "own plan"})
            common.write_json(origin / "code/response.json", {"content": "own constructor"})
            for valid, compared, rejected, status, expect_hint in [
                (0, 0, 2, "generator_no_legal_input", True),
                (0, 0, 0, "invalid_input", True),
                (1, 0, 1, "candidate", False),
                (1, 1, 1, "candidate", False),
                (0, 0, 0, "no_candidate", False),
            ]:
                with self.subTest(valid=valid, compared=compared, rejected=rejected, status=status):
                    counts = dict(distinct_inputs=valid + rejected, distinct_valid=valid,
                                  distinct_compared=compared, invalid_inputs=rejected)
                    row = dict(status=status, against={}, oracles=counts, detail="private validator detail")
                    common.write_json(origin / "verdict.json", row)
                    coverage = adaptive.latest_attempt_feedback(origin, row)
                    _, retries = rounds.round_setup({"policy": "resource12"}, [pid], {pid: [origin]}, 2)
                    for plan in (None, "next plan"):
                        request = generation._payload("statement", "submission", 4096, plan, retries[pid])
                        user = request["messages"][-1]["content"]
                        self.assertEqual("from the first field through the end" in user, expect_hint)
                        if expect_hint:
                            self.assertIn(coverage["next_step"], user)
                            self.assertNotIn("private validator detail", user)

    def test_distinct_counts_separate_validated_from_compared(self):
        task = SimpleNamespace(number=2, reference="ref", submissions={"2-1": "sub"}, run=lambda p, d: "1")
        pair = ProgramPair(task, "2-1")
        with self.assertRaises(OracleError):
            pair("compare", "bad")
        for _ in range(2):
            pair("reference", "1\n2\n")
            pair("compare", "1\n3\n")
        stats = pair.summary()
        self.assertEqual((stats["distinct_inputs"], stats["distinct_valid"], stats["distinct_compared"]), (3, 2, 1))

    def test_output_only_comparison_skips_programs_without_answers(self):
        def run(program, data):
            if program == "sub":
                raise sandbox.SandboxError("runtime", "not a completed answer")
            return "1"
        task = SimpleNamespace(number=2, reference="ref", submissions={"2-1": "sub"},
                               normal_outputs_only=True, run=run)
        pair = ProgramPair(task, "2-1")
        with self.assertRaises(OracleError) as exc:
            pair("compare", "1\n2\n")
        self.assertEqual(exc.exception.kind, "no_answer")
        self.assertEqual(pair.summary()["distinct_compared"], 0)
        self.assertEqual(judge.run_target(task, "sub", "1\n2\n", None, "1")["status"], "no_answer")
        task.normal_outputs_only = False
        self.assertEqual(judge.run_target(task, "sub", "1\n2\n", None, "1")["status"], "RE")

    def test_accepted_example_only_uses_verified_input_from_own_completed_attempt(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "2-1"
            common.write_json(folder / "plan/response.json", {"content": "own earlier plan"})
            data = folder / "input.txt"
            data.write_text("1\n2\n")
            row = {"status": "judged", "against": {"2-1": {"status": "AC", "output": "1"}},
                   "reference": "1", "input_sha256": common.digest(data)}
            self.assertEqual(adaptive.last_accepted_example(folder, row)["stdin_excerpt"], data.read_text())
            data.write_text("wrong")
            with self.assertRaises(ValueError):
                adaptive.last_accepted_example(folder, row)
            self.assertIsNone(adaptive.last_accepted_example(folder, {"status": "invalid_input"}))

    def test_unclosed_markdown_only_recovers_an_entire_parseable_python_tail(self):
        source = "def make_cases():\n    yield 'a'"
        self.assertEqual(generation._decoded_response("```python\n" + source, {}, "iterator", True),
                         generation._code_from(source, {}, "iterator"))
        self.assertEqual(generation._decoded_response("```python\n" + source + "\n    if (", {}, "iterator", True), "")
        self.assertEqual(generation._decoded_response("```python\n" + source, {}, "iterator", False), "")

    def test_old_frozen_retries_hide_validator_reasons(self):
        old = {"latest_execution": {"status": "generator_no_legal_input",
                                    "diagnostic": "incorrect line count",
                                    "invalid_input_reasons": {"incorrect line count": 2}},
               "attempt_feedback": [{"status": "invalid_input", "detail": "graph disconnected"}]}
        self.assertEqual(generation.public_retry_context(old), {
            "latest_execution": {"status": "generator_no_legal_input"},
            "attempt_feedback": [{"status": "invalid_input"}]})
