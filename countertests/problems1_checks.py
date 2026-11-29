"""Local judging fixture for the five statements in problems(1).zip."""
import math
import re
from . import problems1_validators

INTEGER = re.compile(r"[+-]?[0-9]+")
REAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

def require(condition):
    if not condition:
        raise ValueError("invalid")

def integer(token):
    require(INTEGER.fullmatch(token))
    return int(token)

def numbers(row):
    return [integer(t) for t in row]

TITLES = {
    1: "# Сортировка слиянием",
    2: "# Радио Байтик",
    3: "# Проверка красно-черного дерева",
    4: "# НГУ-стройка",
    5: "# Интересные отрезки",
}


def validate(task, data):
    require(problems1_validators.validate(task, data))
    rows = data.strip().splitlines()
    if task in (1, 5):
        return int(rows[0])
    if task == 2:
        return [tuple(map(int, line.split())) for line in rows[1:]]
    if task == 4:
        tokens = iter(map(int, data.split()))
        count, width, length = next(tokens), next(tokens), next(tokens)
        return width, length, [tuple(next(tokens) for _ in range(6)) for _ in range(count)]
    return None

def radio_answer(points, output):
    vals=output.split()
    require(len(vals)==len(points)+1 and REAL.fullmatch(vals[0]))
    radius=float(vals[0])
    colors=numbers(vals[1:])
    require(math.isfinite(radius) and radius>=0 and all(c in (1,2) for c in colors))
    groups=[[],[]]
    nearest=math.inf
    for (x,y), color in zip(points,colors):
        group=groups[color-1]
        for a,b in group:
            d=(x-a)**2+(y-b)**2
            if d<nearest:
                nearest=d
        group.append((x,y))
    capacity=math.sqrt(nearest)/2
    require(radius <= capacity + 1e-6)
    return radius,capacity

def normalize(task, ctx, output):
    vals=output.split()
    if task in (1,5):
        require(len(vals)==ctx)
        return numbers(vals)
    if task==3:
        require(vals in (['YES'],['NO']))
        return vals[0]
    if task==2:
        radius,capacity=radio_answer(ctx,output)
        require(abs(radius-capacity)<=1e-6)
        return capacity
    if vals==['NO']:
        return 0
    require(len(vals)>=3 and vals[0]=='YES')
    width,length,boxes=ctx
    count=integer(vals[1])
    chosen=numbers(vals[2:])
    require(count==len(chosen) and count>0 and len(set(chosen))==count)
    require(all(1<=i<=len(boxes) for i in chosen))
    selected=[boxes[i-1] for i in chosen]
    require(max(b[2] for b in selected)<min(b[5] for b in selected))
    require(sum((u-x)*(v-y) for x,y,z,u,v,w in selected)==width*length)
    return count

def matches(task,ctx,output,expected):
    if task==2:
        radius,_=radio_answer(ctx,output)
        return abs(radius-expected)<=1e-6
    return normalize(task,ctx,output)==expected
