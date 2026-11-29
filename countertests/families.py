"""Optional bounded screening of candidates supplied entirely by a Qwen generator."""

INSTRUCTION = (
    "Design a generator for a reproducible sequence of legal inputs. Choose its construction, "
    "parameters, sizes and order yourself. A sandbox helper select_case(candidates) -> str accepts "
    "a lazy iterable of complete input strings. It skips duplicate and invalid inputs and returns "
    "the first verified disagreement, or the first legal input if they all agree. Your Python "
    "program must print the chosen input exactly, including its own line endings. The helper "
    "uses the same oracle budget as agrees and consumes at most 256 candidates."
)

DEFAULT_BUDGET = {"max_queries": 64, "max_runs": 64, "wall_seconds": 120}
WIDE_BUDGET = {"max_queries": 256, "max_runs": 384, "wall_seconds": 240}
WIDE_INSTRUCTION = (
    "Build a reproducible family of legal cases that can explore up to 192 distinct candidate pairs. "
    "Choose the construction and its input distribution yourself. The sandbox can call "
    "select_seeded(make_case), where your make_case(index: int) -> str returns a complete input and "
    "the index starts at zero. Alternatively select_case(candidates) consumes a lazy iterable of "
    "your inputs. Both helpers return a verified counterexample, or the first verified legal input "
    "if all match. Print the chosen input exactly. There are 256 oracle calls and 384 underlying "
    "program runs shared across the generator. Keep individual cases compact for the traffic limit."
)


def oracle_budget(overrides=None):
    """Decode bounded, host-side options stored in a round protocol."""
    if overrides is None:
        return dict(DEFAULT_BUDGET)
    if not isinstance(overrides, dict) or overrides.keys() - DEFAULT_BUDGET.keys():
        raise ValueError("Unknown oracle budget fields")
    budget = {**DEFAULT_BUDGET, **overrides}
    caps = {"max_queries": 1024, "max_runs": 1024, "wall_seconds": 300}
    if any(type(value) is not int or not 1 <= value <= caps[key] for key, value in budget.items()):
        raise ValueError("Oracle budget outside permitted limits")
    return budget


# Embedded in the sandbox runtime, alongside agrees. The model's program is a
# separate source string and can call this helper like any other oracle API.
SANDBOX_HELPER = '''
def select_case(candidates, *, scan_limit=256, byte_budget=None):
    from hashlib import sha256
    from itertools import islice

    seen = set()
    fallback = None
    for data in islice(candidates, min(scan_limit, 2048)):
        if not isinstance(data, str) or not data or len(data) > _max_bytes:
            continue
        try:
            raw = data.encode("utf-8")
        except UnicodeEncodeError:
            continue
        if len(raw) > _max_bytes:
            continue
        digest = sha256(raw).digest()
        if digest in seen:
            continue
        if byte_budget is not None:
            if len(raw) > byte_budget:
                continue
            byte_budget -= len(raw)
        seen.add(digest)
        try:
            matches = agrees(data)
        except OracleError as exc:
            if exc.kind in ("budget", "query_limit"):
                break
            if exc.kind in ("invalid_input", "reference_error", "no_answer"):
                continue
            raise
        if not matches:
            return data
        if fallback is None:
            fallback = data
    if fallback is None:
        raise OracleError("no_legal_input", "no verified candidate from the generator")
    return fallback

def select_seeded(make_case):
    return select_case(make_case(i) for i in range(256))
'''
