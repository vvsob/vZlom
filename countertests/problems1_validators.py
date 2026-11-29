"""Input validators for tasks 1–5 in problems(1).zip.

Run python3 -m countertests.problems1_validators TASK < input.in.
Exit status 0 accepts the input and 1 rejects it. Both outcomes are silent.
"""
import re
import sqlite3
import sys
from contextlib import closing


_INTEGER = re.compile(r"[+-]?[0-9]+")


def _require(condition):
    if not condition:
        raise ValueError


def _integer(token):
    _require(_INTEGER.fullmatch(token))
    return int(token)


def _single(row):
    _require(len(row) == 1)
    return _integer(row[0])


def _merge_sort(rows):
    n = _single(rows[0])
    _require(0 <= n <= 10**6 and len(rows) == (2 if n else 1))
    if n:
        _require(len(rows[1]) == n)
        _require(all(abs(_integer(token)) <= 10**9 for token in rows[1]))


def _radio(rows):
    n = _single(rows[0])
    _require(3 <= n <= 1200 and len(rows) == n + 1)
    points = set()
    for row in rows[1:]:
        _require(len(row) == 2)
        x, y = map(_integer, row)
        _require(max(abs(x), abs(y)) <= 10**4)
        points.add((x, y))
    _require(len(points) == n)


def _red_black_tree(rows):
    # The statement puts the root on a separate line, the samples also use "N root".
    header = rows[0]
    _require(len(header) in (1, 2))
    n = _integer(header[0])
    _require(0 <= n <= 10**5)
    if n == 0:
        _require(len(header) == len(rows) == 1)
        return
    if len(header) == 1:
        _require(len(rows) == n + 2)
        root, nodes = _single(rows[1]), rows[2:]
    else:
        _require(len(rows) == n + 1)
        root, nodes = _integer(header[1]), rows[1:]
    _require(1 <= root <= n)

    edges = {}
    children = set()
    for row in nodes:
        _require(len(row) == 5 and row[4] in ("R", "B"))
        node = _integer(row[0])
        _require(1 <= node <= n and node not in edges and _INTEGER.fullmatch(row[1]))
        edges[node] = []
        for token in row[2:4]:
            if token == "null":
                continue
            child = _integer(token)
            _require(1 <= child <= n and child != root and child not in children)
            children.add(child)
            edges[node].append(child)

    # Unique parents preclude cycles reachable from the root. Check connectivity.
    stack = [root]
    visited = 0
    while stack:
        node = stack.pop()
        visited += 1
        stack.extend(edges[node])
    _require(visited == n)


def _building(rows):
    tokens = (token for row in rows for token in row)
    n, width, length = (_integer(next(tokens, "")) for _ in range(3))
    _require(1 <= n <= 10**5 and 1 <= width <= 10**4 and 1 <= length <= 10**4)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE boxes USING rtree_i32(id, x1,x2, y1,y2, z1,z2)")
        for block in range(n):
            x1, y1, z1, x2, y2, z2 = (_integer(next(tokens, "")) for _ in range(6))
            _require(0 <= x1 < x2 <= width and 0 <= y1 < y2 <= length and 0 <= z1 < z2 <= 10**9)
            # Touching faces are legal. Only intersecting interiors are forbidden.
            overlap = db.execute(
                "SELECT 1 FROM boxes WHERE x1 < ? AND x2 > ? AND y1 < ? AND y2 > ? "
                "AND z1 < ? AND z2 > ? LIMIT 1", (x2, x1, y2, y1, z2, z1)
            ).fetchone()
            _require(overlap is None)
            db.execute("INSERT INTO boxes VALUES(?,?,?,?,?,?,?)", (block, x1, x2, y1, y2, z1, z2))
    _require(next(tokens, None) is None)


def _interesting_segments(rows):
    cases = _single(rows[0])
    _require(1 <= cases <= 10**4 and len(rows) == 1 + 2 * cases)
    total = 0
    for case in range(cases):
        n = _single(rows[2 * case + 1])
        values = rows[2 * case + 2]
        total += n
        _require(2 <= n <= 200000 and total <= 200000 and len(values) == n)
        _require(all(0 <= _integer(token) < 2**18 for token in values))


_TASKS = {1: _merge_sort, 2: _radio, 3: _red_black_tree, 4: _building, 5: _interesting_segments}


def validate(task: int, data: str) -> bool:
    """Return whether the complete input is legal for this archive task."""
    if task not in _TASKS or not data.isascii():
        return False
    rows = [line.split() for line in data.strip().splitlines()]
    if not rows or (task != 4 and not all(rows)):
        return False
    try:
        _TASKS[task](rows)
    except ValueError:
        return False
    return True


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("1", "2", "3", "4", "5"):
        sys.exit(2)
    try:
        data = sys.stdin.buffer.read().decode("ascii")
    except UnicodeDecodeError:
        sys.exit(1)
    sys.exit(0 if validate(int(sys.argv[1]), data) else 1)
