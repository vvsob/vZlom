"""Run independent plan/code attempts and retry only unresolved origins."""
from . import adaptive, coverage, diverse, explore, families, generation, judge, search, strict
from .common import freeze, read, write_json
from .search_prompts import SEARCH_STRATEGIES


PORTFOLIO = ("search", "default", "adaptive")
MAX_ROUNDS = 16
DEFAULT_ROUNDS = MAX_ROUNDS
CYCLE_PHASES = {
    "wa-re": "Seek a legal input on which the submission gives a wrong answer (WA) or a runtime error (RE).",
    "tl-ml": "Seek a legal input on which the submission exceeds the time (TL) or memory (ML) limit "
             "while the reference finishes within both limits.",
    "review": "Reconsider your hypotheses using your plans and the measured results of the preceding "
              "WA/RE and TL/ML attempts. Choose a revised hypothesis and test it on a legal input.",
}
CYCLE_SCHEDULE = tuple((phase, cycle) for cycle in range(1, 5) for phase in CYCLE_PHASES)
MATH_PORTFOLIO = (
    "semantic_correction", "inverse_construction", "working_constructor", "related_cases",
    "reference_guidance", "semantic_correction", "accepted_example_feedback", "related_cases",
    "reference_guidance", "inverse_construction",
)
RESOURCE_STRATEGIES = (
    "First derive a maximum-cardinality legal input directly from the input specification. Use the "
    "cheapest valid representation of each item when constrained by a shared budget. Build it in "
    "time proportional to the emitted data. The generator does not need to compute the correct output.",
    "Audit your previous maximum-size constructor against the input grammar and the measured results. "
    "Repair any serialization or validity failure in the complete function. If the previous family "
    "was legal, choose another family at full cardinality that increases peak live memory.",
    "Target time spent on repeated work. Distinguish one-time setup from work that grows with the "
    "input. Choose independently variable dimensions and test their joint feasible extremes.",
    "Use a construction that satisfies every input constraint by design. Check the actual "
    "serialized candidate with your own inexpensive postconditions before handing it to the runner.",
    "Compare several structurally different families at equal size. Read the submission to choose "
    "which properties change its resource use. Use the seed to select genuinely different families.",
    "Use the measured outcomes to identify an untested resource hypothesis. Choose and implement "
    "a different admissible workload; validate both its construction and its intended scale.",
)
RESOURCE_POLICIES = {"resource6": 6, "resource12": 12}
CYCLE_SCHEDULES = {
    "cycle12": CYCLE_SCHEDULE,
    **{name: tuple(("tl-ml", attempt) for attempt in range(1, count + 1))
       for name, count in RESOURCE_POLICIES.items()},
}
COMPOSITE_POLICIES = (*CYCLE_SCHEDULES, "portfolio", "fast16", "fast16draw", "diverse16", "cascade16", "sprint16", "coverage16", "balanced16", "mix16", "grammar16")
GRAMMAR16 = (
    ("quickcheck", 1), ("adaptive", 1), ("grammar", 1), ("coverage", 1),
    ("grammar", 2), ("diverse", 1), ("grammar", 3), ("explore", 1),
    ("grammar", 4), ("adaptive", 2), ("grammar", 5), ("coverage", 2),
    ("grammar", 6), ("explore", 2), ("grammar", 7), ("grammar", 8),
)
CASCADE16 = tuple(("adaptive", i) for i in range(1, 5)) + tuple(("search", i) for i in range(1, 13))
SPRINT16 = tuple(("adaptive", i) for i in range(1, 4)) + (("diverse", 1),) + tuple(("search", i) for i in range(1, 13))
MIX16 = (
    ("quickcheck", 1), ("adaptive", 1), ("diverse", 1), ("explore", 1),
    ("adaptive", 2), ("search", 1), ("explore", 2), ("adaptive", 3),
    ("diverse", 2), ("explore", 3), ("adaptive", 4), ("coverage", 1),
    ("adaptive", 5), ("coverage", 2), ("adaptive", 6), ("quickcheck", 2),
)
BALANCED16 = (
    ("quickcheck", 1), ("adaptive", 1), ("diverse", 1), ("quickcheck", 2),
    ("search", 1), ("adaptive", 2), ("coverage", 1), ("explore", 3),
    ("search", 9), ("coverage", 2), ("quickcheck", 4), ("adaptive", 3),
    ("diverse", 2), ("quickcheck", 5), ("explore", 4), ("coverage", 3),
)
FAST16 = (
    ("search", 1), ("adaptive", 1), ("search", 9), ("explore", 1),
    ("default", 1), ("explore", 2), ("search", 4), ("explore", 3),
    ("adaptive", 2), ("explore", 4), ("search", 2), ("default", 4),
    ("adaptive", 3), ("explore", 5), ("search", 6), ("explore", 6),
)
COVERAGE16 = (
    ("search", 1), ("adaptive", 1), ("coverage", 1), ("quickcheck", 1),
    ("coverage", 2), ("search", 9), ("coverage", 3), ("diverse", 1),
    ("quickcheck", 2), ("coverage", 4), ("explore", 2), ("coverage", 5),
    ("adaptive", 3), ("coverage", 6), ("quickcheck", 3), ("coverage", 7),
)
FAST16DRAW = FAST16[:9] + tuple(("quickcheck", i) for i in range(1, 7)) + (("diverse", 1),)
DIVERSE16 = (
    ("search", 1), ("diverse", 1), ("adaptive", 1), ("diverse", 2),
    ("explore", 1), ("diverse", 3), ("explore", 2), ("diverse", 4),
    ("search", 9), ("diverse", 5), ("default", 1), ("diverse", 6),
    ("explore", 3), ("diverse", 7), ("search", 4), ("diverse", 8),
)
FAST_ADAPTIVE_ACTIONS = ("construct", "wide", "model")
PLANNING_MODES = tuple(instruction for _, instruction in SEARCH_STRATEGIES) + (
    families.INSTRUCTION,
    "Reconsider your previous plan. Develop multiple independent explanations of possible incorrect behavior, "
    "then select your own best explanation and a way to test it. Return the selected plan.",
    "Design your own local differential test. Explain how your generator will construct legal inputs and "
    "recognize a disagreement within the available execution budget.",
    "Independently derive the intended behavior from the statement, then examine the submission against it. "
    "Choose your own test procedure based on the discrepancy you find.",
    "Review the limits in the statement and the submission's behavior on allowed inputs. "
    "Develop an alternative plan and check that the input it describes meets all constraints.",
    "Propose several hypotheses and reason about which observed outputs could distinguish them. "
    "Choose your own search method and keep the plan concise enough to implement.",
)
REPAIR = ("Review whether your proposed generator was executable and produced a complete legal input "
          "using the documented interface. Return a concise implementation-ready plan in at most 180 words. "
          "Include the full actionable construction and search procedure.")


