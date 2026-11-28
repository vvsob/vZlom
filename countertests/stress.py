"""Compile model-written candidate constructors into one differential test generator."""
import ast
import json

SLOTS = tuple(f"slot_{i}" for i in range(8))
FORMAT = {"type": "json_schema", "json_schema": {
    "name": "eight_generators", "strict": True,
    "schema": {"type": "object", "properties": {
        key: {"type": "array", "items": {"type": "string"}} for key in SLOTS},
        "required": list(SLOTS), "additionalProperties": False},
}}


def compile_slots(content):
    try:
        obj = json.loads(content)
    except ValueError:
        stripped = content.strip().splitlines()
        if len(stripped) < 3 or stripped[0].strip().lower() not in ("```json", "```") or stripped[-1].strip() != "```":
            return ""
        try:
            obj = json.loads("\n".join(stripped[1:-1]))
        except ValueError:
            return ""
    if not isinstance(obj, dict):
        return ""
    blocks = []
    for key in SLOTS:
        lines = obj.get(key)
        if not isinstance(lines, list) or not all(isinstance(s, str) for s in lines):
            continue
        src = "\n".join(lines)
        try:
            if ast.parse(src).body:
                blocks.append(src)
        except (SyntaxError, ValueError, RecursionError):
            continue
    if not blocks:
        return ""
    return "blocks = " + repr(blocks) + "\n" + DRIVER


DRIVER = '''import contextlib
import io
import random

fallback = None
seen = set()
for index, block in enumerate(blocks):
    captured = io.StringIO()
    random.seed(index)
    helpers = {"__name__": "__main__", "run_reference": run_reference,
               "run_submission": run_submission, "agrees": agrees, "OracleError": OracleError}
    try:
        with contextlib.redirect_stdout(captured):
            exec(compile(block, "<candidate>", "exec"), helpers)
    except SystemExit:
        pass
    except Exception:
        continue
    candidate = captured.getvalue()
    if not candidate.strip() or candidate in seen:
        continue
    seen.add(candidate)
    try:
        matches = agrees(candidate)
    except OracleError as error:
        if error.kind in ("budget", "query_limit"):
            if fallback is not None:
                print(fallback, end="")
            break
        continue
    if not matches:
        print(candidate, end="")
        break
    if fallback is None:
        fallback = candidate
else:
    if fallback is not None:
        print(fallback, end="")
'''
