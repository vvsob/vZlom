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
from .common import freeze, load_inputs, read, write_json


ENDPOINT = "https://hack-contest.hse-hack-club.ru/v1/chat/completions"
MODEL = "Qwen/Qwen3-Coder-Next"
PROTOCOL = "autonomous-plan-code"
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

# Kept for replay of the historical archive_cycles study.
ORACLE = """During generation you can CALL the actual archived programs, already compiled, as predeclared Python functions:
run_reference(stdin: str) -> str returns the reference stdout; run_submission(stdin: str) -> str returns this submission's stdout.
agrees(stdin: str) -> bool runs both programs and compares answers with the task's real local checker, including multiple valid answers. Do not define or import these helpers. Do not reimplement either program.
Write an actual deterministic stress test: construct varied small, legal, complete input strings and call agrees(candidate) in a loop. When it returns False, immediately print that candidate and stop. Use at most 32 candidate pairs (64 program invocations). Cache/skip duplicates and keep a valid fallback. A check may raise OracleError with a .kind field (for example invalid_input, reference_error or budget); skip unusable samples. For a single canonical output you may call both raw functions and compare whitespace-delimited tokens. For constructive outputs use agrees. Your program takes no stdin. Print exactly one whole chosen input; never print oracle outputs or diagnostics."""
LOOP = """Write Python code for a DIFFERENTIAL TEST LOOP. Output a JSON object with python_lines (array of executable Python source lines).
Your Python runs in a judge that ALREADY provides three callable functions. Each takes a str containing a complete legal input:
run_reference(data) -> str executes the author's correct program and returns stdout.
run_submission(data) -> str executes the submitted program and returns stdout.
agrees(data) -> bool checks both using the official task semantics. It reuses their cached stdout. It is required if several outputs may be correct.
The generator must ACTUALLY CALL these functions at runtime. A generator that only prints an input is incomplete. Never define, mock or import the helpers yourself.
Use this executable shape and replace make_cases() with your own varied small legal inputs. Choose cases with different structures and mathematical relationships. Stay within 32 pairs.
fallback = None
for s in make_cases():
    try:
        expected = run_reference(s)
        actual = run_submission(s)
        different = expected.split() != actual.split() and not agrees(s)
    except OracleError as err:
        if err.kind in ("submission_timeout", "submission_memory"):
            different = True
        else:
            continue
    if different:
        print(s, end="")
        break
    if fallback is None:
        fallback = s
else:
    if fallback is not None:
        print(fallback, end="")
Only print a final input. Do not read stdin and do not reimplement either solution. The submitted source and plan help design make_cases()."""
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
        if retry:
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


def _post(payload, key):
    request = Request(ENDPOINT, data=json.dumps(payload).encode("utf-8"),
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


def _generate_one(directory, payload, key, stop, text_mode, code_mode=None):
    structured = "response_format" in payload
    text_file = directory / "request-text.json"
    for attempt in range(4):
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
        code = _code_from(content, payload, code_mode) if structured or code_mode else ""
        result = dict(content=content, code=code, model=MODEL,
                      finish_reason=choice.get("finish_reason"), usage=raw.get("usage"), id=raw.get("id"),
                      request_file=request_file)
        write_json(directory / "response.json", result)
        return
    stop.set()
    raise RuntimeError(f"Team API could not complete the request for {directory}")


def generate(archive: Path, run_dir: Path, ids: list[str], max_tokens: int = DEFAULT_MAX_TOKENS, workers: int = 4,
             retries=None, completion_cache=None):
    """Request one independently written generator per submission."""
    if max_tokens < 1 or workers < 1:
        raise ValueError("Token and worker limits must be positive")
    items = load_inputs(archive)
    if len(ids) != len(set(ids)) or any(pid not in items for pid in ids):
        raise ValueError("Submission IDs must be distinct and present in the archive")
    stop, text_mode = Event(), Event()
    for stage in ("plan", "code"):
        pending = []
        for pid in ids:
            directory = run_dir / pid / stage
            directory.mkdir(parents=True, exist_ok=True)
            plan = read(run_dir / pid / "plan/response.json")["content"] if stage == "code" else None
            retry = retries[pid] if retries else None
            mode = None
            if stage == "code" and retry and "search_round" in retry:
                mode = retry.get("mode") or search.mode_at(retry["search_round"])
            payload = _payload(*items[pid], max_tokens, plan, retry)
            freeze(directory / "request.json", payload)
            res = directory / "response.json"
            if res.exists():
                saved = read(res)
                if (saved.get("model") != MODEL or not isinstance(saved.get("content"), str)
                        or (stage == "plan" and not saved["content"].strip())
                        or (stage == "code" and saved.get("code") != _code_from(saved["content"], payload, mode))):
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
                                     code=_code_from(content, payload, mode) if stage == "code" else "",
                                     finish_reason=response.get("finish_reason"), id=response.get("id"),
                                     usage=None, cached_usage=response.get("cached_usage") or response.get("usage"),
                                     cached_from=str(source), request_file=request_name))
        if pending:
            key = _credential()

            def send(pair):
                directory, request, mode = pair
                _generate_one(directory, request, key, stop, text_mode, mode)

            send(pending[0])
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(send, pending[1:]))
