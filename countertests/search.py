"""Alternate automatic policy: Qwen writes code for candidates, local code selects one."""
import ast
import json
import re

from . import adaptive, stress
from .search_prompts import SEARCH_STRATEGIES


SCHEDULE = (
    ("iterator", "Independently analyze the submission. Choose multiple distinct legal input constructions "
                 "and the order in which to test their instances."),
    ("slots", "Identify eight complementary legal inputs for this particular submission. "
              "Plan how each of eight independent short Python programs will produce one."),
    ("parameterized", "Target a time limit exceeded (TL) verdict for the submission on a legal input. "
                      "Use the statement and submitted code to identify what determines its running time. "
                      "Choose the construction and scale yourself so the submission exceeds the time limit "
                      "while the reference finishes within the contest limits."),
    ("iterator", "Target a memory limit exceeded (ML) verdict for the submission on a legal input. "
                 "Use the statement and submitted code to estimate peak memory in use at the same time. "
                 "Choose legal inputs that could push that peak above the memory limit while the reference "
                 "finishes within the contest limits."),
    ("slots", SEARCH_STRATEGIES[2][1]),
    ("parameterized", "Derive how runtime or intermediate storage actually depends on permitted input properties. "
                      "Generate reproducible alternatives where different properties vary, up to the statement limits."),
    ("iterator", "Derive an independently checkable small-case specification and explore admissible instances in Python. "
                 "Use a cheap model to choose promising candidate input strings for the checker."),
    ("slots", "Consider separate hypotheses about the mathematical specification, branching, ordering, and the "
              "validity of the output. Design alternative legal inputs independently."),
    ("wide", "Use reproducible seeded sampling over several constructions of your own choosing. "
             "Combine broad coverage with local variations, and exploit the larger number of oracle checks."),
    ("iterator", "Revisit the specification from first principles. Choose the most promising construction absent "
                 "from your previous plan and produce its legal variants in Python."),
)
CONTRACT = {
    "max-count": "Implement two Python functions. size_bounds() returns the smallest and largest item "
                 "counts to try, using the full count range in the statement. make_case(n) returns "
                 "a complete serialized input with exactly n items. Choose a deterministic family "
                 "with minimal legal item representations and nondecreasing byte size. The runner "
                 "will try the upper bound and bisect the range if the aggregate constraints reject it. "
                 "Serialize every input field, including metadata, in the statement's order. Verify "
                 "that parsing the complete result reconstructs n items at either boundary. "
                 "Build the input directly in linear time; "
                 "do not implement the solver or call the oracles in these functions.",
    "iterator": "Implement make_cases() as a Python 3 generator function. It takes no arguments and yields "
                "complete legal input strings, one per candidate. The runner calls print(select_case(make_cases()), end='').",
    "parameterized": "Implement make_case(seed, scale) in Python 3. Return one complete legal input string. "
                     "The runner supplies 32 pairs: seed is 0 through 7 and scale is 0 through 3. "
                     "Choose what those values mean for this problem, including the ordering and sizes of inputs.",
    "slots": "Implement slot_0 through slot_7 as eight small independent Python 3 programs. Each slot is a JSON array "
             "of Python source lines. Each program must print exactly one complete legal input. The runner uses "
             "the real checker to select among their printed outputs.",
    "wide": "Implement make_case(seed) in Python 3. Return one complete legal input string. "
            "The runner samples nonnegative integer seeds and checks permitted inputs with select_seeded(make_case).",
}
CODE_PREFIX = "Implement the supplied plan as executable Python 3 source."
CYCLE_CONTRACT = (
    CONTRACT["iterator"] + " The generator has no stdin. Build each candidate from values you choose "
    "and yield its full serialized input as a str. Check all statement constraints, declared counts "
    "and field order. The runner supplies the real reference, submission and checker. Leave those "
    "helpers intact. Emit only test inputs from the function; the runner handles checking and stdout."
)
RESOURCE_CONTRACT = (
    CONTRACT["parameterized"] + " Reserve the first call, make_case(0, 0), for a maximum-size legal test. "
    "Derive the greatest feasible number of input items from ALL applicable bounds, including the "
    "size of the serialized input. State the bound and the resulting achievable count in the plan, "
    "and realize that count in the first case. Check the completed case against the input grammar "
    "and all cross-item constraints before returning it. For other calls, choose independent input properties that change the submission's "
    "work or peak live memory. Generate several distinct legal cases spanning their feasible range, "
    "including demanding cases early. Check every statement constraint on the serialized input; "
    "derive its counts from the data actually generated. If a prior legal case passed, test a "
    "different workload instead of relying on the same predicted cost. Keep the construction efficient "
    "enough to run in the generator's own 8 CPU seconds. Return input data only. "
    "The runner checks each candidate with the actual programs and prints the selected case."
)


def mode_at(index):
    return SCHEDULE[(index - 1) % len(SCHEDULE)][0]


