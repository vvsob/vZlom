"""Generate countertest programs with the team's contest API."""
import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import coverage, diverse, explore, search, stress
from .common import PROTOCOL, freeze, load_inputs, read, write_json


ENDPOINT = "https://hack-contest.hse-hack-club.ru/v1/chat/completions"
MODEL = "Qwen/Qwen3-Coder-Next"
DEFAULT_MAX_TOKENS = 4096
PLAN_INSTRUCTION = (
    "Given the problem and the submission, develop your own plan for a Python generator that prints "
    "one legal counterexample. Return only your plan in plain text. The generator can call "
    "run_reference, run_submission and agrees on complete inputs."
)
INSTRUCTION = (
    "Find a counterexample to the submitted program. Return Python 3 code that prints one complete legal "
    "input on which the submission fails. Return JSON with python_lines, an array of source lines. "
    "The generator has no stdin. The following functions are available: run_reference(data: str) -> str "
    "and run_submission(data: str) -> str return stdout; agrees(data: str) -> bool checks the submission "
    "with the task checker. Each data argument is a complete input. Calls may raise OracleError with a "
    "kind attribute. The generator has 64 function calls and 64 underlying program runs in total."
)

FORMAT = {"type": "json_schema", "json_schema": {
    "name": "python_generator", "strict": True,
    "schema": {"type": "object", "properties": {"python_lines": {"type": "array", "items": {"type": "string"}}},
               "required": ["python_lines"], "additionalProperties": False},
}}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _credential():
    key = os.environ.get("TEAM_API_KEY", "").strip()
    if not key:
        file = Path.home() / ".config/hahaton/team.key"
        if file.is_file():
            key = file.read_text().strip()
    if not key:
        raise RuntimeError("Set TEAM_API_KEY or put the team key in ~/.config/hahaton/team.key")
    return key


def public_retry_context(value):
    """Also redact diagnostics in retry contexts frozen by older runs."""
    if isinstance(value, list):
        return [public_retry_context(item) for item in value]
    if not isinstance(value, dict):
        return value
    hidden = {"invalid_input_reasons"}
    if value.get("status") in {"invalid_input", "generator_invalid_input", "outside_checker"} or value.get("invalid_input_reasons"):
        hidden.update(("detail", "diagnostic"))
    return {key: public_retry_context(item) for key, item in value.items() if key not in hidden}


def _payload(statement, source, max_tokens, plan=None, retry=None):
    if retry and "grammar_round" in retry:
        from . import grammar
        return grammar.payload(statement, source, MODEL, max_tokens, plan, retry)
    if retry and "coverage_round" in retry:
        return coverage.payload(statement, source, MODEL, max_tokens, plan, retry)
    if retry and "quickcheck_round" in retry:
        from . import quickcheck
        return quickcheck.payload(statement, source, MODEL, max_tokens, plan, retry)
    if retry and "diverse_round" in retry:
        return diverse.payload(statement, source, MODEL, max_tokens, plan, retry)
    if retry and "explore_round" in retry:
        return explore.payload(statement, source, MODEL, max_tokens, plan, retry)
    if retry and "search_round" in retry:
        return search.payload(statement, source, MODEL, max_tokens, plan, retry)
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    if plan is None:
        instruction = PLAN_INSTRUCTION
        if retry and "instruction" in retry:
            instruction += " " + retry["instruction"]
            user += "\n\nYour earlier plan for this submission\n" + retry["plan"]
            user += "\n\nLocal execution status\n" + json.dumps(retry["observation"])
        return dict(model=MODEL, temperature=0.6, max_tokens=max_tokens,
                    messages=[dict(role="system", content=instruction), dict(role="user", content=user)])
    instruction = INSTRUCTION
    if retry and retry.get("coder_instruction"):
        instruction += " " + retry["coder_instruction"]
    user += "\n\nYour plan from the previous request\n" + plan
    if retry and retry.get("explicit_code_format"):
        user += ("\n\nNow return executable Python 3 source in python_lines. Each item is one line of "
                 "source code with indentation. Your code must print the complete input when executed. "
                 "If the plan already gives a literal input, write Python code that prints it.")
    return dict(model=MODEL, temperature=0.6, max_tokens=max_tokens, response_format=FORMAT,
                messages=[dict(role="system", content=instruction), dict(role="user", content=user)])


def _decode(content):
    """Accept a JSON array of source lines or a direct Python response."""
    blocks = re.findall(r"(?ims)^ {0,3}```(?:json|python3?|py)?[ \t]*\r?\n(.*?)^ {0,3}```[ \t]*$", content)
    for candidate in [content.strip(), *reversed(blocks)]:
        try:
            parsed = json.loads(candidate)
        except (ValueError, RecursionError):
            source = candidate
        else:
            lines = parsed.get("python_lines") if isinstance(parsed, dict) else None
            if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
                continue
            source = "\n".join(lines)
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        if tree.body and not all(isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                                 for node in tree.body):
            return source.rstrip("\r\n")
    return ""


