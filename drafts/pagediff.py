"""What changed between the recorded page edits and today's: per seed, the paths that differ."""
import json, sys, logging, collections
logging.disable(logging.CRITICAL)
sys.path.insert(0, ".")
from scripts.build_page_edits import RECORD, case
paths = collections.Counter(); shown = 0
def walk(a, b, path):
    if type(a) is not type(b): yield path, a, b
    elif isinstance(a, dict):
        for k in sorted(a.keys() | b.keys()): yield from walk(a.get(k), b.get(k), f"{path}.{k}")
    elif isinstance(a, list):
        if len(a) != len(b): yield path + "#", len(a), len(b)
        else:
            for x, y in zip(a, b): yield from walk(x, y, path + "[]")
    elif a != b: yield path, a, b
for rec in json.loads(RECORD.read_text())["cases"]:
    now = json.loads(json.dumps(case(rec["seed"]), ensure_ascii=False))
    diff = list(walk({k: rec[k] for k in ("edits", "data")}, {k: now[k] for k in ("edits", "data")}, ""))
    for p, _a, _b in diff: paths[p] += 1
    if diff and shown < 4:
        shown += 1; print(rec["seed"], [(p, str(a)[:70], str(b)[:70]) for p, a, b in diff][:6])
print(paths.most_common(40))
