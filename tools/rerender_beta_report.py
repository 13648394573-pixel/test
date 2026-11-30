"""用平台正式链路重出 Beta 恢复闭环轮中文报告并归档。

产物写入 reports/rerender-<date>/，数据库使用 lab-staging.db 的副本；
不改动 9 月发布包、sha256-manifest.csv 与现场预置库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import date
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "app-src" / "backend"
sys.path.insert(0, str(BACKEND))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.reports.repository import ReportRepository  # noqa: E402
from app.reports.service import ReportService  # noqa: E402
from app.reports.storage import ReportStorage  # noqa: E402

RUN_ID = "b179fb82-f1bc-488a-ab2a-5bcdfc62b309"  # 08-08 恢复闭环轮
SOURCE_DB = BACKEND / "data" / "lab-staging.db"
EVIDENCE_ROOT = ROOT / "evidence"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--customer-code", default=None)
    parser.add_argument("--title", default="V1 Beta 恢复闭环验证报告")
    args = parser.parse_args()

    if not SOURCE_DB.is_file():
        raise SystemExit(f"missing staging db: {SOURCE_DB}")

    stamp = date.today().isoformat()
    out_root = ROOT / "reports" / f"rerender-{stamp}"
    out_root.mkdir(parents=True, exist_ok=True)
    work_db = BACKEND / "data" / f"rerender-{stamp}.db"
    # 复用演练库以保证报告编号递增、历史产物可追溯；现场预置库始终保持只读
    if not work_db.exists():
        shutil.copy2(SOURCE_DB, work_db)

    engine = create_engine(f"sqlite:///{work_db.as_posix()}")
    session = sessionmaker(bind=engine)()
    try:
        service = ReportService(
            ReportRepository(session),
            ReportStorage(out_root, EVIDENCE_ROOT),
        )
        report = service.generate_report(
            RUN_ID, args.title, "formal", args.customer_code
        )
        report_id = report.id
        archive = service.create_archive(report_id)
        # repository commit 会让 ORM 属性过期，session 关闭前取出所需标量
        report_meta = {
            "report_no": report.report_no,
            "html_storage_path": report.html_storage_path,
            "html_sha256": report.html_sha256,
            "html_file_size": report.html_file_size,
        }
        archive_meta = {
            "archive_no": archive.archive_no,
            "archive_storage_path": archive.archive_storage_path,
            "archive_sha256": archive.archive_sha256,
            "archive_file_size": archive.archive_file_size,
        }
    finally:
        session.close()
        engine.dispose()

    html_path = out_root / report_meta["html_storage_path"]
    zip_path = out_root / archive_meta["archive_storage_path"]
    html = html_path.read_text(encoding="utf-8")
    checks: dict[str, object] = {
        "html_exists": html_path.is_file(),
        "utf8_chinese_header": "测试结果" in html and '<meta charset="utf-8">' in html,
        "inline_screenshots": html.count("data:image/png;base64,"),
        "html_sha256_matches": sha256(html_path) == report_meta["html_sha256"],
        "zip_sha256_matches": sha256(zip_path) == archive_meta["archive_sha256"],
    }
    with ZipFile(zip_path) as package:
        names = set(package.namelist())
        manifest = json.loads(package.read("manifest.json"))
        checks["zip_has_report_and_manifest"] = {
            "report.html", "manifest.json"
        } <= names
        checks["manifest_paths_aligned"] = all(
            item["path"] in names for item in manifest["files"]
        )
        checks["zip_report_matches_html"] = (
            hashlib.sha256(package.read("report.html")).hexdigest()
            == report_meta["html_sha256"]
        )
        checks["zip_evidence_count"] = len(
            [n for n in names if n.startswith("evidence/")]
        )

    ok = all((
        checks["html_exists"],
        checks["utf8_chinese_header"],
        checks["inline_screenshots"] >= 1,
        checks["html_sha256_matches"],
        checks["zip_sha256_matches"],
        checks["zip_has_report_and_manifest"],
        checks["manifest_paths_aligned"],
        checks["zip_report_matches_html"],
    ))
    print(json.dumps({
        "report_no": report_meta["report_no"],
        "archive_no": archive_meta["archive_no"],
        "html": str(html_path),
        "zip": str(zip_path),
        "html_bytes": report_meta["html_file_size"],
        "zip_bytes": archive_meta["archive_file_size"],
        "checks": checks,
    }, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