def _post(payload, key, *, endpoint=None):
    request = Request(endpoint or ENDPOINT, data=json.dumps(payload).encode("utf-8"),
                      headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                      method="POST")
    with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=240) as response:
        return json.load(response)


def _code_from(content, payload, mode):
    if payload.get("response_format") == stress.FORMAT:
        return stress.compile_slots(content)
    if mode == "grammar-draw":
        from . import grammar
        return grammar.compile_constructor(content, mode)
    if mode == coverage.MODE:
        return coverage.compile_constructor(content)
    if mode == "quick-draw":
        from . import quickcheck
        return quickcheck.compile_constructor(content, mode)
    if mode == diverse.MODE:
        return diverse.compile_constructor(content)
    if mode and mode.startswith("explore-"):
        return explore.compile_constructor(content, mode)
    if mode:
        return search.compile_constructor(content, mode)
    return _decode(content)


def _decoded_response(content, payload, mode, verbatim_tail):
    code = _code_from(content, payload, mode)
    if code or not verbatim_tail or not mode or "response_format" in payload:
        return code
    openings = list(re.finditer(r"(?im)^ {0,3}```(?:python3?|py)[ \t]*\r?\n", content))
    if not openings:
        return ""
    tail = content[openings[-1].end():]
    return _code_from(tail, payload, mode) if "```" not in tail else ""


def _generate_one(directory, payload, key, stop, text_mode, code_mode=None, verbatim_tail=False, check_stop=None):
    structured = "response_format" in payload
    text_file = directory / "request-text.json"
    for attempt in range(4):
        if check_stop:
            check_stop()
        if stop.is_set():
            raise RuntimeError("Team API phase stopped")
        request_file = "request.json"
        actual = payload
        if structured and (text_mode.is_set() or text_file.exists()):
            actual = {k: v for k, v in payload.items() if k != "response_format"}
            freeze(text_file, actual)
            request_file = text_file.name
        try:
            raw = _post(actual, key)
        except HTTPError as exc:
            with exc:
                detail = exc.read(8192).decode(errors="replace").lower()
            if exc.code == 429 and ("insufficient_quota" in detail or "недостаточно квоты" in detail):
                stop.set()
                raise RuntimeError("Team API token quota exhausted (HTTP 429)") from None
            if (exc.code in (400, 422) and "response_format" in actual and
                    any(term in detail for term in ("response_format", "response format", "json_schema", "json schema"))):
                text_mode.set()
                continue
            if exc.code == 429 and attempt < 3:
                retry_after = exc.headers.get("Retry-After", "")
                seconds = min(60, int(retry_after) if retry_after.isdigit() else 2**attempt)
                stop.wait(max(1, seconds))
                continue
            stop.set()
            raise RuntimeError(f"Team API returned HTTP {exc.code} for {directory}") from None
        except (URLError, TimeoutError, OSError, ValueError):
            stop.set()
            raise RuntimeError(f"Team API transport or response decoding failed for {directory}") from None
        try:
            choice = raw["choices"][0]
            content = choice["message"]["content"]
            if not isinstance(content, str) or (not structured and not code_mode and not content.strip()):
                raise ValueError
            if raw.get("model", MODEL) != MODEL:
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            stop.set()
            raise RuntimeError(f"Unexpected team API completion for {directory}") from None
        code = _decoded_response(content, payload, code_mode, verbatim_tail) if structured or code_mode else ""
        result = dict(content=content, code=code, model=MODEL,
                      finish_reason=choice.get("finish_reason"), usage=raw.get("usage"), id=raw.get("id"),
                      request_file=request_file)
        write_json(directory / "response.json", result)
        return
    stop.set()
    raise RuntimeError(f"Team API could not complete the request for {directory}")


