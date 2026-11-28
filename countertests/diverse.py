"""Three model-written families, probed in a fixed round-robin order."""
import ast
import json
import re

from . import families

MODE = "diverse-trio"
NAMES = ("cases_a", "cases_b", "cases_c")
THEMES = (
    "Derive three genuinely different feasible structures from the problem statement. Choose a separate construction and a route to possible disagreement for each.",
    "Start from a legal hidden object or a proposed outcome, derive the observable input fields, and vary the hidden object. Choose three substantially different constructions that naturally satisfy all coupled constraints.",
    "Choose three families targeting interactions among operations, constraints or competing choices. Vary two or more degrees of freedom together so the result can switch when each individual field changes little.",
    "Partition the problem into several behaviorally different small regimes. For each function, systematically cover feasible configurations in its regime, change sizes early and avoid repeated symmetries.",
    "Design three distributions from independent views of the specification, such as a constructive interpretation, the literal input rules, or an equivalent mathematical formulation. Decide which views apply here.",
    "Consider structural diversity at comparable size and scale variation within a single structure. Have each function reach a different combination of structure, multiplicity and size, measuring the property you intend to vary.",
    "Consider which independent legal representations, orderings or local changes could alter a decision. Derive alternatives from the statement and from the code, and exercise several coupled changes within one family.",
    "Review the mathematical and implementation assumptions independently. Select three families that make distinct assumptions relevant; include sizes and configurations for which simple or uniform random tests offer little discrimination.",
)
CONTRACT = (
    "Define three Python 3 functions named cases_a(seed, scale), cases_b(seed, scale), and "
    "cases_c(seed, scale). Each returns one complete legal input as a Python str. The driver "
    "interleaves the three functions, validates the input, and tests the real reference and "
    "submission with the task checker. There are at most 192 new pairs of real runs. "
    "The integer seed starts at zero; scale ranges from 0 to 7 in a mixed order. Give these "
    "parameters problem-specific meanings yourself. The three functions should represent "
    "different structures or construction mechanisms, each with parameterized variation. "
    "Use a seed-dependent choice of multiple relevant attributes within each family. "
    "Ensure feasibility by construction and respect both individual and aggregate constraints."
)


def context(index):
    return dict(search_round=index, diverse_round=index, mode=MODE)


def design():
    return dict(themes=list(THEMES), contract=CONTRACT, oracle_budget=families.WIDE_BUDGET,
                maximum_seed_steps=256, schedule="rotate family order every seed")


def payload(statement, source, model, tokens, plan, context):
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    theme = THEMES[(context["diverse_round"] - 1) % len(THEMES)]
    if plan is None:
        system = ("Choose your own tests for this submission. Write only a concise implementation plan "
                  "for the three families, up to 200 words in total.")
        if context.get("plan"):
            user += "\n\nYour previous plan\n" + context["plan"]
        if context.get("observation"):
            user += "\n\nPrevious execution status and counters\n" + json.dumps(context["observation"])
    else:
        system = ("Implement the three input constructors in one executable Python 3 module. The real "
                  "run_reference(data), run_submission(data), and agrees(data) are available. The driver "
                  "validates and selects from the strings you return.")
        user += "\n\nYour own plan\n" + plan
    user += "\n\n" + theme + "\n" + CONTRACT
    if plan is not None:
        user += ("\nReturn only Python 3 source including all three function definitions and their shared "
                 "helpers. Avoid top-level calls. Make construction inexpensive and reproducible. "
                 "Keep the first seeds useful within the wall-time and traffic constraints.")
    return dict(model=model, temperature=0.6, max_tokens=tokens,
                messages=[dict(role="system", content=system), dict(role="user", content=user)])


DRIVER = """
def candidates():
    builders = [namespace[name] for name in ('cases_a','cases_b','cases_c') if name in namespace]
    scales = (0, 3, 1, 5, 2, 7, 4, 6)
    for seed in range(256):
        for offset in range(len(builders)):
            builder = builders[(seed + offset) % len(builders)]
            try:
                yield builder(seed, scales[seed % len(scales)])
            except (ArithmeticError, IndexError, KeyError, TypeError, ValueError, RecursionError):
                continue
print(select_case(candidates(), scan_limit=768, byte_budget=48*1024*1024), end='')
"""


def compile_constructor(content):
    blocks = re.findall(r"(?ims)^ {0,3}```(?:python3?|py)?[ \t]*\r?\n(.*?)^ {0,3}```[ \t]*$", content)
    for source in [content, *blocks]:
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        defined = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        if not defined.intersection(NAMES):
            continue
        return ("import io, contextlib\nnamespace = dict(globals(), __name__='candidate_module')\n"
                "with contextlib.redirect_stdout(io.StringIO()):\n"
                f"    exec(compile({source!r}, '<model source>', 'exec'), namespace)\n" + DRIVER)
    return ""


def summarize_probe_diversity(rows, previous):
    """Hash sets are scoped to one origin; count observations, never reuse a verdict."""
    by_id = {}
    for pid, row in rows.items():
        oracles = row.get("oracles", {})
        accepted = set(oracles.get("accepted_sha256", []))
        mismatches = set(oracles.get("disagreement_sha256", []))
        known = previous.setdefault(pid, set())
        emitted = row.get("input_sha256")
        by_id[pid] = dict(requested=oracles.get("distinct_inputs", 0), compared=len(accepted | mismatches),
                          new_ac=len(accepted - known), previously_ac=len(accepted & known),
                          repeated_ac_fallback=int(emitted in known and row["against"].get(pid, {}).get("status") == "AC"))
        known.update(accepted)
        if row["against"].get(pid, {}).get("status") == "AC" and emitted:
            known.add(emitted)
    return by_id
