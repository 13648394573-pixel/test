"""原始大 Skill（注册 + 双 WAN）的编排，迁移自 skill_execution/coordinator.py。

保留为独立能力包后，coordinator 只保留同名兼容转发，不再拥有任何测试类型的编排细节。
"""

from __future__ import annotations

from typing import Any


def build_plan(parameters: dict[str, Any]) -> list[dict[str, Any]]:
    def action(ref, code, step, group=None, method="OLT_RENDER", wan=None):
        return dict(ref=ref, action=code, step=step, group=group, method=method, wan=wan)

    def interaction(ref, choices, step):
        return dict(ref=ref, interaction=choices, step=step)

    plan = [action("PREFLIGHT", "preflight", "PREFLIGHT"),
        action("AUTOFIND", "discover_onts", "AUTOFIND", "E1_OLT_AUTOFIND"),
        action("SNAPSHOT", "snapshot_ont", "REGISTER"),
        action("FREE_ID", "find_free_ont_id", "REGISTER"),
        action("DELETE_EXISTING", "delete_ont", "REGISTER"),
        action("REGISTER", "register_ont", "REGISTER"),
        action("REGISTER_VERIFY", "snapshot_ont", "REGISTER", "E2_REGISTRATION"),
        action("PROVISION_IPOE", "provision_ipoe", "IPOE_ADDRESS")]
    concurrent = parameters.get("execution_mode") == "CONCURRENT_DUAL_WAN"
    if concurrent:
        plan.append(action("PROVISION_PPPOE", "provision_pppoe", "PPPOE_ADDRESS"))
    for wan, address_group, ping_group in [("IPOE", "E3_IPOE_ADDRESS", "E4_IPOE_PING"),
                                          ("PPPOE", "E5_PPPOE_ADDRESS", "E6_PPPOE_PING")]:
        if wan == "PPPOE" and not concurrent:
            plan += [action("REMOVE_IPOE_SERVICES", "remove_test_services", "PPPOE_ADDRESS"),
                interaction("ISOLATE_IPOE", ["IPOE_DISABLED", "UNABLE", "CANCEL"], "PPPOE_ADDRESS"),
                action("PROVISION_PPPOE", "provision_pppoe", "PPPOE_ADDRESS")]
        if concurrent:
            plan.append(interaction(f"SWITCH_{wan}", [f"{wan}_ACTIVE", "UNABLE", "CANCEL"], f"{wan}_PING"))
        plan += [action(f"{wan}_ADDRESS_OLT", "read_wan_info", f"{wan}_ADDRESS", address_group, wan=wan),
                 action(f"{wan}_ADDRESS_WEB", "capture_onu_wan", f"{wan}_ADDRESS", address_group, "ONU_WEB", wan),
                 action(f"{wan}_PING_ONU", "run_onu_ping", f"{wan}_PING", ping_group, "ONU_WEB", wan),
                 action(f"{wan}_PING_PC", "pc_connectivity_probe", f"{wan}_PING", ping_group, "PC_PROBE", wan)]
    return plan + [interaction("END_POLICY", ["RESTORE", "KEEP", "CANCEL"], "FINISH"),
                   action("RESTORE", "restore_snapshot", "FINISH"),
                   action("RESTORE_VERIFY", "snapshot_ont", "FINISH")]


def build_service_port_plan(parameters: dict[str, Any], profile: Any) -> dict[str, Any]:
    """V2 保留注册编排仍是主线的历史能力，延迟导入以避开包初始化环。"""
    from app.skill_catalog.onu_registration_dual_wan import (
        build_service_port_plan as legacy_builder,
    )

    return legacy_builder(parameters, profile)
