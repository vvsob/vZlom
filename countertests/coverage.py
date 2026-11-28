"""Numeric control parameters are declared by Qwen, then varied by a fixed design."""
import ast
import inspect
import json
from random import Random
import re

from . import explore

MODE = "coverage-parameters"
THEMES = (
    "Choose independent control parameters for several properties of the mathematical input. "
    "Derive all dependent fields from them so different settings produce feasible, distinct objects.",
    "Construct a feasible hidden object, then calculate observable input values from it. Describe "
    "independent knobs that produce different balances and near-equalities at the same total size.",
    "Identify joint structural properties that govern the submitted program's answer, running time "
    "or memory. Let size and structure vary independently; represent meaningful intermediate scales.",
    "Expose ordering, equivalence, repetition and local changes as genuinely different aspects of "
    "your input family when they apply. Identify which coupled effects the implementation may miss.",
    "Work backwards from distinct feasible outcomes. Make each knob independently change one decision "
    "or relation, retain competing feasible choices and serialize the constructed input exactly.",
    "For a compact instance, choose meaningful independent coordinates for a systematic exploration "
    "of a legal domain. Include nontrivial instances where changing two coordinates changes the outcome.",
    "Seek new axes of variation missing from your earlier approach. Choose boundaries with mathematical "
    "meaning and derive dependent quantities instead of generating unrelated numbers independently.",
)
CONTRACT = (
    "Implement two Python 3 functions. bounds() returns an insertion-ordered dict with 1 to 12 "
    "short string keys. Each value is a pair (min, max) of inclusive integer bounds for a control "
    "parameter YOU choose. build(params, rng) returns a complete legal input string; params is a dict "
    "of values in those ranges, and rng is a seeded random.Random object. Use every declared control "
    "meaningfully in the constructed data. Parameters can represent latent scale, structure, choices "
    "or ranks and need not be literal input fields. Make all combinations admissible by construction; "
    "derive other quantities from them. The driver tries joint extremes, pairwise combinations of "
    "boundary/interior values and stochastic configurations. Up to 512 distinct inputs are compared "
    "with the two real programs. Keep each build fast and within the sandbox's 8 MiB input limit."
)


def mode_at(index):
    return MODE


def context(index):
    return dict(search_round=index, coverage_round=index, mode=MODE)


def design():
    return dict(themes=list(THEMES), contract=CONTRACT, oracle_budget=explore.BUDGET,
                pairwise_order=11, seed_rows=512)


def payload(statement, source, model, tokens, plan, context):
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    if plan is None:
        system = "Plan your own counterexample search. Return an implementation-ready plan within 180 words."
        if context.get("plan"):
            user += "\n\nYour previous plan\n" + context["plan"]
        if context.get("observation"):
            user += "\n\nPrevious local execution status and counts\n" + json.dumps(context["observation"])
    else:
        system = ("Implement your own plan as a Python module. run_reference(data), run_submission(data) and "
                  "agrees(data) are available, and the driver compares candidates on the original programs.")
        user += "\n\nYour own plan\n" + plan
    user += "\n\n" + THEMES[(context["coverage_round"] - 1) % len(THEMES)] + "\n" + CONTRACT
    if plan is not None:
        user += ("\nReturn only executable Python source, with both function definitions and any necessary helpers. "
                 "Use the supplied rng for reproducibility. Return complete input strings from build.")
    return dict(model=model, temperature=0.6, max_tokens=tokens,
                messages=[dict(role="system", content=system), dict(role="user", content=user)])


def selected_levels(lo, hi):
    middle = (lo + hi) // 2
    values = [lo, hi, middle, lo + 1, hi - 1]
    powers = set()
    for endpoint in (lo, middle, hi):
        size = abs(endpoint).bit_length()
        for exponent in (max(0, size - 2), max(0, size - 1), size):
            p = 1 << exponent
            powers.update((p, -p))
    interior = [p for p in powers if lo < p < hi]
    if interior:
        pivot = min(interior, key=lambda p: (abs(p - middle), p))
        values.extend((pivot, pivot - 1, pivot + 1))
    values.extend((0, 1, -1))
    return list(dict.fromkeys(value for value in values if lo <= value <= hi))


def pairwise_rows(levels):
    # In F_11, a and (b + k*a) for each k in 0..10 form 12 mutually
    # independent pairs of columns. Mapping residues onto shorter domains
    # preserves pairwise coverage while keeping the matrix at just 121 rows.
    for i in range(121):
        a = i % 11
        b = (i // 11 + 3 * a) % 11
        yield [field[(a if j == 0 else b + (j - 1) * a) % 11 % len(field)]
               for j, field in enumerate(levels)]


def parameter_rows(ranges):
    levels = [selected_levels(lo, hi) for lo, hi in ranges]
    yield [lo for lo, hi in ranges]
    yield [(lo + hi) // 2 for lo, hi in ranges]
    yield [hi for lo, hi in ranges]
    yield [r[i % 2] for i, r in enumerate(ranges)]
    yield [r[1 - i % 2] for i, r in enumerate(ranges)]
    rng = Random(0xD2A)
    for index, row in enumerate(pairwise_rows(levels)):
        yield row
        if index % 4 == 0:
            yield [rng.randint(lo, hi) for lo, hi in ranges]
    for index in range(355):
        row = []
        for (lo, hi), field in zip(ranges, levels):
            if index % 3 == 0:
                value = rng.choice(field)
            elif index % 3 == 1:
                value = rng.randint(lo, hi)
            else:
                # A random distance from either bound gives interior samples
                # across orders of magnitude even when a domain is large.
                distance = rng.randrange(1 << rng.randrange((hi - lo).bit_length() + 1))
                distance = min(distance, hi - lo)
                value = lo + distance if rng.randrange(2) else hi - distance
            row.append(value)
        yield row


DRIVER = """
def candidates():
    axes = namespace['bounds']()
    if not isinstance(axes, dict) or not 1 <= len(axes) <= 12:
        raise ValueError('bounds() must declare 1 to 12 parameters')
    for key, bounds in axes.items():
        if (not isinstance(key, str) or not isinstance(bounds, (tuple, list)) or len(bounds) != 2
                or any(type(x) is not int for x in bounds) or bounds[0] > bounds[1]):
            raise ValueError('invalid parameter name or integer bounds')
    build = namespace['build']
    for seed, values in enumerate(parameter_rows(list(axes.values()))):
        try:
            yield build(dict(zip(axes, values)), Random(seed))
        except (ArithmeticError, KeyError, IndexError, TypeError, ValueError, RecursionError):
            continue

print(select_case(candidates(), scan_limit=512, byte_budget=48*1024*1024), end='')
"""


def compile_constructor(content):
    blocks = re.findall(r"(?ims)^ {0,3}```(?:python3?|py)?[ \t]*\r?\n(.*?)^ {0,3}```[ \t]*$", content)
    for source in [content, *blocks]:
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        defined = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        if {"bounds", "build"} <= defined:
            host = "\n".join(inspect.getsource(fn) for fn in (selected_levels, pairwise_rows, parameter_rows))
            return ("import contextlib, io\nfrom random import Random\n"
                    "namespace = dict(globals(), __name__='candidate_module')\n"
                    "with contextlib.redirect_stdout(io.StringIO()):\n"
                    f"    exec(compile({source!r}, '<model source>', 'exec'), namespace)\n" + host + DRIVER)
    return ""
