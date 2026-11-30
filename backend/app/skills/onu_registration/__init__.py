"""首个拆出的独立能力包：ONU 注册测试（半自动 / 保留人工审批门控）。"""

from __future__ import annotations

from app.skills.contract import InstallMeta, SkillPackage
from app.skills.onu_registration.definition import DEFINITION
from app.skills.onu_registration.evaluator import evaluate, registration_checks
from app.skills.onu_registration.plan import build_plan
from app.skills.registry import register

MUTATION_ACTIONS = frozenset({"delete_ont", "register_ont", "restore_snapshot"})


def _validate_extra(parameters, _device) -> None:
    from app.local_runner.ma5800.actions import _validated_target

    if parameters.get("olt_vendor", "Huawei MA5800-X7") != "Huawei MA5800-X7":
        raise ValueError("Unsupported OLT vendor")
    _validated_target(parameters)


PACKAGE = register(
    SkillPackage(
        definition=DEFINITION,
        meta=InstallMeta(
            slug="onu-registration",
            category="REGISTRATION",
            plugin_code="ONU_REGISTRATION_RUNNER",
            plugin_install_path="plugins/onu-registration-runner/1.0.0",
            standard_title="ONU 注册内部基线",
            standard_source_reference="ONU Registration Skill Specification V1.0",
            standard_description="DRAFT：须经真实实验室 PASS/FAIL/BLOCKED 验证后发布。",
            profile_name="ONU 注册基线标准",
            profile_description="上报发现、注册与注册态核对的内部基线，不含 WAN 下发。",
            template_name="ONU 注册测试模板",
            template_description="注册能力包的单用例模板。",
            preconditions="测试环境与 OLT 可达；ONU 序列号已登记；参数由环境模板与执行前确认提供。",
            tags=("ONU", "REGISTRATION"),
        ),
        build_plan=build_plan,
        validate_extra=_validate_extra,
        evaluator=evaluate,
        extra_parameters=frozenset({"olt_vendor"}),
        automation_mode="HYBRID",
        human_approval_gate=True,
        mutation_actions=MUTATION_ACTIONS,
        summary="上报 → 注册 → 注册态取证 → 恢复；写入动作必须人工确认精确 preview_hash。",
    ),
    aliases=("registration",),
)

__all__ = ["PACKAGE", "DEFINITION", "MUTATION_ACTIONS", "build_plan", "evaluate", "registration_checks"]
