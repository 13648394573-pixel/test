#!/usr/bin/env python3
"""Seed additional test cases into a Test Workbench SQLite database.

Reads backend/seeds/round2_cases.json and inserts TestCase + CaseStep rows,
skipping case codes that already exist. Bound to device_type (ONU), never
to a concrete model, so cases survive DUT swaps.

Usage:
    python tools/seed_test_cases.py <path-to-workbench.db> [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent / "app-src" / "backend"
sys.path.insert(0, str(REPO))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db.base import Base  # noqa: E402
from app.models.test_case import CaseStep, TestCase  # noqa: E402


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("database", help="path to the workbench .db file")
    parser.add_argument(
        "--dry-run", action="store_true", help="show what would be inserted"
    )
    args = parser.parse_args()

    db_path = Path(args.database)
    if not db_path.is_file():
        print(f"database not found: {db_path}")
        return 1

    seed_path = REPO / "seeds" / "round2_cases.json"
    payload = json.loads(seed_path.read_text(encoding="utf-8"))

    engine = __import__("sqlalchemy").create_engine(
        f"sqlite:///{db_path}"
    )
    with Session(engine) as session:
        existing = {
            code
            for (code,) in session.execute(select(TestCase.case_code))
        }
        inserted = 0
        for item in payload["cases"]:
            code = item["case_code"]
            if code in existing:
                print(f"skip (exists): {code}")
                continue
            case = TestCase(
                case_code=code,
                title=item["title"],
                device_type=item.get("device_type"),
                category=item["category"],
                priority=item.get("priority", "P2"),
                preconditions=item.get("preconditions"),
                description=item.get("description"),
                enabled=True,
                created_at=utc_now(),
                updated_at=utc_now(),
            )
            steps = []
            for number, step in enumerate(item["steps"], start=1):
                steps.append(
                    CaseStep(
                        step_number=number,
                        action=step["action"],
                        expected_result=step["expected_result"],
                        created_at=utc_now(),
                        updated_at=utc_now(),
                    )
                )
            case.steps = steps
            print(
                f"{'[dry-run] would insert' if args.dry_run else 'inserting'}: "
                f"{code} ({len(steps)} steps)"
            )
            if not args.dry_run:
                session.add(case)
            inserted += 1
        if not args.dry_run:
            session.commit()
        print(f"done, {inserted} case(s) processed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
