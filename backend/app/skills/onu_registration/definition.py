"""注册测试能力包定义：只做「上报发现 → 注册 → 注册态取证 → 恢复」。

从 ``ONU_REGISTRATION_DUAL_WAN_CONNECTIVITY`` 拆出；不含 WAN 下发与联网判定，
因此 IPoE/PPPoE 相关参数、VLAN、Ping 目标一概不引入。
ONU Web / PPPoE 引用仅为沿用平台统一的 ``resolve_runtime_binding`` 契约而声明，
注册能力包不会使用这些通道。
"""

from __future__ import annotations

from app.skill_catalog.definitions import (
    ActionDefinition,
    CatalogDefinition,
    EvidenceDefinition,
    ParameterDefinition,
    RequirementDefinition,
    StepDefinition,
)


DEFINITION = CatalogDefinition(
    skill_code="ONU_REGISTRATION",
    version="1.0.0",
    status="DRAFT",
    name="ONU 注册测试",
    objective="验证目标 ONU 能被 OLT 自动发现并完成注册，注册状态满足 online/match 基线。",
    description="独立能力包：只验证上报与注册，不下发 WAN、不做联网测试；结束后恢复现场配置。",
    standard_code="UNPON_ONU_REGISTRATION",
    standard_version="1.0.0",
    standard_profile_code="UNPON_REGISTRATION_BASELINE",
    test_case_code="ONU-REG-001",
    template_code="ONU-REG-TEMPLATE",
    supported_olts=("Huawei MA5800-X7",),
    parameters=(
        ParameterDefinition("olt_target_ref", "OLT 目标引用", "STRING", "ENVIRONMENT", True, None, {}),
        ParameterDefinition("olt_access_ref", "OLT 访问引用", "STRING", "ENVIRONMENT", True, None, {}, True),
        ParameterDefinition("onu_web_target_ref", "ONU Web 目标引用", "STRING", "ENVIRONMENT", True, None, {}),
        ParameterDefinition("onu_web_access_ref", "ONU Web 访问引用", "STRING", "ENVIRONMENT", True, None, {}, True),
        ParameterDefinition("pppoe_access_ref", "PPPoE 接入引用", "STRING", "ENVIRONMENT", True, None, {}, True),
        ParameterDefinition("onu_serial_number", "ONU 序列号", "STRING", "DEVICE", True, None, {}),
        ParameterDefinition("frame", "机框", "INTEGER", "ENVIRONMENT", True, None, {"minimum": 0}),
        ParameterDefinition("slot", "槽位", "INTEGER", "ENVIRONMENT", True, None, {"minimum": 0}),
        ParameterDefinition("pon_port", "PON 端口", "INTEGER", "ENVIRONMENT", True, None, {"minimum": 0}),
        ParameterDefinition("ont_id", "ONT ID", "INTEGER", "RUN", True, None, {"minimum": 0}),
        ParameterDefinition("line_profile_id", "线路模板 ID", "INTEGER", "ENVIRONMENT", True, None, {"minimum": 0}),
        ParameterDefinition("service_profile_id", "业务模板 ID", "INTEGER", "ENVIRONMENT", True, None, {"minimum": 0}),
        ParameterDefinition("execution_mode", "执行模式", "ENUM", "RUN", True, "REGISTRATION_ONLY",
                            {"choices": ["REGISTRATION_ONLY"]}),
    ),
    steps=(
        StepDefinition("PREFLIGHT", "执行前检查", "检查本机、OLT 与注册参数。", "所有必要条件满足。", "HYBRID"),
        StepDefinition("AUTOFIND", "确认 ONU 上报", "读取 OLT 自动发现结果并保存截图。", "目标 ONU 信息可识别。",
                       "RUNNER", ("E1_OLT_AUTOFIND",)),
        StepDefinition("REGISTER", "注册 ONU", "经人工确认后注册或替换现有注册，并核对注册态。",
                       "ONU online/match 且模板与序列号一致。", "HYBRID", ("E2_REGISTRATION",)),
        StepDefinition("FINISH", "恢复与核对", "恢复现场配置并核对与执行前快照一致。", "恢复已验证。", "HYBRID"),
    ),
    requirements=(
        RequirementDefinition("ONU_REPORTED", "ONU 正常上报", "OLT 自动发现列表中可匹配目标 FSP 与序列号。",
                              "olt.autofind.matched"),
        RequirementDefinition("ONU_REGISTERED", "ONU 注册成功", "online/match 且 FSP、ONT ID、线路与业务模板均匹配。",
                              "olt.registration.ready"),
    ),
    evidence=(
        EvidenceDefinition("E1_OLT_AUTOFIND", "OLT 上报 ONU 信息", "保存目标 ONU 自动发现信息截图。",
                           "REDACT", ("OLT_RENDER",)),
        EvidenceDefinition("E2_REGISTRATION", "ONU 注册成功", "保存 ONU 注册和在线状态截图。",
                           "REDACT", ("OLT_RENDER",)),
    ),
    actions=(
        ActionDefinition("preflight", "PREFLIGHT", "PREFLIGHT", 30, True, "NONE"),
        ActionDefinition("discover_onts", "VERIFY", "AUTOFIND", 60, True, "NONE",
                         ("olt.autofind.matched",)),
        ActionDefinition("snapshot_ont", "SNAPSHOT", "REGISTER", 90, True, "RESTORE"),
        ActionDefinition("find_free_ont_id", "PREFLIGHT", "REGISTER", 60, True, "NONE"),
        ActionDefinition("delete_ont", "EXECUTE", "REGISTER", 120, False, "RESTORE_VERIFY"),
        ActionDefinition("register_ont", "EXECUTE", "REGISTER", 120, False, "RESTORE_VERIFY"),
        ActionDefinition("restore_snapshot", "RESTORE", "FINISH", 180, False, "RESTORE_VERIFY"),
        ActionDefinition("verify_restore", "RESTORE_VERIFY", "FINISH", 90, True, "NONE"),
    ),
)
