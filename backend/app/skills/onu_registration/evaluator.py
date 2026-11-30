"""注册测试判定扩展点。

PASS/FAIL/BLOCKED 的最终裁决仍由主线统一引擎（标准规则 + 证据完整性）给出，
能力包不得自行放宽；这里只提供注册事实的可读摘要，供报告与界面消费。
"""

from __future__ import annotations

from typing import Any, Mapping

FACT_KEYS = ("olt.autofind.matched", "olt.registration.ready")


def registration_checks(facts: Mapping[str, Any]) -> dict[str, bool]:
    return {
        "autofind_matched": facts.get("olt.autofind.matched") is True,
        "registration_ready": facts.get("olt.registration.ready") is True,
        "facts_present": all(key in facts for key in FACT_KEYS),
    }


def evaluate(facts, rules, evidence_rules, evidence, *, blocked: bool = False):
    from app.skill_execution.evaluator import evaluate as platform_evaluate

    return platform_evaluate(facts, rules, evidence_rules, evidence, blocked=blocked)