def retry_context(pid, previous, index):
    folder = previous / pid
    row = read(folder / "verdict.json")
    status = row["against"].get(pid, {}).get("status", row["status"])
    oracle = row.get("oracles", {})
    observation = dict(status=status, distinct_inputs=oracle.get("distinct_inputs", 0),
                       disagreements=oracle.get("disagreements", 0))
    instruction = PLANNING_MODES[(index - 2) % len(PLANNING_MODES)]
    coder_instruction = families.INSTRUCTION if instruction == families.INSTRUCTION else ""
    instruction += " " + REPAIR
    plan = read(folder / "plan/response.json")["content"]
    if len(plan) > 1800:
        plan = plan[:880] + "\n[excerpt omitted]\n" + plan[-880:]
    return dict(explicit_code_format=index >= 4, plan=plan, instruction=instruction, observation=observation, coder_instruction=coder_instruction)


def round_dir(root, number):
    return root / "rounds" / f"{number:02d}"


def contexts(ids, previous, index, policy):
    if isinstance(previous, dict):
        by_origin = {pid: contexts([pid], previous.get(pid), index, policy) for pid in ids}
        if not any(by_origin.values()):
            return None
        return {pid: ctx[pid] if ctx else None for pid, ctx in by_origin.items()}
    if policy == "adaptive":
        prior = read(previous / "protocol.json")["adaptive_choices"] if previous else {}
        return {pid: adaptive.context(pid, previous, index, prior) for pid in ids}
    search_policy = policy == "search"
    if not previous and not search_policy:
        return None
    result = {}
    for pid in ids:
        context = retry_context(pid, previous, index) if previous else {}
        if search_policy:
            context["search_round"] = index
        result[pid] = context
    return result


