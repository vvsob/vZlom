"""A model-written input grammar sampled with correlated, reproducible choices."""
import inspect
import json
from random import Random

from .explore import BUDGET, compile_module


MODE = "grammar-draw"
THEMES = (
    "Model the input as a sequence of choices. Derive every dependent field from earlier choices.",
    "Choose a feasible shared object from which related input fields and legal local variations can be derived.",
    "Represent input shape, contents and ordering as separate choices where the specification allows it.",
    "Identify comparisons in the submitted program and expose the underlying legal quantities to the sampler.",
    "Represent both compact and large feasible structures while honoring constraints on total size.",
    "Model alternative legal forms of the input as explicit branches with their own construction rules.",
    "Choose how repeated components can share structure while satisfying all distinctness and ordering requirements.",
    "Review which degrees of freedom earlier draws missed and express them directly in the grammar.",
)
CONTRACT = (
    "Implement build(draw) -> str. Return one complete legal input. You choose the grammar, "
    "all actual bounds, and how to construct dependent fields. draw.integer(lo, hi) draws an "
    "integer with inclusive bounds. draw.choose(options) draws one element of a nonempty indexable sequence. "
    "draw.text(alphabet, min_len, max_len) draws a string from the supplied characters with inclusive "
    "length bounds. Calls in one build can share values, adjacent values, repeated patterns or local "
    "text edits; distinctness and all joint constraints remain your responsibility. "
    "draw.rng is a seeded random.Random for auxiliary choices. Build long textual fields directly "
    "as strings. The runner checks up to 512 distinct legal inputs on the actual programs. "
    "The per-input limit is 8 MiB. Keep each build cheap and respect the total input limits."
)


def mode_at(index):
    return MODE


def context(index):
    return dict(search_round=index, grammar_round=index, mode=MODE)


def design():
    return dict(themes=list(THEMES), contract=CONTRACT, oracle_budget=BUDGET, rows=2048, seed=0)


def payload(statement, source, model, tokens, plan, context):
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    if plan is None:
        system = "Plan an input grammar to find a counterexample. Describe its construction and constraints in up to 160 words."
        if context.get("plan"):
            user += "\n\nYour preceding plan\n" + context["plan"]
        if context.get("observation"):
            user += "\n\nLocal execution status and counts\n" + json.dumps(context["observation"])
    else:
        system = ("Implement your own plan in executable Python 3. The driver checks with the original "
                  "programs. run_reference(data), run_submission(data) and agrees(data) are available.")
        user += "\n\nYour own plan\n" + plan
    user += "\n\n" + THEMES[(context["grammar_round"] - 1) % len(THEMES)] + "\n" + CONTRACT
    if plan is not None:
        user += "\nReturn only Python code defining build and any necessary helpers or imports."
    return dict(model=model, max_tokens=tokens, temperature=0.6,
                messages=[dict(role="system", content=system), dict(role="user", content=user)])


class Draw:
    """One shared sampler per build; its row selects integer and text distributions."""

    def __init__(self, row):
        self.rng = Random(row)
        self.profile = row % 10
        self.text_profile = (row + row // 10) % 5
        self.anchor = self.rng.getrandbits(64)
        self.calls = 0
        self.text_calls = 0
        self.text_budget = 8 * 1024 * 1024

    def integer(self, lo, hi):
        if type(lo) is not int or type(hi) is not int or lo > hi:
            raise ValueError("expected inclusive integer bounds")
        position = self.calls
        self.calls += 1
        width = hi - lo
        if self.profile == 0:
            return lo
        if self.profile == 1:
            return lo + self.rng.randrange(min(width, 15) + 1)
        if self.profile == 2:
            return hi
        if self.profile == 3:
            return min(lo + 1, hi)
        if self.profile == 4:
            return max(hi - 1, lo)
        if self.profile in (5, 6):
            anchor = lo + ((self.anchor * (width + 1)) >> 64)
            return min(hi, anchor + (position % 2 if self.profile == 6 else 0))
        if self.profile == 7:
            return hi if position % 2 else lo
        if self.profile == 8:
            return self.rng.choice((lo, hi, (lo + hi) // 2, min(hi, lo + 1), max(lo, hi - 1)))
        return self.rng.randint(lo, hi)

    def choose(self, options):
        if not len(options):
            raise ValueError("expected a nonempty sequence")
        return options[self.integer(0, len(options) - 1)]

    def text(self, alphabet, min_len, max_len):
        if not isinstance(alphabet, str) or min_len < 0:
            raise ValueError("expected an alphabet string and a nonnegative length")
        symbols = ''.join(dict.fromkeys(alphabet))
        length = self.integer(min_len, min(max_len, self.text_budget))
        if length == 0:
            return ''
        if not symbols:
            raise ValueError("empty alphabet for positive length")
        # Charge characters before materializing text. The sandbox also checks final UTF-8 bytes.
        self.text_budget -= length
        field = self.text_calls
        self.text_calls += 1
        if len(symbols) == 1:
            return symbols * length
        if self.text_profile == 0:
            return ''.join(''.join(self.rng.choices(symbols, k=min(8192, length - i)))
                           for i in range(0, length, 8192))
        # Each related field starts from the same latent motif. Bounds and alphabet are local.
        latent = Random(self.anchor)
        period = 1 if self.text_profile == 1 else latent.randint(2, 31)
        motif = ''.join(latent.choices(symbols, k=period))
        data = (motif * ((length + period - 1) // period))[:length]
        if field and self.text_profile == 3:
            pos = self.rng.randrange(length)
            alt = symbols[(symbols.index(data[pos]) + 1) % len(symbols)]
            return data[:pos] + alt + data[pos + 1:]
        if field % 2 and self.text_profile == 4:
            return data[::-1]
        return data


DRIVER = """
def candidates():
    build = namespace['build']
    for row in range(2048):
        try:
            yield build(Draw(row))
        except (ValueError, TypeError, IndexError, KeyError, ArithmeticError, StopIteration, RecursionError):
            continue
"""


def compile_constructor(content, mode):
    if mode != MODE:
        raise ValueError("Unknown grammar mode")
    driver = "from random import Random\n" + inspect.getsource(Draw) + "\n" + DRIVER
    return compile_module(content, {"build"}, driver)
