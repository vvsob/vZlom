"""Run the saved twelve-round resource policy with the local contest judge."""
from . import common, generation, rounds as schedule


def run(archive, root, *, ids, rounds, workers, max_tokens, target):
    if not 1 <= rounds <= 12:
        raise ValueError("Для resource12 допустимо от 1 до 12 раундов")
    cases = common.load_inputs(archive)
    selected = set(cases if ids is None else ids)
    if not selected or selected - cases.keys() or (ids is not None and len(selected) != len(ids)):
        raise ValueError("Неизвестные или повторяющиеся идентификаторы посылок")
    ordered = [pid for pid in cases if pid in selected]
    tasks = {pid.split("-")[0] for pid in ordered}
    if target is not None and not 1 <= target <= len(ordered):
        raise ValueError("Цель выходит за пределы выбранных посылок")
    protocol = dict(version=2, strategy=common.PROTOCOL, archive_sha256=common.digest(archive),
                    ids=ordered, target_ids=[pid for pid in cases if pid.split("-")[0] in tasks],
                    model=generation.MODEL, endpoint=generation.ENDPOINT, max_tokens=max_tokens,
                    retry_diagnostics=True, policy="resource12", strict_own=True)
    common.freeze(root / "protocol.json", protocol)
    metrics = schedule.evaluate(archive, root, protocol, workers=workers, jobs=1,
                                max_rounds=rounds, target=target)
    return dict(metrics, total=len(ordered))
