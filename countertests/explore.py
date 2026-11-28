"""Portable, bounded exploration of Qwen-produced legal input families."""
import ast
import json
import re


BUDGET = {"max_queries": 640, "max_runs": 1024, "wall_seconds": 240}

STRATEGIES = {
    "explore-coupled": (
        "Construct admissible inputs from a latent feasible configuration that you choose. Identify "
        "several interacting quantities in the specification and code. Generate ties, near-ties, "
        "competing choices and cases on both sides of a change in the expected behavior. Derive "
        "dependent fields jointly. Vary multiple independent dimensions of the configuration; "
        "do not reduce the seed to an index into a handful of literal inputs.",
        "Implement make_case(seed: int) -> str. Each nonnegative seed requests a complete legal "
        "input. The driver checks at most 512 unique valid cases. Produce useful diverse small "
        "inputs from the first seeds and make distant seeds meaningfully different.",
    ),
    "explore-enumerate": (
        "Choose a small but genuinely nontrivial space of feasible mathematical objects derived "
        "from the statement. Enumerate realizable objects systematically, varying the roles, ties, "
        "order and asymmetries that survive the submitted algorithm. Interleave sizes and patterns "
        "early, including sizes larger than trivial examples. Avoid spending the entire prefix on "
        "equivalent serializations of one object.",
        "Implement make_cases() as a lazy Python generator yielding complete legal input strings. "
        "The driver screens its output in order, checking up to 512 distinct legal cases. Distribute "
        "the first few hundred yields across the object classes you derive.",
    ),
    "explore-scale": (
        "Infer which structural property determines the submitted algorithm's work or its answer. "
        "Construct compact legal shapes where this property changes substantially at a comparable "
        "size. Also vary size across the full allowed range, choosing several intermediate scales "
        "where the reference remains practical. Use the statement's joint constraints and verify "
        "that each constructed input actually attains your intended structural properties.",
        "Implement make_case(seed: int, scale: int) -> str. Scale ranges from 0 to 7. Choose a useful "
        "range of legal sizes for each independent shape, including moderate and near-limit cases. "
        "The driver interleaves the scales across 32 seeds and checks exact candidate strings.",
    ),
    "explore-local": (
        "Design a diverse distribution of feasible starting objects. Derive grammar-preserving "
        "neighbor operations that can change the result. Vary coupled fields together, including "
        "perturbations near boundaries and alternative equivalent encodings if permitted. Rebuild "
        "dependent fields from the mutated object. Select transformations based on the supplied code.",
        "Implement make_case(seed: int) -> str and mutate(data: str, seed: int) -> str. Both must "
        "return complete legal inputs. The driver interleaves initial inputs from multiple starting "
        "seeds with single-step and two-step neighbors, then checks up to 512 distinct legal cases.",
    ),
}
MODES = tuple(STRATEGIES)


def mode_at(index):
    return MODES[(index - 1) % len(MODES)]


def context(index):
    return dict(search_round=index, explore_round=index, mode=mode_at(index))


def design():
    return dict(modes=list(MODES), instructions={key: list(value) for key, value in STRATEGIES.items()},
                oracle_budget=BUDGET)


def payload(statement, source, model, tokens, plan, context):
    strategy, contract = STRATEGIES[context["mode"]]
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    if plan is None:
        system = ("Plan how to find a counterexample for this submission. Return a concise executable "
                  "design in at most 180 words. The driver validates every input and checks it on "
                  "the actual reference and submitted programs.")
        if context.get("plan"):
            user += "\n\nYour own earlier planning note\n" + context["plan"]
        if context.get("observation"):
            user += "\n\nLocal execution status\n" + json.dumps(context["observation"])
        user += "\n\nPlan for this interface\n" + strategy + "\n" + contract
    else:
        system = ("Implement your plan as a Python 3 module. Its candidates are validated and compared "
                  "on the actual reference and submission with the real checker, including tasks with "
                  "multiple valid outputs. run_reference(data), run_submission(data) and agrees(data) "
                  "are available. Normally the driver handles checking.")
        user += ("\n\nYour own plan\n" + plan + "\n\nImplementation request\n" + strategy + "\n" + contract +
                 "\nReturn only complete Python function definitions and necessary imports. No stdin, "
                 "top-level calls or sample output. Preserve the exact input format, including line "
                 "breaks, limits on totals and every feasibility condition. Make construction cheap "
                 "and reproducible. Use all legal size and alphabet constraints stated in the problem.")
    return dict(model=model, temperature=0.6, max_tokens=tokens,
                messages=[dict(role="system", content=system), dict(role="user", content=user)])


# Independent seeded calls permit another seed after a model-side construction error.
# Never evaluate a later mutation before the preceding candidate has been checked.
_ERROR_TYPES = "(ValueError, TypeError, IndexError, KeyError, ArithmeticError, StopIteration)"
_SEEDED = f"""
def candidates():
    make = namespace['make_case']
    for seed in range(2048):
        try:
            data = make(seed)
        except {_ERROR_TYPES}:
            continue
        yield data
"""
_SCALE = f"""
def candidates():
    make = namespace['make_case']
    for block in range(4):
        for shift in (0, 3, 1, 5, 2, 7, 4, 6):
            for offset in range(8):
                try:
                    data = make(8 * block + offset, (offset + shift) % 8)
                except {_ERROR_TYPES}:
                    continue
                yield data
"""
_LOCAL = f"""
def candidates():
    make, mutate = namespace['make_case'], namespace['mutate']
    for block in range(16):
        initial = []
        for offset in range(8):
            seed = 8 * block + offset
            try:
                data = make(seed)
            except {_ERROR_TYPES}:
                continue
            if isinstance(data, str) and 0 < len(data) <= 1024 * 1024:
                initial.append((seed, data))
                yield data
        for branch in range(10):
            for seed, data in initial:
                index = seed * 20 + 2 * branch
                try:
                    neighbor = mutate(data, index)
                    yield neighbor
                    if isinstance(neighbor, str) and 0 < len(neighbor) <= 1024 * 1024:
                        yield mutate(neighbor, index + 1)
                except {_ERROR_TYPES}:
                    continue
"""
_DRIVERS = {"explore-coupled": _SEEDED, "explore-enumerate": "candidates = namespace['make_cases']",
            "explore-scale": _SCALE, "explore-local": _LOCAL}


def compile_constructor(content, mode):
    required = {"make_cases"} if mode == "explore-enumerate" else {"make_case"}
    if mode == "explore-local":
        required.add("mutate")
    return compile_module(content, required, _DRIVERS[mode])


def compile_module(content, required, driver):
    blocks = re.findall(r"(?ims)^ {0,3}```(?:python3?|py)?[ \t]*\r?\n(.*?)^ {0,3}```[ \t]*$", content)
    for source in (content, *blocks):
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        names = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        if required <= names:
            return ("import contextlib, io\n"
                    "namespace = dict(globals(), __name__='candidate_module')\n"
                    "with contextlib.redirect_stdout(io.StringIO()):\n"
                    f"    exec(compile({source!r}, '<model source>', 'exec'), namespace)\n"
                    + driver + "\nprint(select_case(candidates(), scan_limit=2048, "
                    "byte_budget=48 * 1024 * 1024), end='')\n")
    return ""
