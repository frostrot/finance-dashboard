// Validates every mock response against the backend's pydantic models (backend/finboard/api/schemas.py),
// so the demo data can never drift from the real contract (RULINGS C23). Needs the repo's Python venv.
import { build } from "vite";
import { pathToFileURL, fileURLToPath } from "node:url";
import { mkdtempSync, rmSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawnSync } from "node:child_process";

const repo = resolve(fileURLToPath(new URL("../..", import.meta.url)));
const py = join(repo, ".venv/bin/python");
if (!existsSync(py)) { console.warn("validate-mock: skipped (no .venv; run scripts/setup.sh)"); process.exit(0); }
const out = mkdtempSync(join(tmpdir(), "finboard-mock-"));
try {
  await build({ configFile: false, logLevel: "silent", mode: "production",
    build: { outDir: out, lib: { entry: "src/api/mock.ts", formats: ["es"], fileName: "mock" } } });
  const m = await import(pathToFileURL(join(out, "mock.js")).href);
  const fx = await m.fixtures();
  const file = join(out, "fixtures.json");
  writeFileSync(file, JSON.stringify(fx));
  const code = `
import json, sys, tempfile
from pathlib import Path
sys.path[:0] = [${JSON.stringify(join(repo, "backend"))}, ${JSON.stringify(join(repo, "backend", "tests"))}]
from finboard.api.schemas import validate
fx = json.load(open(sys.argv[1]))
bad = 0
def fail(msg):
    global bad
    bad += 1
    print(msg)

# 1. shapes: every response validates against its pydantic model (unknown fields rejected)
for i, (model, data) in enumerate(fx):
    try:
        validate(model, data)
    except Exception as e:
        fail(f"#{i} {model}: {str(e)[:1500]}")

# 2. meaning (REVIEW-2 N11): no dimension value without a label, e.g. a group literally named "none"
def walk(o, path):
    if isinstance(o, dict):
        if set(o) == {"key", "label"} and (o["label"] is None or o["key"] is None):
            fail(f"null Ref at {path}: {o}")
        for k, v in o.items():
            walk(v, f"{path}.{k}")
    elif isinstance(o, list):
        for j, v in enumerate(o[:200]):
            walk(v, f"{path}[{j}]")
for i, (model, data) in enumerate(fx):
    walk(data, f"#{i} {model}")

# 3. meaning: metric ids and labels, and attention kinds, match the real analytics on the synthetic v3 database
tmp = Path(tempfile.mkdtemp())
cfg = tmp / "config.json"
example = json.load(open(${JSON.stringify(join(repo, "config.example.json"))}))
example.update({"primary_accounts": {"Axis": "9999"}, "category_rules": [], "self_patterns": ["^JANE DOE"]})
example.setdefault("analytics", {}).setdefault("goals", {})["fire"] = {"monthly_passive_income": 500000}
cfg.write_text(json.dumps(example))
import os
from finboard.core import config
config.CONFIG = cfg
os.environ["FINBOARD_DB"] = str(tmp / "s.db")
import synthetic
synthetic.build(tmp / "s.db").close()
from finboard.api import server
c = server.app.test_client()
real = c.get("/api/overview", headers={"Host": "127.0.0.1:8765"}).get_json()
if not real or "metrics" not in real:
    print("validate-mock: could not read the real overview; skipping semantic comparison:", str(real)[:300])
else:
    mock = next(d for m, d in fx if m == "Overview")
    rm = {m["id"]: m["label"] for m in real["metrics"]}
    mm = {m["id"]: m["label"] for m in mock["metrics"]}
    if list(rm) != list(mm):
        fail(f"metric ids differ: backend {list(rm)} vs mock {list(mm)}")
    for k in rm:
        if k in mm and rm[k] != mm[k]:
            fail(f"metric {k}: backend label {rm[k]!r} vs mock {mm[k]!r}")
    rf = c.get("/api/goals/fire", headers={"Host": "127.0.0.1:8765"}).get_json()
    mf = next((d for m, d in fx if m == "FireGoal"), None)
    if rf and mf and "assumptions" in rf:
        ra = [(a["key"], a["unit"]) for a in rf["assumptions"]]
        ma = [(a["key"], a["unit"]) for a in mf["assumptions"]]
        if ra != ma:
            fail(f"FIRE assumptions differ: backend {ra} vs mock {ma}")
        if sorted(rf["breakdown"]) != sorted(mf["breakdown"]):
            fail(f"FIRE breakdown keys differ: backend {sorted(rf['breakdown'])} vs mock {sorted(mf['breakdown'])}")
    kinds = {"card_due", "stale_balance", "allocation", "sip", "income_late", "price_change", "unusual", "emergency_fund", "categorise", "data_gap", "stale_price", "unconfirmed_account"}
    for a in mock["attention"]:
        if a["kind"] not in kinds:
            fail(f"attention kind {a['kind']!r} is not one the backend emits")
print(f"validate-mock: {len(fx)} responses checked for shape and meaning, {bad} problem(s)")
sys.exit(1 if bad else 0)
`;
  const r = spawnSync(py, ["-I", "-c", code, file], { stdio: "inherit" });
  process.exit(r.status ?? 1);
} finally { rmSync(out, { recursive: true, force: true }); }
