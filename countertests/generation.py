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

from . import stress
from .common import freeze, load_inputs, read, write_json


ENDPOINT = "https://hack-contest.hse-hack-club.ru/v1/chat/completions"
MODEL = "Qwen/Qwen3-Coder-Next"
STRATEGIES = ("control", "predict", "last", "predictlast", "blindcoder", "search", "oracle", "oracle-slots", "oracle-loop")

PLANNER = (
    "Design one counterexample for this competitive programming submission. Give a short working note "
    "(up to 140 words) with exact input or a precise construction. "
    "Identify a suspicious branch, boundary or resource bottleneck. Choose a concrete legal test likely to expose it."
)
PREDICT = (
    " Before committing, explicitly derive the correct answer and trace the exact submitted answer on that same input. "
    "If they agree or are both permitted, revise the witness. For a resource failure justify the operation or allocation count instead."
)
CODER = (
    "Write a standalone Python 3 generator that prints exactly one complete legal input for the supplied contest task. "
    "Use the planning note critically. Return only JSON with python_lines, an array of executable Python lines, "
    'including indentation. Example: {"python_lines":["n = 3","print(n)","print(*range(1,n+1))"]}. '
    "No stdin, files, processes or network. Avoid prose. If the task is single case, print only one case. "
    "Use a fixed seed for randomness."
)
SEARCH = (
    "Use the budget inside your Python generator to search for a witness instead of copying the first proposed example. "
    "For small inputs implement a cheap independent specification and the relevant part of the submitted algorithm; "
    "generate varied legal inputs and print the first difference. For constructive tasks compare feasibility or objective, "
    "not exact strings. For a performance bug choose one valid expensive case. Always print exactly one complete legal "
    "input, using your strongest fallback if search finds none. Keep the search bounded to one CPU second."
)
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


def _payload(statement, source, strategy, max_tokens, plan=None):
    user = "Problem statement\n" + statement
    if plan is None or strategy != "blindcoder":
        user += "\n\nSubmitted program\n" + source
    if plan is None:
        system = PLANNER + (PREDICT if strategy in ("predict", "predictlast") else "")
    else:
        system = {"oracle-slots": stress.INSTRUCTION, "oracle-loop": LOOP}.get(strategy, CODER)
        user += "\n\nUnverified plan from the same model:\n" + plan
        if strategy in ("last", "predictlast", "search", "oracle", "oracle-slots", "oracle-loop"):
            user += "\n\nYour task now:\n" + system
            if strategy == "search":
                user += "\n" + SEARCH
            elif strategy == "oracle-slots":
                user += "\n" + stress.GUIDE
            elif strategy == "oracle":
                user += "\n" + ORACLE
    payload = dict(model=MODEL, temperature=0.6, max_tokens=max_tokens,
                   messages=[dict(role="system", content=system), dict(role="user", content=user)])
    if plan is not None:
        payload["response_format"] = stress.FORMAT if strategy == "oracle-slots" else FORMAT
    return payload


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


def _generate_one(directory, payload, key, stop, text_mode):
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
            if not isinstance(content, str):
                raise ValueError
            if raw.get("model", MODEL) != MODEL:
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            stop.set()
            raise RuntimeError(f"Unexpected team API completion for {directory}") from None
        decoder = stress.compile_slots if payload.get("response_format") == stress.FORMAT else _decode
        result = dict(content=content, code=decoder(content) if structured else "", model=MODEL,
                      finish_reason=choice.get("finish_reason"), usage=raw.get("usage"), id=raw.get("id"),
                      request_file=request_file)
        write_json(directory / "response.json", result)
        return
    stop.set()
    raise RuntimeError(f"Team API could not complete the request for {directory}")


def generate(archive: Path, run_dir: Path, ids: list[str], strategy: str = "oracle-slots",
             max_tokens: int = 2048, workers: int = 4, reuse_plans: Path | None = None):
    """Fill <id>/plan and <id>/code, skipping compatible cached completions."""
    if strategy not in STRATEGIES or max_tokens < 1 or workers < 1:
        raise ValueError("Unknown strategy or nonpositive token/worker limit")
    items = load_inputs(archive)
    if len(ids) != len(set(ids)) or any(pid not in items for pid in ids):
        raise ValueError("Submission IDs must be distinct and present in the archive")
    stop, text_mode = Event(), Event()
    key = None
    for stage in ("plan", "code"):
        pending = []
        for pid in ids:
            directory = run_dir / pid / stage
            directory.mkdir(parents=True, exist_ok=True)
            notes = None if stage == "plan" else read(run_dir / pid / "plan/response.json")["content"]
            payload = _payload(*items[pid], strategy, max_tokens, notes)
            freeze(directory / "request.json", payload)
            res = directory / "response.json"
            if res.exists():
                saved = read(res)
                if (saved.get("model") != MODEL or not isinstance(saved.get("content"), str)
                        or not isinstance(saved.get("code"), str)):
                    raise ValueError(f"Invalid cached response at {res}")
                if saved.get("request_file") == "request-text.json":
                    text_mode.set()
                continue
            if stage == "plan" and reuse_plans is not None:
                parent = reuse_plans / pid / "plan"
                if read(parent / "request.json") != payload:
                    raise ValueError(f"Reused plan request differs for {pid}")
                shared = read(parent / "response.json")
                if shared.get("model") != MODEL or not isinstance(shared.get("content"), str):
                    raise ValueError(f"Invalid saved plan for {pid}")
                write_json(res, dict(content=shared["content"], code="", model=MODEL,
                                     reused=True, finish_reason=shared.get("finish_reason"), id=shared.get("id")))
                continue
            pending.append((directory, payload))
        if pending:
            if key is None:
                key = _credential()
            def send(pair):
                _generate_one(*pair, key, stop, text_mode)
            # Probe before parallel work to catch quota and capability errors early.
            send(pending[0])
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(send, pending[1:]))
