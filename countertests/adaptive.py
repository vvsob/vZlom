"""Route the current submission by its own last measured outcome."""
from . import families
from .common import read


DIVERSITY_THRESHOLD = 12
ACTIONS = {
    "construct": ("parameterized",
        "First design an unbiased generator of valid inputs using only the mathematical objects in the "
        "statement. Ensure feasibility by construction. Vary independent size and shape dimensions, including "
        "their permitted maxima, while honoring aggregate bounds. Then consider how to distribute the "
        "available seed and scale values for this submission."),
    "wide": ("wide",
        "Use multiple reproducible families over the seed index. Make different seed values produce "
        "genuinely different legal inputs. Base each construction on the statement and the specific "
        "submitted algorithm. Choose how to distribute the expanded sampling budget yourself. "
        "There are up to 192 real candidate pairs, 256 oracle calls and 384 program runs."),
    "model": ("filter",
        "Write an inexpensive independent executable specification from the statement, and a separate "
        "surrogate for the relevant behavior of the submission. Search many small legal candidates in "
        "Python under the CPU limit. Give predicted discrepancies a positive priority in your predicate. "
        "Real comparisons will confirm outputs only after local screening."),
    "repair": ("iterator",
        "Inspect the prior code response and machine diagnostics. Identify exactly why the runner did "
        "not obtain a usable legal input. Fix the relevant serialization, callable, generation or "
        "execution issue in a complete implementation. Verify the input domain from the statement."),
    "alternatives": ("slots",
        "Form eight independent hypotheses from the specification and the submission. Each short "
        "program should emit a distinct legal test. Check each construction independently and avoid "
        "repeating a case already accepted by the checker."),
    "contrast": ("iterator",
        "Choose legally related pairs of inputs under a transformation whose effect on the correct "
        "output follows from the statement. Generate many such pairs and yield promising examples to "
        "the checker; use semantic validity if multiple outputs can be accepted."),
}
ORDER = ("construct", "model", "wide", "alternatives", "contrast", "construct", "model", "wide")


FILTER_CONTRACT = (
    "Implement two Python 3 functions: make_case(seed) returns a complete legal input string and "
    "worth_probing(data) returns a positive numeric priority for a predicted discrepancy, or zero "
    "otherwise. The latter must implement your own inexpensive executable predicate, e.g. using "
    "the two models or a statement-derived invariant. Keep both functions cheap and deterministic; "
    "do not call the real programs inside them. The runner screens up to 4096 distinct seeds locally "
    "with an input limit of 65536 bytes per case and a total of 16 MiB. It checks up to 32 highest-priority "
    "cases with the real checker, filling unused slots with a reproducible sample of other inputs. "
    "Return both full function definitions together with their helpers."
)

FILTER_DRIVER = """
import hashlib, heapq, math

def shortlisted():
    positive, reserve, seen = [], [], set()
    processed = 0
    for seed in range(4096):
        data = namespace['make_case'](seed)
        if not isinstance(data, str) or not 0 < len(data) <= 65536:
            continue
        raw = data.encode('utf-8')
        if len(raw) > 65536:
            continue
        processed += len(raw)
        if processed > 16 * 1024 * 1024:
            break
        digest = hashlib.blake2s(raw, digest_size=16).digest()
        if digest in seen:
            continue
        seen.add(digest)
        priority = namespace['worth_probing'](data)
        if not isinstance(priority, (int, float)) or not math.isfinite(priority):
            continue
        group = positive if priority > 0 else reserve
        entry = (priority if priority > 0 else 0, digest, data)
        if len(group) < 32:
            heapq.heappush(group, entry)
        else:
            heapq.heappushpop(group, entry)
    for _, _, candidate in (sorted(positive, reverse=True) + sorted(reserve, reverse=True))[:32]:
        yield candidate

print(select_case(shortlisted()), end='')
"""


def excerpt(text, limit):
    if len(text) <= limit:
        return text
    marker = "\n[excerpt omitted]\n"
    half = (limit - len(marker)) // 2
    return text[:half] + marker + text[-half:]


def stdin_retry_instruction(oracle, status):
    if (not oracle.get("distinct_compared") and not oracle.get("distinct_valid")
            and (oracle.get("invalid_inputs") or status == "invalid_input")):
        return (
            "Your previous attempt had rejected input and no completed comparison. Keep its test hypothesis. "
            "Trace how the submitted program reads your complete serialized stdin from the first field "
            "through the end. Correct the input construction in the interface requested for this round."
        )
    return None


def latest_attempt_feedback(folder, row):
    """Only own observations. The counters cover distinct inputs queried by the generator."""
    oracle = row.get("oracles", {})
    own = row["against"].get(folder.name, {})
    status = own.get("status", row["status"])
    feedback = dict(round=int(folder.parent.name), status=status,
                    inputs_requested=oracle.get("distinct_inputs", 0),
                    inputs_valid=oracle.get("distinct_valid", 0),
                    inputs_compared=oracle.get("distinct_compared", 0))
    instruction = stdin_retry_instruction(oracle, status)
    if instruction:
        feedback["previous_plan"] = read(folder / "plan/response.json")["content"]
        feedback["previous_generator_response"] = read(folder / "code/response.json")["content"]
        feedback["next_step"] = instruction
    return feedback



