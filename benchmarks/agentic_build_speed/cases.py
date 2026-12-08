"""Fixed starter projects, public requests, and separate held-out checks."""

CASES = {
    "bug": (
        "Fix tally(rows) in project.py. Sum all signed quantities per item, including repeated "
        "nonadjacent items. Preserve first-seen key order and keys whose total is zero. Accept "
        "one-shot iterables. Empty input returns an empty dict. Preserve the function signature.",
        """def tally(rows):
    result = {}
    for item, quantity in rows:
        result[item] = quantity
    return result
""",
        """from project import tally
assert list(tally(iter([('z', 4), ('a', 3), ('z', -4), ('a', -5)])).items()) == [('z', 0), ('a', -2)]
assert tally(iter([])) == {}
assert tally((('x', i) for i in [2, 3, -1])) == {'x': 4}
""",
    ),
    "feature": (
        "Extend project.py with windows(values, size), returning a list of tuples of consecutive "
        "items with stride one. Support one-shot iterables. Input shorter than size returns []. "
        "size is an integer and size <= 0 raises ValueError even for empty input. Preserve pairs(values).",
        """def pairs(values):
    values = list(values)
    return list(zip(values, values[1:]))
""",
        """from project import pairs, windows
assert windows(iter('abca'), 3) == [('a','b','c'), ('b','c','a')]
assert windows(iter([0,0,1]), 1) == [(0,), (0,), (1,)]
assert windows([], 2) == [] and windows([1], 2) == []
assert pairs(iter('abc')) == [('a','b'), ('b','c')]
for size in (0, -2):
    try: windows(iter([]), size)
    except ValueError: pass
    else: raise AssertionError('size must be positive')
""",
    ),
    "refactor": (
        "Refactor project.py to remove the duplicated subtotal calculation from invoice_total(lines) "
        "and invoice_balance(lines, paid). Both public functions must directly call a single shared "
        "helper in project.py that computes the subtotal once per call. Retain signatures, signed "
        "integer cent arithmetic, zero for an empty total, and support for one-shot iterables. "
        "The helper name is your choice.",
        """def invoice_total(lines):
    subtotal = 0
    for units, cents in lines:
        subtotal += units * cents
    return subtotal


def invoice_balance(lines, paid):
    subtotal = 0
    for units, cents in lines:
        subtotal += units * cents
    return subtotal - paid
""",
        """import ast, inspect, project
for lines, paid, expected in [([],7,0), ([(3,7),(-2,4),(1,-5)],11,8), ([(10**10,10**9)],2,10**19)]:
    assert project.invoice_total(iter(lines)) == expected
    assert project.invoice_balance(iter(lines),paid) == expected-paid
tree = ast.parse(inspect.getsource(project))
funcs = {n.name:n for n in tree.body if isinstance(n,ast.FunctionDef)}
public = {'invoice_total','invoice_balance'}
calls = [{n.func.id for n in ast.walk(funcs[name]) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)} for name in public]
shared = calls[0] & calls[1] & (funcs.keys()-public)
assert shared, 'public functions must call a common subtotal helper'
for name in public:
    assert not any(isinstance(n,ast.Mult) for n in ast.walk(funcs[name])), 'duplicated subtotal arithmetic'
""",
    ),
}
