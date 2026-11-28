"""Generate candidate strings with model-written, reproducible random distributions."""
import json
import re

from .explore import BUDGET, compile_module


APPROACHES = (
    "Derive a representation of feasible inputs and draw a diverse population from it. "
    "Pick random values for independent degrees of freedom, then derive the dependent fields. "
    "Make a useful fraction of draws depart from the typical configuration.",
    "Draw coupled values from a common random latent object. Identify sensitive comparisons; "
    "draw nearby values, exact equalities and contrasting orderings with substantial probability.",
    "Start from a random feasible instance and apply legal random changes in the object's own "
    "representation. Make independent choices for shape and perturbation, and reserialize it.",
    "Vary the complexity of the actual computation on real inputs. Use size to change dimensions, "
    "while drawing random structures of the same size with different multiplicity or symmetry.",
    "Use random feasible small objects to exercise decision points of the submission. Give each "
    "competing outcome meaningful probability and vary the position and order of distinguishing features.",
    "Derive a distribution over related constructions from the expected behavior. Randomly choose "
    "parameters around transitions in validity or optimality, then reconstruct a fully legal input.",
)
CONTRACT = (
    "Implement draw(rng, size) -> str. rng is a supplied Python random.Random object. Use it for "
    "all randomness. Do not reseed it. Each call returns exactly one complete legal input string. "
    "size is an integer complexity tier from 0 (tiny) through 4 (moderate) to 7 (large). Choose "
    "sizes consistent with this statement. The driver calls draw with independent reproducible rng "
    "objects, checks actual programs and prints its chosen input. It has a budget of 512 distinct "
    "legal comparisons and 48 MiB of serialized inputs. Even the small tiers need substantial diversity."
)


def mode_at(index):
    return "quick-draw"


def context(index):
    return dict(search_round=index, quickcheck_round=index, mode=mode_at(index))


def design():
    return dict(approaches=list(APPROACHES), contract=CONTRACT, oracle_budget=BUDGET,
                tiers=list(TIERS), seed=SEED)


def payload(statement, source, model, tokens, plan, context):
    strategy = APPROACHES[(context["quickcheck_round"] - 1) % len(APPROACHES)]
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    if plan is None:
        system = ("Find an effective distribution of legal counterexample candidates for this submission. "
                  "Reply with a concise implementation plan of at most 120 words. Explain the source "
                  "of variation and how all constraints hold.")
        if context.get("plan"):
            user += "\n\nYour own earlier planning note\n" + context["plan"]
        if context.get("observation"):
            user += "\n\nLocal execution status\n" + json.dumps(context["observation"])
        user += "\n\nPlan the following Python generator\n" + strategy + "\n" + CONTRACT
    else:
        system = ("Write executable Python 3 source. The runner can call the actual original programs "
                  "via run_reference, run_submission and agrees. It handles input validation, "
                  "deduplication and checking for the generator.")
        user += ("\n\nYour own plan\n" + plan + "\n\nImplementation request\n" + strategy + "\n" + CONTRACT +
                 "\nReturn just complete Python code defining draw and any imports or helpers. "
                 "Aim for under 40 lines. Use rng to construct objects and to choose several independent "
                 "values inside each object. A selection among a fixed list of examples gives poor "
                 "coverage. No analysis, main function or examples; only the generator module.")
    return dict(model=model, temperature=0.6, max_tokens=tokens,
                messages=[dict(role="system", content=system), dict(role="user", content=user)])


# Interleave tiers so short campaigns try different sizes and most samples stay cheap.
TIERS = (1, 3, 2, 4, 0, 2, 5, 3, 1, 4, 2, 6, 3, 5, 1, 7)
SEED = 0
_DRIVER = f"""
import random
def candidates():
    seeds = random.Random({SEED})
    tiers = {TIERS!r}
    for index in range(2048):
        rng = random.Random(seeds.getrandbits(128))
        try:
            data = namespace['draw'](rng, tiers[index % len(tiers)])
        except (ValueError, TypeError, IndexError, KeyError, ArithmeticError, StopIteration):
            continue
        yield data
"""


def compile_constructor(content, mode):
    if mode != "quick-draw":
        raise ValueError("Unknown quickcheck interface")
    compiled = compile_module(content, {"draw"}, _DRIVER)
    if compiled:
        return compiled
    # A model completion can end immediately after valid Python, before its
    # closing Markdown fence. Accept the entire remaining source if it parses.
    opening = re.search(r"(?im)^ {0,3}```(?:python3?|py)[ \t]*\r?\n", content)
    if opening and "```" not in content[opening.end():]:
        return compile_module(content[opening.end():], {"draw"}, _DRIVER)
    return ""
