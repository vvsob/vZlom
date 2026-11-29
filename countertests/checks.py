"""Input constraints and output equivalence for the ten numbered tasks."""
import re


class UnsupportedCheck(Exception):
    """The input is outside the checker’s supported domain."""


class OutputTokens:
    """Local output comparison when the contest platform owns the task checks."""

    @staticmethod
    def validate(task, data):
        if not data.strip() or "\x00" in data:
            raise ValueError("invalid_input")

    @staticmethod
    def normalize(task, context, output):
        return output.split()

    @staticmethod
    def matches(task, context, output, expected):
        return output.split() == expected


def require(condition):
    if not condition:
        raise ValueError("input or output violates the task constraints")


def integers(line, count, low, high):
    words = line.split()
    require(len(words) == count)
    require(all(re.fullmatch(r"[+-]?[0-9]+", word) for word in words))
    values = list(map(int, words))
    require(all(low <= value <= high for value in values))
    return values


def check_tournament(lines):
    teams, = integers(lines[0], 1, 1, 100)
    require(len(lines) == 2)
    scores = integers(lines[1], teams, 0, 2 * (teams - 1))
    require(scores == sorted(scores, reverse=True))
    # The weakest j teams earn at least j*(j-1) points in their internal games.
    total = 0
    for count, score in enumerate(reversed(scores), 1):
        total += score
        require(total >= count * (count - 1))
    require(total == teams * (teams - 1))
    return scores


def check_graph(lines):
    vertices, edges = integers(lines[0], 2, 1, 100000)
    require(vertices >= 2 and len(lines) == edges + 2)
    parent = list(range(vertices + 1))

    def component(vertex):
        while parent[vertex] != vertex:
            parent[vertex] = parent[parent[vertex]]
            vertex = parent[vertex]
        return vertex

    groups = vertices
    for line in lines[1:-1]:
        start, end = integers(line, 2, 1, vertices)
        require(start != end)
        left, right = component(start), component(end)
        if left != right:
            parent[left] = right
            groups -= 1
    start, end = integers(lines[-1], 2, 1, vertices)
    require(start != end and groups == 1)


def cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def intersect(a, b, c, d):
    for axis in (0, 1):
        lower = max(min(a[axis], b[axis]), min(c[axis], d[axis]))
        upper = min(max(a[axis], b[axis]), max(c[axis], d[axis]))
        if lower > upper:
            return False
    return cross(a, b, c) * cross(a, b, d) <= 0 and cross(c, d, a) * cross(c, d, b) <= 0


def check_polygon(lines):
    count, x, y = integers(lines[0], 3, -10000, 90000)
    require(1 <= count <= 90000 and abs(x) <= 10000 and abs(y) <= 10000)
    require(len(lines) == count + 1)
    points = [tuple(integers(line, 2, -10000, 10000)) for line in lines[1:]]
    require(len(set(points)) == count)
    if count <= 2:
        return
    if count > 1000:
        raise UnsupportedCheck("polygon simplicity check supports up to 1000 vertices")
    edges = list(zip(points, points[1:] + points[:1]))
    require(sum(a[0] * b[1] - a[1] * b[0] for a, b in edges) != 0)
    for i, (a, b) in enumerate(edges):
        for j in range(i + 2, count):
            if i == 0 and j == count - 1:
                continue
            require(not intersect(a, b, *edges[j]))


def validate(task, data):
    """Validate the whole input and return context needed to assess an answer."""
    lines = data.strip().splitlines()
    require(bool(lines))
    if task == 1:
        require(len(lines) == 1)
        integers(lines[0], 5, 1, 10**6)
    elif task == 2:
        require(len(lines) == 2)
        for line in lines:
            integers(line, 1, 1, 10**9)
    elif task == 3:
        count, = integers(lines[0], 1, 1, 1000)
        require(len(lines) == count + 3)
        names = [line.strip() for line in lines[1:-2]]
        require(len(set(names)) == count and all(re.fullmatch("[a-z]{1,2000}", name) for name in names))
        queries, = integers(lines[-2], 1, 1, 10)
        return names, integers(lines[-1], queries, 1, count)
    elif task == 4:
        require(len(lines) == 3)
        count, _ = integers(lines[0], 2, 1, 10000)
        require(count <= 100)
        integers(lines[1], count, 1, 100)
        integers(lines[2], count, 1, 100)
    elif task == 5:
        count, = integers(lines[0], 1, 1, 1000)
        require(len(lines) == count + 1)
        for line in lines[1:]:
            start, _, end, _ = integers(line, 4, 0, 59)
            require(start <= 23 and end <= 23)
    elif task == 6:
        require(len(lines) == 2)
        integers(lines[0], 1, 1, 10**9)
        integers(lines[1], 31, 1, 10**9)
    elif task == 7:
        return check_tournament(lines)
    elif task == 8:
        check_graph(lines)
    elif task == 9:
        count, = integers(lines[0], 1, 1, 10**6)
        require(len(data.encode()) <= 1_000_000 and len(lines) == count + 1)
        require(all(re.fullmatch(r"[+-]?[0-9]{1,5000}", line.strip()) for line in lines[1:]))
        return count
    elif task == 10:
        check_polygon(lines)
    else:
        raise UnsupportedCheck(f"no checker for task {task}")


def route_costs(context, output):
    names, targets = context
    lines = iter(line.strip() for line in output.strip().splitlines())
    position = 0
    costs = []
    for target in targets:
        length = int(next(lines, ""))
        require(0 <= length <= len(names))
        keys = [next(lines, "") for _ in range(length)]
        index = 0
        while index < length:
            key = keys[index]
            index += 1
            if key in ("up", "down"):
                step = 1 if key == "down" else -1
                position = (position + step) % len(names)
            elif key == "Alt":
                start = index
                while index < length and re.fullmatch("[a-z]", keys[index]):
                    index += 1
                prefix = "".join(keys[start:index])
                for delta in range(len(names)):
                    candidate = (position + delta) % len(names)
                    if names[candidate].startswith(prefix):
                        position = candidate
                        break
            else:
                raise ValueError("unknown key")
        require(position + 1 == target)
        costs.append(length)
    require(next(lines, None) is None)
    return costs


def normalize(task, context, output):
    """Validate and normalize outputs. Equal normalized values are equivalent."""
    if task == 3:
        return route_costs(context, output)
    if task == 7:
        teams = len(context)
        lines = output.strip().splitlines()
        require(len(lines) == teams)
        table = [integers(line, teams, 0, 2) for line in lines]
        for i, row in enumerate(table):
            require(sum(row) == context[i] and row[i] == 0)
            require(all(row[j] + table[j][i] == 2 for j in range(i)))
        return True
    if task == 9:
        answers = output.split()
        require(len(answers) == context and all(word in ("Yes", "No") for word in answers))
        return answers
    if task == 10:
        answers = output.split()
        require(len(answers) == 1 and answers[0] in ("YES", "NO"))
        return answers[0]
    if task in (1, 2, 4, 5, 6, 8):
        return integers(output, 2 if task == 1 else 1, -10**30, 10**30)
    raise UnsupportedCheck(f"no checker for task {task}")


def matches(task, context, output, expected):
    return normalize(task, context, output) == expected