def generate(archive: Path, run_dir: Path, ids: list[str], max_tokens: int = DEFAULT_MAX_TOKENS, workers: int = 4,
             retries=None, completion_cache=None, items=None, verbatim_tail=False, check_stop=None, compare_output_tokens=False):
    """Request one independently written generator per submission."""
    if max_tokens < 1 or workers < 1:
        raise ValueError("Token and worker limits must be positive")
    if items is None:
        items = load_inputs(archive)
    if len(ids) != len(set(ids)) or any(pid not in items for pid in ids):
        raise ValueError("Submission IDs must be distinct and present in the archive")
    stop, text_mode = Event(), Event()
    for stage in ("plan", "code"):
        if check_stop:
            check_stop()
        pending = []
        for pid in ids:
            directory = run_dir / pid / stage
            directory.mkdir(parents=True, exist_ok=True)
            plan = read(run_dir / pid / "plan/response.json")["content"] if stage == "code" else None
            retry = public_retry_context(retries[pid]) if retries else None
            mode = None
            if stage == "code" and retry and "search_round" in retry:
                mode = retry.get("mode") or search.mode_at(retry["search_round"])
            payload = _payload(*items[pid], max_tokens, plan, retry)
            if compare_output_tokens:
                payload["messages"][0]["content"] += (
                    " The contest platform validates task constraints and judges the final input. "
                    "Local input checks cover only basic text format and size. When both programs "
                    "return stdout, agrees compares whitespace-separated tokens. For tasks with "
                    "multiple valid answers or tolerance rules, use the statement and raw oracle "
                    "outputs to distinguish a genuine error from an allowed difference."
                )
            if retry and "platform_status" in retry:
                payload["messages"][-1]["content"] += (
                    "\n\nContest platform verdict on your previous input for this submission "
                    "(AC = countertest confirmed, WA = countertest unsuccessful): " + retry["platform_status"]
                )
            if stage == "plan" and retry and "latest_execution" in retry:
                payload["messages"][-1]["content"] += (
                    "\n\nMost recent execution for this submission\n" + json.dumps(retry["latest_execution"])
                )
            if stage == "plan" and retry and retry.get("stdin_plan"):
                payload["messages"][-1]["content"] += (
                    "\n\nBegin your plan with a short stdin contract derived from this statement and "
                    "the submitted reader. Describe the fields in their read order, including any "
                    "outer structure, dependent lengths and repetition. For one legal candidate of "
                    "your own choosing, write the exact complete stdin string passed in ONE oracle "
                    "call, with explicit line breaks, and trace its consumption through end of input. "
                    "State how the requested generator interface returns that entire string. "
                    "Then plan how to test the mathematical output against the reference."
                )
            if retry and retry.get("batch_instances"):
                payload["messages"][0]["content"] += (
                    " Test mathematical output differences on legal inputs where both programs complete normally."
                )
                payload["messages"][-1]["content"] += (
                    "\n\nUse the full input grammar to cover many different mathematical instances per "
                    "comparison. If the specification permits independent cases, requests, or repeated "
                    "operations in one file, construct diverse legal batches, deriving all counts and "
                    "global bounds from the constructed objects. Vary allowed outer multiplicities and "
                    "positions independently across files as well as the inner data. Keep each batch "
                    "economical to evaluate and retain a focused candidate for your strongest hypothesis. "
                    "For single-instance grammars vary legal structures between calls. Each emitted value "
                    "must already be a complete input to the given program."
                )
            if retry and retry.get("semantic_correction"):
                payload["messages"][0]["content"] += (
                    " This experiment tests mathematical outputs on legal inputs where both programs finish normally."
                )
                if stage == "plan":
                    payload["messages"][-1]["content"] += (
                        "\n\nWork as a code reviewer. Quote a short expression, condition or output operation "
                        "from the actual program that you would correct, and give your own minimally revised "
                        "mathematical rule. Derive when the two rules return different results and trace "
                        "both on a realizable input. Specify the measurable relation your constructor "
                        "must attain. If the rules agree on that input, revise your hypothesis."
                    )
                else:
                    payload["messages"][-1]["content"] += (
                        "\n\nImplement the distinguishing construction in your own plan. Ensure the actual "
                        "constructed values attain its necessary relations. Return a concise complete module "
                        "in the requested interface. Generate repetitive data algorithmically."
                    )
            if retry and retry.get("inverse_construction"):
                payload["messages"][0]["content"] += (
                    " Check the numerical or combinatorial answer on inexpensive admissible instances "
                    "for which both solutions finish normally."
                )
                if stage == "plan":
                    payload["messages"][-1]["content"] += (
                        "\n\nDerive the intended mathematical answer independently. Work backwards: choose "
                        "a relation between intermediate values that would separate the submitted rule "
                        "from the intended rule. Treat the relation as a constraint to solve when "
                        "constructing inputs. Describe how to compute the values again on the constructed "
                        "object, and how to vary it while preserving that relation. If the construction "
                        "fails your own check, select another. Prioritize a small executable construction."
                    )
                else:
                    payload["messages"][-1]["content"] += (
                        "\n\nImplement your own inverse construction with cheap bounded calculations. "
                        "Use the requested interface, emitting complete admissible files. Prefer "
                        "candidates that attain the condition derived in your plan."
                    )
            if retry and retry.get("related_cases"):
                payload["messages"][0]["content"] += (
                    " Test the mathematical answers of normally terminating runs on economical legal inputs."
                )
                payload["messages"][-1]["content"] += (
                    "\n\nDerive from the specification a transformation of admissible mathematical objects "
                    "that preserves the answer or changes it in a provable way. Choose small base objects "
                    "with known answers and construct many related objects, varying their representation "
                    "and structure. Favor transformations under which the submitted computation makes a "
                    "different decision. Direct the existing generator interface to emit your actual "
                    "complete admissible files so the real checker can judge the answers."
                )
            if retry and retry.get("reference_guidance"):
                payload["messages"][0]["content"] += (
                    " Investigate mathematical outputs on small admissible cases with normally completing programs."
                )
                payload["messages"][-1]["content"] += (
                    "\n\nUse the actual reference answer as a measurement during construction when the "
                    "interface permits oracle calls. Choose a compact legal base and a meaningful variation. "
                    "First arrange to test the exact candidate you analyzed. Use observed mathematical answers "
                    "on your own legal probes to choose the next variation, especially where the reference "
                    "changes its decision. Work within the oracle allowance, reserving calls for the driver. "
                    "Choose inexpensive transformations and test a range of genuinely different outcomes. "
                    "Where the interface precludes oracle calls, implement the corresponding cheap mathematical "
                    "check locally and let the driver verify it. Your hypothesis and all inputs are your own."
                )
            if retry and retry.get("multiple_families"):
                payload["messages"][0]["content"] += (
                    " Compare only mathematical results on inexpensive admissible examples."
                )
                payload["messages"][-1]["content"] += (
                    "\n\nBuild a small portfolio WITHIN this generator. Select three mathematically "
                    "independent hypotheses about the answer. For each, identify the critical variable "
                    "and give a compact realizable family. Spend the first few generated examples cycling "
                    "through all three families, then vary that family's critical variable. Use a family "
                    "selector in the requested interface or mix the three in legal batches. Share one "
                    "serializer and common helpers. Check that each family appears in the actual first "
                    "few candidates even when the driver starts at an extreme parameter. Keep all three "
                    "implementations short enough to finish the module."
                )
            if retry and retry.get("ranked_domain"):
                payload["messages"][0]["content"] += (
                    " Investigate ordinary numerical or combinatorial answers on compact, admissible instances."
                )
                payload["messages"][-1]["content"] += (
                    "\n\nFrom the statement choose a small structured domain of legal mathematical objects. "
                    "Give a deterministic way to enumerate that domain by integer rank with little duplication. "
                    "Keep the essential mathematical relation even at the smallest scale. Where legal, place "
                    "whole consecutive blocks of different ranks into one file so every object in a small "
                    "stratum is tested before moving on. Include structurally distinct strata at intermediate "
                    "scales. Implement the enumeration lazily in the requested interface and share one serializer."
                )
            if stage == "code" and retry and retry.get("compact_source"):
                payload["messages"][0]["content"] += (
                    " Put the executable functions first. Emit only the requested source in its required "
                    "format, without explanatory comments, docstrings or a restatement of the plan. "
                    "Construct repeated objects using expressions and loops. Finish the module and stop."
                )
            freeze(directory / "request.json", payload)
            res = directory / "response.json"
            if res.exists():
                saved = read(res)
                if (saved.get("model") != MODEL or not isinstance(saved.get("content"), str)
                        or (stage == "plan" and not saved["content"].strip())
                        or (stage == "code" and saved.get("code") != _decoded_response(saved["content"], payload, mode, verbatim_tail))):
                    raise ValueError(f"Invalid cached response at {res}")
                if saved.get("request_file") == "request-text.json":
                    text_mode.set()
            else:
                request_name = "request.json"
                actual = payload
                if "response_format" in payload and (text_mode.is_set() or (directory / "request-text.json").exists()):
                    actual = {k: v for k, v in payload.items() if k != "response_format"}
                    request_name = "request-text.json"
                hit = completion_cache.lookup(pid, stage, actual) if completion_cache else None
                if hit is None:
                    pending.append((directory, payload, mode))
                    continue
                source, response = hit
                freeze(directory / request_name, actual)
                content = response["content"]
                write_json(res, dict(model=MODEL, content=content,
                                     code=_decoded_response(content, payload, mode, verbatim_tail) if stage == "code" else "",
                                     finish_reason=response.get("finish_reason"), id=response.get("id"),
                                     usage=None, cached_usage=response.get("cached_usage") or response.get("usage"),
                                     cached_from=str(source), request_file=request_name))
        if pending:
            key = _credential()

            def send(pair):
                directory, request, mode = pair
                _generate_one(directory, request, key, stop, text_mode, mode, verbatim_tail, check_stop)

            send(pending[0])
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(send, pending[1:]))
