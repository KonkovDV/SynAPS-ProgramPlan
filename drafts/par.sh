#!/bin/bash
# Полный набор тестов в четыре параллельных потока: файлы раскладываются по весу.
cd "$(dirname "$0")/.." || exit 2
S=out/par
rm -rf "$S"; mkdir -p out "$S"
PY=.venv/bin/python
"$PY" - "$S" <<'PY'
import sys, pathlib, json
out = pathlib.Path(sys.argv[1])
weights = {}
w = pathlib.Path("out/par_weights.json")
if w.exists():
    weights = json.loads(w.read_text())
files = sorted(str(p) for p in pathlib.Path("tests").glob("test_*.py"))
files.sort(key=lambda f: -weights.get(f, 1.0))
parts = [[0.0, []] for _ in range(4)]
for f in files:
    p = min(parts, key=lambda x: x[0]); p[0] += weights.get(f, 1.0); p[1].append(f)
for i, (_, fs) in enumerate(parts):
    (out / f"{i}.lst").write_text("\n".join(fs))
PY
for i in 0 1 2 3; do
  "$PY" -m pytest -q -p no:cacheprovider --durations=0 --durations-min=0.05 $(cat "$S/$i.lst") > "$S/$i.txt" 2>&1 &
done
wait
"$PY" - "$S" <<'PY'
import re, sys, pathlib, json, collections
out = pathlib.Path(sys.argv[1]); w = collections.Counter()
total = collections.Counter()
for i in range(4):
    t = (out / f"{i}.txt").read_text()
    for m in re.finditer(r"^\s*([\d.]+)s (?:call|setup|teardown)\s+(\S+?)::", t, re.M):
        w[m.group(2)] += float(m.group(1))
    last = next((l for l in reversed(t.strip().splitlines()) if re.search(r"\d+ (passed|failed|error)", l)), "нет итога")
    print(i, last)
    for n, k in re.findall(r"(\d+) (passed|failed|error|errors|skipped|xfailed)", last):
        total[k] += int(n)
    for line in t.splitlines():
        if line.startswith(("FAILED", "ERROR")):
            print("   ", line[:230])
pathlib.Path("out/par_weights.json").write_text(json.dumps(w))
print(dict(total))
PY
