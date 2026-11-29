"""Online pipeline uploads generated files and trusts only platform verdicts."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import online
from countertests import __main__ as cli
from countertests.common import write_json

GENERATOR_JSON = json.dumps({"python_lines": ["print('1')"]})


class OnlineTests(unittest.TestCase):
    def test_model_has_long_generation_timeout(self):
        reply = {"choices": [{"message": {"content": "plan"}, "finish_reason": "stop"}]}
        with patch.object(online, "request_json", return_value=reply) as request:
            online._model([{"role": "user", "content": "test"}], 4096, "test-token")
        self.assertEqual(request.call_args.kwargs["timeout"], 240)

    def test_schema_request_falls_back_if_endpoint_rejects_it(self):
        reply = {"choices": [{"message": {"content": GENERATOR_JSON}, "finish_reason": "stop"}]}
        with patch.object(online, "request_json", side_effect=[
            RuntimeError("Platform HTTP 400: unsupported response_format"), reply,
        ]) as request:
            online._model([{"role": "user", "content": "test"}], 4096, "test-token",
                          response_format=online.CODE_FORMAT)
        self.assertEqual(request.call_count, 2)
        self.assertIn("response_format", request.call_args_list[0].kwargs["body"])
        self.assertNotIn("response_format", request.call_args_list[1].kwargs["body"])

    def test_cli_resumes_after_transient_platform_timeout(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "problems.zip"
            archive.write_bytes(b"archive")
            write_json(root / "run/protocol.json", {"version": 4})
            args = cli.parser().parse_args([
                "run", "--policy", "online", "--archive", str(archive), "--run-dir", str(root / "run"),
            ])
            with patch.object(cli.online, "run", side_effect=[
                RuntimeError("Platform connection failed: TimeoutError"),
                {"own": ["1-1"], "total": 1, "rounds": 1},
            ]) as run, patch.object(cli.time, "sleep") as sleep:
                cli.execute(args)
            self.assertEqual(run.call_count, 2)
            sleep.assert_called_once_with(15)

    def test_interrupted_stage_reuses_original_request(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            old_messages = [{"role": "system", "content": "old plan"}]
            write_json(folder / "plan/request.json", {
                "model": online.MODEL, "temperature": 0.6,
                "max_tokens": 100, "messages": old_messages,
            })
            with patch.object(online, "_model", return_value={"content": "saved plan"}) as model:
                result = online._stage(folder, "plan", [{"role": "system", "content": "new plan"}],
                                       200, "test-token")
            self.assertEqual(result["content"], "saved plan")
            model.assert_called_once_with(old_messages, 100, "test-token")

    def test_round_upload_and_resume(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "problems.zip"
            with ZipFile(archive, "w") as source:
                source.writestr("1/statement.md", "# Test\nPrint one number")
                source.writestr("1/1-correct.py", "print(1)")
                source.writestr("1/1-1.py", "print(0)")
            uploads = []

            def model(messages, max_tokens, token, response_format=None):
                self.assertEqual(token, "test-token")
                if messages[0]["content"] == online.PLAN_SYSTEM + online.GENERATOR_PLAN_SUFFIX:
                    return {"content": "Use the smallest legal input", "finish_reason": "stop"}
                self.assertEqual(response_format, online.CODE_FORMAT)
                return {"content": GENERATOR_JSON, "finish_reason": "stop"}

            def platform(path, token, *, body=None, headers=None, retries=3):
                self.assertEqual(token, "test-token")
                if path == "/api/v1/submissions":
                    self.assertEqual(headers["X-Filename"], "submission.zip")
                    uploaded = root / "uploaded.zip"
                    uploaded.write_bytes(body)
                    with ZipFile(uploaded) as z:
                        uploads.append((z.namelist(), z.read("1-1.in")))
                    return {"submission_id": "abc"}
                self.assertEqual(path, "/api/v1/submissions/abc")
                return {"state": "DONE", "submission_id": "abc", "results": {"1-1": "HACKED"}}

            with patch.object(online, "credential", return_value="test-token"), patch.object(
                online, "_model", side_effect=model
            ) as calls, patch.object(online, "request_json", side_effect=platform), patch.object(
                online, "_execute_generator", return_value=("1\n", "")
            ):
                first = online.run(archive, root / "run", rounds=2)
                history_path = root / "run/rounds.json"
                history = online.read(history_path)
                history[0]["hacked"] = history[0].pop("accepted")
                history[0]["results"]["1-1"]["status"] = "HACKED"
                write_json(history_path, history)
                progress_path = root / "run/rounds/01/progress.json"
                progress = online.read(progress_path)
                progress["results"]["1-1"]["status"] = "HACKED"
                write_json(progress_path, progress)
                second = online.run(archive, root / "run", rounds=2)
            self.assertEqual(first, second)
            self.assertEqual(first["own"], ["1-1"])
            self.assertEqual(first["rounds"], 1)
            self.assertEqual(uploads, [(["1-1.in"], b"1\n")])
            self.assertEqual(calls.call_count, 2)
            self.assertIn("print('1')", (root / "run/rounds/01/1-1/generator.py").read_text())
            self.assertEqual(online.read(history_path)[0]["results"]["1-1"]["status"], "AC")
            self.assertEqual(online.read(history_path)[0]["accepted"], ["1-1"])
            self.assertEqual(online.read(progress_path)["results"]["1-1"]["status"], "AC")

    def test_short_round_uploads_one_batch(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "problems.zip"
            with ZipFile(archive, "w") as source:
                source.writestr("1/statement.md", "# Test\nPrint one number")
                source.writestr("1/1-correct.py", "print(1)")
                source.writestr("1/1-1.py", "print(0)")
                source.writestr("1/1-2.py", "print(0)")
            events = []

            def model(messages, max_tokens, token, response_format=None):
                if messages[0]["content"] == online.PLAN_SYSTEM + online.GENERATOR_PLAN_SUFFIX:
                    events.append("plan")
                    return {"content": "Try 1", "finish_reason": "stop"}
                return {"content": GENERATOR_JSON, "finish_reason": "stop"}

            def platform(path, token, *, body=None, headers=None, retries=3):
                if path == "/api/v1/submissions":
                    events.append("upload")
                    uploaded = root / "uploaded.zip"
                    uploaded.write_bytes(body)
                    with ZipFile(uploaded) as z:
                        self.assertEqual(z.namelist(), ["1-1.in", "1-2.in"])
                    return {"submission_id": "abc"}
                return {"state": "DONE", "submission_id": "abc",
                        "results": {"1-1": "HACKED", "1-2": ["NOT_HACKED"]}}

            with patch.object(online, "credential", return_value="test-token"), patch.object(
                online, "_model", side_effect=model
            ), patch.object(online, "request_json", side_effect=platform), patch.object(
                online, "_execute_generator", return_value=("1\n", "")
            ), patch.object(
                online, "COOLDOWN", 0
            ):
                result = online.run(archive, root / "run", rounds=1)
            self.assertEqual(result["own"], ["1-1"])
            self.assertEqual(events, ["plan", "plan", "upload"])
            self.assertEqual(online.read(root / "run/rounds/01/progress.json")["results"]["1-2"]["status"],
                             "WA")

    def test_dedicated_time_memory_and_runtime_rounds(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "problems.zip"
            with ZipFile(archive, "w") as source:
                source.writestr("1/statement.md", "Time limit 2 seconds, memory limit 256 MiB")
                source.writestr("1/1-1.py", "print(0)")
            plans = []
            uploads = []

            def model(messages, max_tokens, token, response_format=None):
                system = messages[0]["content"]
                if system == online.TIME_ARITHMETIC_SYSTEM:
                    return {"content": "VALID: all bounds checked", "finish_reason": "stop"}
                if system == online.TIME_REVIEW_SYSTEM:
                    return {"content": "APPROVE_TL\nReviewed plan with checked bounds", "finish_reason": "stop"}
                if system.endswith(online.GENERATOR_PLAN_SUFFIX):
                    plans.append(system.removesuffix(online.GENERATOR_PLAN_SUFFIX))
                    return {"content": "Stress the program", "finish_reason": "stop"}
                return {"content": GENERATOR_JSON, "finish_reason": "stop"}

            def platform(path, token, *, body=None, headers=None, retries=3):
                if path == "/api/v1/submissions":
                    uploads.append(body)
                    return {"submission_id": str(len(uploads))}
                number = int(path.rsplit("/", 1)[-1])
                return {"state": "DONE", "results": {
                    "1-1": "HACKED" if number == 4 else ["NOT_HACKED"],
                }}

            with patch.object(online, "credential", return_value="test-token"), patch.object(
                online, "_model", side_effect=model
            ), patch.object(online, "request_json", side_effect=platform), patch.object(
                online, "_execute_generator", return_value=("1\n", "")
            ), patch.object(
                online, "COOLDOWN", 0
            ):
                result = online.run(archive, root / "run", rounds=4)
            self.assertEqual(result["own"], ["1-1"])
            self.assertEqual(plans, [online.PLAN_SYSTEM, online.TIME_PLAN_SYSTEM,
                                     online.MEMORY_PLAN_SYSTEM, online.RUNTIME_PLAN_SYSTEM])
            self.assertEqual(len(uploads), 4)
            self.assertEqual(online.read(root / "run/rounds.json")[-1]["results"]["1-1"]["status"], "AC")
            time_plan = online.read(root / "run/rounds/02/1-1/plan_time_v3/request.json")
            self.assertEqual(time_plan["max_tokens"], 1024)
            self.assertIn("TRACE", time_plan["messages"][0]["content"])
            arithmetic = online.read(root / "run/rounds/02/1-1/plan_time_arithmetic_v2/request.json")
            self.assertEqual(arithmetic["max_tokens"], 256)
            review = online.read(root / "run/rounds/02/1-1/plan_time_review_v2/request.json")
            self.assertIn("VALID: all bounds checked", review["messages"][1]["content"])
            time_code = online.read(root / "run/rounds/02/1-1/code_v3_time/request.json")
            self.assertIn("Stress the program", time_code["messages"][1]["content"])
            self.assertNotIn("n = 5", online.TIME_CODE_SYSTEM)

    def test_time_round_does_not_generate_without_approved_hypothesis(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            calls = []

            def model(messages, max_tokens, token, response_format=None):
                system = messages[0]["content"]
                calls.append(system)
                if system == online.TIME_ARITHMETIC_SYSTEM:
                    return {"content": "VALID: t=1, n=200000, values 0..199999", "finish_reason": "stop"}
                if system == online.TIME_REVIEW_SYSTEM:
                    return {"content": "NO_TL_HYPOTHESIS\nThe early return stops the repeated work.",
                            "finish_reason": "stop"}
                return {"content": "HOT_PATH: claimed loop\nCASE: t=1, n=200000\nTRACE: unknown\nWORK: unknown",
                        "finish_reason": "stop"}

            with patch.object(online, "_model", side_effect=model):
                status = online._candidate("1-1", ("limits", "source"), folder, 4096,
                                           "test-token", None, "time")
            self.assertEqual(status, "no_tl_hypothesis")
            self.assertEqual(len(calls), 3)
            self.assertFalse((folder / "input.txt").exists())
            self.assertEqual(online.read(folder / "candidate.json")["status"], status)

    def test_platform_status_names_are_translated(self):
        self.assertEqual(online._status("HACKED"), "AC")
        self.assertEqual(online._status(["NOT_HACKED"]), "WA")
        self.assertEqual(online._display_response({"results": {"1-1": "HACKED",
                                                      "1-2": ["NOT_HACKED", "INVALID_TEST"]}}),
                         {"results": {"1-1": "AC", "1-2": ["WA", "INVALID_TEST"]}})

    def test_elapsed_interval_flushes_before_next_candidate(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "problems.zip"
            with ZipFile(archive, "w") as source:
                source.writestr("1/statement.md", "# Test\nPrint one number")
                source.writestr("1/1-correct.py", "print(1)")
                source.writestr("1/1-1.py", "print(0)")
                source.writestr("1/1-2.py", "print(0)")
            names = []
            events = []
            release_second_plan = Event()
            plans = 0

            def model(messages, max_tokens, token, response_format=None):
                nonlocal plans
                if messages[0]["content"] == online.PLAN_SYSTEM + online.GENERATOR_PLAN_SUFFIX:
                    plans += 1
                    if plans == 2:
                        events.append("second_plan_started")
                        if not release_second_plan.wait(2):
                            raise AssertionError("First batch was not flushed while generation continued")
                        events.append("second_plan_finished")
                    return {"content": "plan", "finish_reason": "stop"}
                return {"content": GENERATOR_JSON, "finish_reason": "stop"}

            def platform(path, token, *, body=None, headers=None, retries=3):
                if path == "/api/v1/submissions":
                    uploaded = root / "uploaded.zip"
                    uploaded.write_bytes(body)
                    with ZipFile(uploaded) as z:
                        names.append(z.namelist())
                    if len(names) == 1:
                        events.append("first_upload")
                        release_second_plan.set()
                    return {"submission_id": str(len(names))}
                pid = names[int(path.rsplit("/", 1)[-1]) - 1][0][:-3]
                return {"state": "DONE", "results": {pid: "HACKED"}}

            with patch.object(online, "credential", return_value="test-token"), patch.object(
                online, "_model", side_effect=model
            ), patch.object(online, "request_json", side_effect=platform), patch.object(
                online, "_execute_generator", return_value=("1\n", "")
            ), patch.object(
                online, "BATCH_INTERVAL", 0.25
            ), patch.object(online, "COOLDOWN", 0):
                result = online.run(archive, root / "run", rounds=1)
            self.assertEqual(result["own"], ["1-1", "1-2"])
            self.assertEqual(names, [["1-1.in"], ["1-2.in"]])
            self.assertEqual(events, ["second_plan_started", "first_upload", "second_plan_finished"])

    def test_generator_parsing_and_isolated_execution(self):
        self.assertFalse(online._valid_input(""))
        self.assertFalse(online._valid_input("x\x00y"))
        self.assertEqual(online._parse_generator(GENERATOR_JSON), "print('1')\n")
        self.assertEqual(online._parse_generator('["print(3)"]'), "print(3)\n")
        self.assertEqual(online._parse_generator('{"python_lines":["n=int(input())","print(n)"]}'), "")
        self.assertEqual(online._parse_generator("```python\nprint(2)\n```"), "print(2)\n")
        self.assertEqual(online._parse_generator("not Python or JSON"), "")
        with TemporaryDirectory() as scratch:
            path = Path(scratch) / "generator.py"
            path.write_text("print(1)\nprint(5)\nprint(*range(1, 6))\n")
            data, detail = online._execute_generator(path)
            self.assertEqual((data, detail), ("1\n5\n1 2 3 4 5\n", ""))
            path.write_text(f"open({str(Path(scratch) / 'forbidden')!r}, 'w').write('x')\n")
            data, detail = online._execute_generator(path)
            self.assertEqual(data, "")
            self.assertIn("PermissionError", detail)
            self.assertFalse((Path(scratch) / "forbidden").exists())
            home_file = Path(__file__).resolve().parents[1] / "README.md"
            path.write_text(f"print(open({str(home_file)!r}).read())\n")
            data, detail = online._execute_generator(path)
            self.assertEqual(data, "")
            self.assertIn("PermissionError", detail)

    def test_invalid_generator_is_retried_with_code(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            responses = [
                {"content": "Use an increasing array", "finish_reason": "stop"},
                {"content": "VALID: all values within bounds", "finish_reason": "stop"},
                {"content": "APPROVE_TL", "finish_reason": "stop"},
                {"content": '{"python_lines":["print(', "finish_reason": "length"},
                {"content": json.dumps({"python_lines": ["print(1)", "print(300)",
                                                        "print(*range(1, 301))"]}),
                 "finish_reason": "stop"},
            ]
            with patch.object(online, "_model", side_effect=responses) as model:
                status = online._candidate("5-1", ("Five numbers", "print(0)"), folder,
                                           4096, "test-token", None, "time")
            self.assertEqual(status, "ready")
            self.assertEqual((folder / "input.txt").read_text(),
                             "1\n300\n" + " ".join(map(str, range(1, 301))) + "\n")
            self.assertEqual(model.call_count, 5)


if __name__ == "__main__":
    unittest.main()
