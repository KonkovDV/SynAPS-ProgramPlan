"""satcmp.py FILE...: truth = the best solution any run found; who claimed otherwise."""
import json, sys, collections
runs = {p.split("/")[-1][:-6]: {s: (st, v) for s, st, v in map(json.loads, open(p).read().splitlines())} for p in sys.argv[1:]}
both = sorted(set.intersection(*(set(r) for r in runs.values()))); wrong = collections.defaultdict(list)
for s in both:
    vals = [r[s][1] for r in runs.values() if r[s][1] is not None]; best = min(vals) if vals else None
    for n, r in runs.items():
        st, v = r[s]
        if st == "OPTIMAL" and v != best: wrong[n].append((s, v, best))
        elif st == "INFEASIBLE" and best is not None: wrong[n].append((s, "INFEASIBLE", best))
print("models", len(both), {n: len(wrong[n]) for n in runs})
for n, w in wrong.items(): print(n, w[:8])