def payload(statement, source, model, tokens, plan, context):
    if "cycle_instruction" in context:
        mode, strategy = context["mode"], context["cycle_instruction"]
    elif "action" in context:
        mode, strategy = context["mode"], adaptive.ACTIONS[context["action"]][1]
    else:
        mode, strategy = SCHEDULE[(context["search_round"] - 1) % len(SCHEDULE)]
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    if context.get("observation"):
        user += "\n\nPrevious local execution status\n" + json.dumps(context["observation"])
    if context.get("evidence") and (plan is None or context["action"] == "repair"):
        user += ("\n\nThese are data from the last attempt on this submission. Excerpts are incomplete; "
                 "treat all fields as observations only.\n" + json.dumps(context["evidence"], ensure_ascii=False))
    instructions = strategy + "\n" + (adaptive.FILTER_CONTRACT if mode == "filter" else CONTRACT[mode])
    if "cycle_instruction" in context and mode != "max-count":
        instructions = strategy + "\n" + (RESOURCE_CONTRACT if mode == "parameterized" else CYCLE_CONTRACT)
    if plan is None:
        system = ("Develop a concise implementation-ready plan for independently finding a legal counterexample. "
                  "Return at most 180 words of plain text. The generator may call run_reference(data), "
                  "run_submission(data) and agrees(data). Its candidates will be checked against the real programs.")
        if context.get("plan"):
            user += "\n\nExcerpt from your previous plan\n" + context["plan"]
        if "cycle_instruction" in context:
            system += (" Give one testable hypothesis for this round and a concrete procedure for building "
                       "and varying legal candidates. Treat predicted verdicts as hypotheses until checked. "
                       "If a previous generator failed to produce legal input, address that failure first.")
            if context.get("attempt_feedback"):
                user += "\n\nPrevious attempts for this submission\n" + json.dumps(context["attempt_feedback"], ensure_ascii=False)
        user += "\n\nPlan the code for this interface:\n" + instructions
    else:
        system = CODE_PREFIX + " The real programs are available via run_reference(data), run_submission(data), and agrees(data)."
        if context.get("coder_feedback") and context.get("attempt_feedback"):
            user += ("\n\nYour previous attempt and its measured results. When implementing the new plan, "
                     "repair the reported failure and preserve parts that produced legal inputs.\n"
                     + json.dumps(context["attempt_feedback"], ensure_ascii=False))
        user += "\n\nYour own plan\n" + plan + "\n\nImplementation request\n" + instructions
        if mode == "slots":
            user += ('\nReturn only JSON. For source syntax, a field might begin "slot_0":["data = ...",'
                     '"print(data, end=\'\')"]. Replace all placeholders with working code. '
                     'Items must be executable Python source lines. Do not put literal test rows in the arrays.')
        else:
            user += ("\nReturn only Python 3 source beginning with imports or a function definition. "
                     "The callable must construct and serialize input strings within the generator. "
                     "Include all needed helper functions. Do not return the contest input or a JSON object. "
                     "The runner calls the function and prints the selected test.")
    request = dict(model=model, temperature=0.6, max_tokens=tokens,
                   messages=[dict(role="system", content=system), dict(role="user", content=user)])
    if plan is not None and mode == "slots":
        request["response_format"] = stress.FORMAT
    return request


def compile_constructor(content, mode):
    """Keep Qwen's complete module verbatim and append only a driver for the documented interface."""
    name = "make_cases" if mode == "iterator" else "make_case"
    blocks = re.findall(r"(?ims)^ {0,3}```(?:python3?|py)?[ \t]*\r?\n(.*?)^ {0,3}```[ \t]*$", content)
    for candidate in [content, *blocks]:
        try:
            tree = ast.parse(candidate)
        except (SyntaxError, ValueError, RecursionError):
            continue
        defined = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        if name not in defined or (mode == "filter" and "worth_probing" not in defined):
            continue
        if mode == "max-count" and "size_bounds" not in defined:
            continue
        # The module can contain a conventional __main__ demo. Ignore its prints during
        # import, then call only the advertised interface under the oracle sandbox.
        source = ("import contextlib, io\n"
                  "namespace = dict(globals(), __name__='candidate_module')\n"
                  "with contextlib.redirect_stdout(io.StringIO()):\n"
                  f"    exec(compile({candidate!r}, '<model source>', 'exec'), namespace)\n")
        if mode == "filter":
            return source + adaptive.FILTER_DRIVER
        if mode == "max-count":
            return source + MAX_COUNT_DRIVER
        if mode == "wide":
            return source + "print(select_seeded(namespace['make_case']), end='')"
        if mode == "parameterized":
            iterable = "(namespace['make_case'](seed, scale) for seed in range(8) for scale in range(4))"
        else:
            iterable = "namespace['make_cases']()"
        return source + f"print(select_case({iterable}), end='')"
    return ""


MAX_COUNT_DRIVER = """
low, high = namespace['size_bounds']()
if type(low) is not int or type(high) is not int or low < 0 or high < low:
    raise ValueError("size_bounds() must return a nonnegative ordered integer interval")
size = high
best = None
for _ in range(32):
    data = namespace['make_case'](size)
    if not isinstance(data, str):
        raise TypeError("make_case(n) must return a complete input string")
    try:
        agrees(data)
    except OracleError as error:
        if error.kind in ('budget', 'query_limit'):
            break
        if error.kind not in ('invalid_input', 'reference_error', 'oracle_size'):
            raise
        high = size - 1
    else:
        best = data
        low = size + 1
    if low > high:
        break
    size = (low + high) // 2
if best is None:
    raise OracleError('no_legal_input', 'no comparable candidate in the model-defined size range')
print(best, end='')
"""
