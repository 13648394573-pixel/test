"""Generate sample reports (formal/internal) from v1_beta_round1.db
using the new renderer, with real evidence screenshots inlined.
Standalone: no app dependencies required."""
import base64
import hashlib
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent / "app-src" / "backend"
sys.path.insert(0, str(REPO))
from app.reports.renderer import render_report_html  # noqa: E402

DB = "databases/v1_beta_round1.db"
EVIDENCE_ROOT = Path("evidence")
RUN_ID = "b179fb82-f1bc-488a-ab2a-5bcdfc62b309"  # final recovery run, all PASS
CUSTOMER_CODE = "CUST-SAMPLE-001"


def load_evidence(entry: sqlite3.Row) -> dict:
    item = {
        "original_name": entry["original_name"],
        "category": entry["category"],
        "sha256": entry["sha256"],
    }
    path = EVIDENCE_ROOT / entry["storage_path"]
    if not path.is_file():
        return item
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != entry["sha256"]:
        return item
    if entry["media_type"].startswith("image/"):
        payload = base64.b64encode(path.read_bytes()).decode("ascii")
        item["data_uri"] = f"data:{entry['media_type']};base64,{payload}"
    return item


con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
run = con.execute("select * from test_runs where id=?", (RUN_ID,)).fetchone()
project = con.execute(
    "select * from test_projects where id=?", (run["project_id"],)
).fetchone()
device = con.execute(
    "select * from devices where id=?", (run["device_source_id"],)
).fetchone()
results = con.execute(
    "select * from run_results where run_id=?", (RUN_ID,)
).fetchall()
cases = {r["id"]: r for r in con.execute("select * from test_cases")}
env = con.execute(
    "select * from run_environment_snapshots where test_run_id=?", (RUN_ID,)
).fetchone()
profile = params = None
if env:
    profile = con.execute(
        "select * from environment_profiles where id=?",
        (env["environment_profile_source_id"],),
    ).fetchone()
    params = con.execute(
        "select section, param_key, param_value from environment_parameters"
        " where profile_id=? order by display_order",
        (env["environment_profile_source_id"],),
    ).fetchall()
defect = con.execute(
    "select * from defects where defect_code='DEF-000001'"
).fetchone()
regressions = con.execute(
    "select result, notes, executed_at from regressions where defect_id=?",
    (defect["id"],),
).fetchall() if defect else []
defect_evidences = [
    load_evidence(e)
    for e in con.execute(
        "select * from evidences where defect_id=?", (defect["id"],)
    )
] if defect else []

results_out = []
counts = {"PASS": 0, "FAIL": 0, "BLOCKED": 0}
for r in results:
    case = cases.get(r["case_source_id"])
    counts[r["result"]] = counts.get(r["result"], 0) + 1
    evidences = [
        load_evidence(e)
        for e in con.execute(
            "select * from evidences where run_result_id=?", (r["id"],)
        )
    ]
    results_out.append(
        {
            "id": r["id"],
            "case_snapshot": {
                "case_code": case["case_code"],
                "title": case["title"],
                "priority": case["priority"],
                "category": case["category"],
                "description": case["description"],
            },
            "result": r["result"],
            "actual_result": r["actual_result"],
            "blocked_reason": r["blocked_reason"],
            "executed_at": r["executed_at"],
            "locked_at": r["locked_at"],
            "evidences": evidences,
        }
    )

snapshot = {
    "snapshot_version": 1,
    "report_no": "RPT-SAMPLE-001",
    "report_version": 1,
    "report_title": "V1 Beta DUT Recovery Closed-Loop Validation Report",
    "generated_at": "2026-10-29T17:20:00",
    "customer_code": CUSTOMER_CODE,
    "project": dict(project),
    "run": {"id": RUN_ID, "status": run["status"]},
    "device_snapshot": dict(device),
    "environment_snapshot": {
        "snapshot_version": env["snapshot_version"] if env else None,
        "profile_snapshot": {"profile_name": profile["name"]} if profile else {},
        "parameters_snapshot": [dict(p) for p in (params or [])],
    },
    "summary": {
        "total": len(results_out),
        "pass": counts["PASS"],
        "fail": counts["FAIL"],
        "blocked": counts["BLOCKED"],
        "defects": 1 if defect else 0,
    },
    "results": results_out,
    "defects": [
        {
            "defect_code": defect["defect_code"],
            "title": defect["title"],
            "severity": defect["severity"],
            "status": defect["status"],
            "description": defect["description"],
            "resolution_notes": defect["resolution_notes"],
            "created_at": defect["created_at"],
            "resolved_at": defect["resolved_at"],
            "closed_at": defect["closed_at"],
            "evidences": defect_evidences,
            "regressions": [dict(g) for g in regressions],
        }
    ] if defect else [],
}

out_dir = Path("reports-preview")
out_dir.mkdir(exist_ok=True)
(out_dir / "sample-formal.html").write_text(
    render_report_html(snapshot, mode="formal"), encoding="utf-8"
)
(out_dir / "sample-internal.html").write_text(
    render_report_html(snapshot, mode="internal"), encoding="utf-8"
)
print("generated:", out_dir / "sample-formal.html", out_dir / "sample-internal.html")
