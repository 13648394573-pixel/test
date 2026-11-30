"""兼容能力包：原始「注册 + 双 WAN」大 Skill。

定义仍保存在 ``app.skill_catalog.onu_registration_dual_wan.CATALOG``，
由本包包装成注册表条目，使旧端点、旧 skill_code 与 884 个既有测试完全不变。
"""

from __future__ import annotations

import re

from app.skill_catalog.onu_registration_dual_wan import CATALOG
from app.skills.contract import InstallMeta, SkillPackage
from app.skills.dual_wan.plan import build_plan, build_service_port_plan
from app.skills.registry import register

MUTATION_ACTIONS = frozenset({
    "delete_ont", "register_ont", "provision_ipoe", "provision_pppoe",
    "remove_test_services", "restore_snapshot",
})


def _validate_extra(parameters, _device) -> None:
    """原 service._validate_parameters 中双 WAN 专属的三项约束。"""
    from app.local_runner.ma5800.actions import _validated_target, _wan_indexes

    if parameters.get("olt_vendor", "Huawei MA5800-X7") != "Huawei MA5800-X7":
        raise ValueError("Unsupported OLT vendor")
    if parameters["evaluation_policy"] != "STRICT_PER_WAN":
        raise ValueError("Simplified policy has no approved customer standard")
    _validated_target(parameters)
    try:
        _wan_indexes(parameters)
    except Exception as error:
        raise ValueError("Invalid WAN indexes") from error
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", parameters["ping_target"]):
        raise ValueError("Invalid Ping target")


PACKAGE = register(
    SkillPackage(
        definition=CATALOG,
        meta=InstallMeta(
            slug="onu-registration-dual-wan",
            category="WAN",
            plugin_code="ONU_LOCAL_RUNNER",
            plugin_install_path="plugins/onu-local-runner/1.0.0",
            standard_title="ONU 注册与双 WAN 联网内部基线",
            standard_source_reference="ONU Test Skill Specification V1.0",
            standard_description="DRAFT：须经真实实验室 PASS/FAIL/BLOCKED 验证后发布。",
            profile_name="ONU 双 WAN 基线标准",
            profile_description="可由后续客户、国家和地区标准扩展的内部基线。",
            template_name="ONU 注册与双 WAN 验证模板",
            template_description="首个真实 ONU Skill 的单用例模板。",
            preconditions="测试环境、OLT 和 ONU 可达；参数由环境模板与执行前确认提供。",
            tags=("ONU", "WAN", "REGISTRATION"),
        ),
        build_plan=build_plan,
        build_service_port_plan=build_service_port_plan,
        validate_extra=_validate_extra,
        extra_parameters=frozenset({"ipoe_ip_index", "pppoe_ip_index", "olt_vendor"}),
        automation_mode="HYBRID",
        human_approval_gate=True,
        mutation_actions=MUTATION_ACTIONS,
        summary="注册与 IPoE/PPPoE 双 WAN 联网的合并基线；后续按能力包逐项拆分。",
    )
)

__all__ = ["PACKAGE", "MUTATION_ACTIONS", "build_plan", "build_service_port_plan"]