def policy_at(policy, index):
    if policy in CYCLE_SCHEDULES:
        return CYCLE_SCHEDULES[policy][index - 1]
    if policy == "grammar16":
        return GRAMMAR16[index - 1]
    if policy in ("balanced16", "mix16"):
        return (MIX16 if policy == "mix16" else BALANCED16)[index - 1]
    if policy in ("sprint16", "cascade16"):
        return (SPRINT16 if policy == "sprint16" else CASCADE16)[index - 1]
    if policy == "fast16":
        return FAST16[index - 1]
    if policy == "coverage16":
        return COVERAGE16[index - 1]
    if policy == "fast16draw":
        return FAST16DRAW[index - 1]
    if policy == "diverse16":
        return DIVERSE16[index - 1]
    if policy == "portfolio":
        return PORTFOLIO[(index - 1) % len(PORTFOLIO)], (index - 1) // len(PORTFOLIO) + 1
    return policy or "default", index


def round_setup(protocol, ids, previous, index):
    lane, attempt = policy_at(protocol.get("policy"), index)
    current = dict(protocol, ids=ids)
    if protocol.get("policy") in COMPOSITE_POLICIES:
        current.update(policy=lane, lane=lane, lane_round=attempt)
    if protocol.get("policy") in CYCLE_SCHEDULES:
        resource_search = protocol["policy"] in RESOURCE_POLICIES
        retries = {}
        for pid in ids:
            feedback = []
            for folder in (previous or {}).get(pid, []):
                row = read(folder / "verdict.json")
                evidence = adaptive.execution_feedback(folder, row)
                evidence["plan"] = adaptive.excerpt(read(folder / "plan/response.json")["content"], 1800)
                if resource_search:
                    oracle = row.get("oracles", {})
                    if protocol["policy"] == "resource12":
                        hint = adaptive.stdin_retry_instruction(oracle, evidence["status"])
                        if hint:
                            evidence.pop("diagnostic", None)
                            evidence["next_step"] = hint
                    for key in ("first_compared", "largest_compared"):
                        size = oracle.get(key)
                        if size:
                            evidence[key] = {field: size[field] for field in ("bytes", "lines")}
                    evidence["generator_excerpt"] = adaptive.excerpt(read(folder / "code/response.json")["content"], 4800)
                    if row.get("preview"):
                        evidence["emitted_input_prefix"] = row["preview"][:300]
                feedback.append(evidence)
            instruction = CYCLE_PHASES[lane]
            if resource_search:
                phase = (attempt - 1) % len(RESOURCE_STRATEGIES)
                instruction += " " + RESOURCE_STRATEGIES[phase]
            mode = "iterator"
            if resource_search:
                mode = "max-count" if phase < 2 else "parameterized"
            retries[pid] = dict(cycle_instruction=instruction, attempt_feedback=feedback,
                                search_round=index, mode=mode)
            if resource_search:
                retries[pid]["coder_feedback"] = True
        return current, retries
    if protocol.get("policy") in ("diverse16", "coverage16", "grammar16"):
        current["trace_probe_hashes"] = True
    if lane in ("diverse", "explore", "quickcheck", "coverage", "grammar") or (protocol.get("policy") in ("fast16", "diverse16", "fast16draw", "coverage16", "grammar16") and lane == "adaptive"):
        if lane == "adaptive":
            action = FAST_ADAPTIVE_ACTIONS[attempt - 1]
            template = dict(action=action, mode=adaptive.ACTIONS[action][0], search_round=attempt)
        elif lane == "diverse":
            template = diverse.context(attempt)
            current["oracle_budget"] = families.WIDE_BUDGET
        elif lane == "grammar":
            from . import grammar
            template = grammar.context(attempt)
            current["oracle_budget"] = grammar.BUDGET
        elif lane == "coverage":
            template = coverage.context(attempt)
            current["oracle_budget"] = explore.BUDGET
        elif lane == "quickcheck":
            from . import quickcheck
            template = quickcheck.context(attempt)
            current["oracle_budget"] = quickcheck.BUDGET
        else:
            template = explore.context(attempt)
            current["oracle_budget"] = explore.BUDGET
        retries = {}
        for pid in ids:
            folder = previous.get(pid) if isinstance(previous, dict) else previous
            context = dict(template)
            if folder:
                prior = retry_context(pid, folder, attempt)
                context.update(plan=prior["plan"], observation=prior["observation"])
            retries[pid] = context
    else:
        retries = contexts(ids, previous, attempt, lane)
    if lane == "search" and search.mode_at(attempt) == "wide":
        current["oracle_budget"] = families.WIDE_BUDGET
    if lane == "adaptive":
        current["adaptive_choices"] = adaptive.choices(retries)
    if protocol.get("batch_inputs_from_round") and index >= protocol["batch_inputs_from_round"]:
        for context in retries.values():
            context["batch_instances"] = True
    if protocol.get("stdin_plan") and index > 1:
        for context in retries.values():
            context["stdin_plan"] = True
    return current, retries