def attach_working_constructor(counts, previous):
    """Describe the model's most recent generator when it reached a real comparison."""
    response = read(previous / "code/response.json")
    if response.get("code"):
        counts["previous_compared_constructor"] = excerpt(response["content"], 5400)
        counts["instruction"] = (
            "This is your own previous constructor, which generated at least one admissible "
            "comparison. Identify how it serialized complete legal data. Keep that knowledge "
            "when designing the new mathematical family. Which quantities stayed fixed in the "
            "old code and what testable relation will now vary? Design inexpensive legal inputs "
            "on which the normally completed mathematical answers may differ."
        )


def last_accepted_example(folder, row):
    """One actual final AC, with excerpts explicitly distinguished from the full input."""
    own = row.get("against", {}).get(folder.name, {})
    if row.get("status") != "judged" or own.get("status") != "AC":
        return None
    raw = (folder / "input.txt").read_bytes()
    from hashlib import sha256
    if sha256(raw).hexdigest() != row.get("input_sha256"):
        raise ValueError("Last accepted input disagrees with its recorded hash")
    return dict(previous_plan=excerpt(read(folder / "plan/response.json")["content"], 1800),
                input_bytes=len(raw), stdin_excerpt=excerpt(raw.decode(), 1400),
                reference_stdout_prefix=row["reference"], submission_stdout_prefix=own["output"],
                instruction="These are the observations on ONE final accepted input. Explain why the two "
                            "outputs agreed here and identify what mathematical condition your next actual "
                            "input must change. Check that your new construction attains that condition.")


def execution_feedback(folder, row):
    """Report measured evidence for one origin, excluding other targets and reference diagnostics."""
    own = row["against"].get(folder.name, {})
    status = own.get("status", row["status"])
    oracle = row.get("oracles", {})
    feedback = dict(round=int(folder.parent.name), status=status,
                    distinct_inputs=oracle.get("distinct_inputs", 0), program_runs=oracle.get("runs", {}),
                    disagreements=oracle.get("disagreements", 0))
    if status.startswith("generator_") and status != "generator_invalid_input":
        feedback["diagnostic"] = excerpt(row.get("detail", ""), 1400)
    if status == "inconsistent":
        feedback.update(first_status=own.get("first_status"), repeat_status=own.get("repeat_status"))
    if status == "no_code":
        response = read(folder / "code/response.json")
        feedback.update(diagnostic="The code response could not be decoded into the required generator.",
                        code_finish_reason=response.get("finish_reason"))
    return feedback


def context(pid, previous, index, previous_choices):
    if previous is None:
        return dict(action="construct", mode=ACTIONS["construct"][0], search_round=index)
    folder = previous / pid
    row = read(folder / "verdict.json")
    own = row["against"].get(pid, {})
    status = own.get("status", row["status"])
    oracle = row.get("oracles", {})
    runs = oracle.get("runs", {})
    distinct = oracle.get("distinct_inputs", 0)
    last = previous_choices[pid]
    observation = dict(status=status, distinct_requested_inputs=distinct, program_runs=runs,
                       disagreements=oracle.get("disagreements", 0))
    if status.startswith("generator_") and status != "generator_invalid_input":
        observation["diagnostic"] = excerpt(row.get("detail", ""), 450)
    response = read(folder / "code/response.json")
    observation["code_finish_reason"] = response.get("finish_reason")
    evidence = dict(previous_code_excerpt=excerpt(response["content"], 2200))
    if row["status"] == "judged":
        # preview is the exact prefix of the emitted input captured during judging.
        evidence.update(legal_input_prefix=row.get("preview", ""), input_bytes=row.get("bytes"),
                        reference_stdout_prefix=excerpt(row.get("reference", ""), 300),
                        submission_stdout_prefix=excerpt(own.get("output", ""), 300))
    unusable = status in {"no_code", "invalid_input"} or status.startswith("generator_")
    if unusable and last["action"] != "repair":
        action = "repair"
    elif (not unusable and min(distinct, runs.get("reference", 0), runs.get("submission", 0))
          < DIVERSITY_THRESHOLD and last["action"] != "wide"):
        action = "wide"
    else:
        action = ORDER[(index - 1) % len(ORDER)]
        if action == last["action"]:
            action = "model" if action != "model" else "alternatives"
    mode = last["mode"] if action == "repair" else ACTIONS[action][0]
    return dict(action=action, mode=mode, search_round=index, observation=observation, evidence=evidence,
                plan=excerpt(read(folder / "plan/response.json")["content"], 1200))


def choices(retries):
    return {pid: dict(action=context["action"], mode=context["mode"]) for pid, context in retries.items()}


def design():
    return dict(policy="adaptive", actions={key: list(value) for key, value in ACTIONS.items()},
                order=list(ORDER), filter_contract=FILTER_CONTRACT, low_diversity_threshold=DIVERSITY_THRESHOLD,
                wide_budget=families.WIDE_BUDGET)
