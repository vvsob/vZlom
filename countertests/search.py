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
    ("parameterized", SEARCH_STRATEGIES[1][1]),
    ("iterator", SEARCH_STRATEGIES[0][1]),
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


def mode_at(index):
    return SCHEDULE[(index - 1) % len(SCHEDULE)][0]


def payload(statement, source, model, tokens, plan, context):
    if "action" in context:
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
    if plan is None:
        system = ("Develop a concise implementation-ready plan for independently finding a legal counterexample. "
                  "Return at most 180 words of plain text. The generator may call run_reference(data), "
                  "run_submission(data) and agrees(data). Its candidates will be checked against the real programs.")
        if context.get("plan"):
            user += "\n\nExcerpt from your previous plan\n" + context["plan"]
        user += "\n\nPlan the code for this interface:\n" + instructions
    else:
        system = CODE_PREFIX + " The real programs are available via run_reference(data), run_submission(data), and agrees(data)."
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
        # The module can contain a conventional __main__ demo. Ignore its prints during
        # import, then call only the advertised interface under the oracle sandbox.
        source = ("import contextlib, io\n"
                  "namespace = dict(globals(), __name__='candidate_module')\n"
                  "with contextlib.redirect_stdout(io.StringIO()):\n"
                  f"    exec(compile({candidate!r}, '<model source>', 'exec'), namespace)\n")
        if mode == "filter":
            return source + adaptive.FILTER_DRIVER
        if mode == "wide":
            return source + "print(select_seeded(namespace['make_case']), end='')"
        if mode == "parameterized":
            iterable = "(namespace['make_case'](seed, scale) for seed in range(8) for scale in range(4))"
        else:
            iterable = "namespace['make_cases']()"
        return source + f"print(select_case({iterable}), end='')"
    return ""