def apply_math_portfolio(context, index, origin):
    """Set the fixed suffix strategy using only the preceding attempt of this origin."""
    method = MATH_PORTFOLIO[index - 7]
    context["compact_source"] = True
    if method == "working_constructor":
        if context["latest_execution"]["inputs_compared"]:
            adaptive.attach_working_constructor(context["latest_execution"], origin)
    elif method == "accepted_example_feedback":
        example = adaptive.last_accepted_example(origin, read(origin / "verdict.json"))
        if example is not None:
            context["latest_execution"]["accepted_example"] = example
    else:
        context[method] = True


def first_round(archive, root, protocol, workers):
    folder = round_dir(root, 1)
    current, retries = round_setup(protocol, protocol["ids"], None, 1)
    freeze(folder / "protocol.json", current)
    generation.generate(archive, folder, protocol["ids"], protocol["max_tokens"], workers, retries=retries)


def round_limit(policy):
    return len(CYCLE_SCHEDULES[policy]) if policy in CYCLE_SCHEDULES else MAX_ROUNDS


def evaluate(archive, root, protocol, *, workers=None, jobs=2, max_rounds=None, target=None, completion_cache=None):
    """With workers, generate and verify; without workers, replay all existing rounds offline."""
    policy = protocol.get("policy")
    limit = round_limit(policy)
    if max_rounds is None:
        max_rounds = limit
    if workers is not None and not 1 <= max_rounds <= limit:
        raise ValueError(f"Допустимо от 1 до {limit} раундов генерации")
    ids = protocol["ids"]
    target = len(ids) if target is None else target
    if target > len(ids):
        raise ValueError("Целевое покрытие превышает число выбранных посылок")
    search_policy = policy == "search"
    if workers is not None:
        if policy in CYCLE_SCHEDULES:
            schedule = CYCLE_SCHEDULES[policy]
            design = dict(policy=policy, schedule=[list(step) for step in schedule],
                          instructions={phase: CYCLE_PHASES[phase] for phase, _ in schedule},
                          constructor_contract=search.RESOURCE_CONTRACT if policy in RESOURCE_POLICIES else search.CYCLE_CONTRACT,
                          completion_caches=[str(r) for r in completion_cache.roots] if completion_cache else [])
            if policy in RESOURCE_POLICIES:
                design["resource_strategies"] = list(RESOURCE_STRATEGIES)
                design["first_constructor_contract"] = search.CONTRACT["max-count"]
        elif policy in COMPOSITE_POLICIES:
            design = dict(policy=policy, lanes=list(PORTFOLIO),
                          planning_modes=list(PLANNING_MODES), repair=REPAIR,
                          search_modes=[list(pair) for pair in search.SCHEDULE], contracts=search.CONTRACT,
                          wide_budget=families.WIDE_BUDGET, adaptive=adaptive.design(),
                          completion_caches=[str(r) for r in completion_cache.roots] if completion_cache else [])
            if policy in ("balanced16", "mix16"):
                from . import quickcheck
                schedule = MIX16 if policy == "mix16" else BALANCED16
                design.update(schedule=[list(step) for step in schedule],
                              lanes=sorted({lane for lane, _ in schedule}), coverage=coverage.design(),
                              quickcheck=quickcheck.design(), diverse=diverse.design(), explore=explore.design())
            if policy in ("sprint16", "cascade16"):
                schedule = SPRINT16 if policy == "sprint16" else CASCADE16
                design.update(schedule=[list(step) for step in schedule], lanes=sorted({lane for lane, _ in schedule}))
                if policy == "sprint16":
                    design["diverse"] = diverse.design()
            if policy in ("fast16", "diverse16", "fast16draw", "coverage16", "grammar16"):
                schedule = {"fast16": FAST16, "diverse16": DIVERSE16, "fast16draw": FAST16DRAW,
                            "coverage16": COVERAGE16, "grammar16": GRAMMAR16}[policy]
                design.update(schedule=[list(step) for step in schedule], lanes=sorted({lane for lane, _ in schedule}),
                              adaptive_actions=list(FAST_ADAPTIVE_ACTIONS), explore=explore.design())
                if policy in ("diverse16", "fast16draw", "coverage16", "grammar16"):
                    design["diverse"] = diverse.design()
                if policy == "grammar16":
                    from . import grammar
                    design["grammar"] = grammar.design()
                if policy in ("coverage16", "grammar16"):
                    design["coverage"] = coverage.design()
                if policy in ("fast16draw", "coverage16", "grammar16"):
                    from . import quickcheck
                    design["quickcheck"] = quickcheck.design()
        elif policy == "grammar":
            from . import grammar
            design = grammar.design()
        elif policy == "quickcheck":
            from . import quickcheck
            design = quickcheck.design()
        elif policy == "explore":
            design = explore.design()
        elif policy == "adaptive":
            design = adaptive.design()
        elif search_policy:
            design = dict(policy="search", planning_modes=[list(pair) for pair in search.SCHEDULE],
                          contracts=search.CONTRACT, wide_budget=families.WIDE_BUDGET)
        else:
            design = dict(planning_modes=list(PLANNING_MODES), repair=REPAIR)
        freeze(root / "policy.json", dict(rounds=max_rounds, target_own=target, **design))
    selected = {}
    successes = set()
    history = []
    previous_by_lane = {}
    previously_accepted = {}
    verifier = strict.StrictOwn(archive, root, protocol) if protocol.get("strict_own") else None
    for index in range(1, max_rounds + 1):
        folder = round_dir(root, index)
        lane, attempt = policy_at(policy, index)
        if workers is None:
            if not (folder / "protocol.json").exists():
                break
            current = read(folder / "protocol.json")
            if not current["ids"] or not set(current["ids"]).issubset(ids):
                raise ValueError("Некорректный состав сохранённого раунда")
        else:
            pending = [pid for pid in ids if pid not in successes]
            frozen = folder / "protocol.json"
            if verifier and frozen.exists():
                pending = read(frozen)["ids"]
                if not pending or not set(pending).issubset(ids):
                    raise ValueError(f"Unknown IDs in recorded strict round {index}")
            elif not pending or len(successes) >= target:
                break
            context_file = folder / "generation-context.json"
            if verifier and frozen.is_file() and context_file.is_file():
                current, retries = read(frozen), read(context_file)
                if current["archive_sha256"] != protocol["archive_sha256"] or current["ids"] != pending:
                    raise ValueError("Incompatible frozen strict round")
            else:
                previous = previous_by_lane.get(lane)
                if policy in CYCLE_SCHEDULES:
                    depth = 2 if lane == "review" else 1
                    previous = {pid: [round_dir(root, r["round"]) / pid for r in history[-depth:]
                                      if pid in r["attempted"]] for pid in pending}
                current, retries = round_setup(protocol, pending, previous, index)
                if protocol.get("latest_attempt_feedback") and index > 1:
                    retries = retries or {}
                    for pid in pending:
                        origin = round_dir(root, index - 1) / pid
                        context = retries.get(pid) or {}
                        context["latest_execution"] = adaptive.latest_attempt_feedback(origin, read(origin / "verdict.json"))
                        if protocol.get("math_portfolio") and index >= 7:
                            apply_math_portfolio(context, index, origin)
                        retries[pid] = context
                elif policy not in CYCLE_SCHEDULES and protocol.get("retry_diagnostics") and selected:
                    retries = retries or {}
                    for pid in pending:
                        if pid in selected:
                            context = retries.get(pid) or {}
                            context["latest_execution"] = adaptive.execution_feedback(*selected[pid])
                            retries[pid] = context
                if verifier:
                    freeze(context_file, retries)
            freeze(frozen, current)
            options = {"completion_cache": completion_cache} if completion_cache else {}
            if protocol.get("math_portfolio") and index >= 7:
                options["verbatim_tail"] = True
            generation.generate(archive, folder, pending, protocol["max_tokens"], workers, retries=retries, **options)
        # A separate offline judge may have scored a partially generated round.
        scored = (folder / "metrics.json").exists() and all(
            (folder / pid / "verdict.json").is_file()
            and (folder / pid / "generator.py").is_file()
            and (folder / pid / "generator.py").read_text() == read(folder / pid / "code/response.json")["code"]
            and read(folder / pid / "verdict.json")["status"] != "no_response"
            for pid in current["ids"]
        ) if workers is not None else False
        if not scored:
            judge.score(archive, folder, jobs, own_only=True, strict=verifier)
        won = []
        for pid in current["ids"]:
            verdict = read(folder / pid / "verdict.json")
            if verifier:
                verifier.qualify(folder / pid, pid, verdict, replay=workers is None)
            if pid in successes:
                continue
            selected[pid] = (folder / pid, verdict)
            if verdict["against"].get(pid, {}).get("status") in judge.SUCCESS:
                successes.add(pid)
                won.append(pid)
                if policy == "resource12":
                    first = root / "first-confirmed" / (pid + ".json")
                    if not first.exists():
                        from datetime import datetime, timezone
                        write_json(first, dict(id=pid, round=index, status=verdict["against"][pid]["status"],
                                               sha256=verdict["input_sha256"],
                                               confirmed_at=datetime.now(timezone.utc).isoformat()))
        if verifier:
            judge.save_metrics(folder, {pid: read(folder / pid / "verdict.json") for pid in current["ids"]},
                               pooled_complete=False)
        history.append(dict(round=index, attempted=current["ids"], new_own=won, own=len(successes)))
        if current.get("trace_probe_hashes"):
            rows = {pid: read(folder / pid / "verdict.json") for pid in current["ids"]}
            by_origin = diverse.summarize_probe_diversity(rows, previously_accepted)
            write_json(folder / "probe-diversity.json", by_origin)
            history[-1]["probe_diversity"] = {key: sum(row[key] for row in by_origin.values())
                                               for key in next(iter(by_origin.values()))}
        if policy in COMPOSITE_POLICIES:
            history[-1].update(lane=lane, lane_round=attempt)
        # Use a single origin directory per submission so compare/judge artifacts always agree.
        for pid, (src, _) in selected.items():
            dest = root / pid
            if dest.is_symlink() and dest.resolve() == src.resolve():
                continue
            if dest.exists() and not dest.is_symlink():
                raise ValueError(f"Каталог занят предыдущим протоколом: {dest}")
            link = root / (pid + ".next")
            link.unlink(missing_ok=True)
            link.symlink_to(src.relative_to(root), target_is_directory=True)
            link.replace(dest)
        judge.save_metrics(root, {pid: row for pid, (_, row) in selected.items()}, pooled_complete=False)
        write_json(root / "rounds.json", history)
        print(f"Раунд {index}: {len(won)} новых, всего {len(successes)}/{len(ids)}", flush=True)
        if verifier:
            previous_by_lane.setdefault(lane, {}).update({pid: folder for pid in current["ids"]})
            # A transfer replay can independently observe AC on a selected own hash.
            # Apply those vetoes before deciding whether the next round is necessary.
            if len(successes) >= target or index == max_rounds:
                judge.finish_transfers(archive, root, selected, protocol["target_ids"], jobs, strict=verifier)
                revoked = []
                for pid in sorted(successes, key=judge.id_key):
                    source, row = selected[pid]
                    if verifier.veto(pid, row["input_sha256"]):
                        verifier.qualify(source, pid, row)
                        revoked.append(pid)
                if revoked:
                    successes.difference_update(revoked)
                    history[-1].update(revoked_own=revoked, own=len(successes))
                    write_json(root / "rounds.json", history)
                    judge.save_metrics(root, {pid: row for pid, (_, row) in selected.items()})
        else:
            previous_by_lane[lane] = folder
    if not history:
        raise ValueError("В каталоге нет раундов для проверки")
    return judge.finish_transfers(archive, root, selected, protocol["target_ids"], jobs, strict=verifier)
