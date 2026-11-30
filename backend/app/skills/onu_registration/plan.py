"""注册测试的 V1 编排。

不含 END_POLICY 交互：现场恢复是默认且唯一的收尾路径，保证恢复任务可被
RESTORE_VERIFY 核销、执行可正常 FINALIZE。人工审批门控只出现在写入类动作
（delete_ont / register_ont / restore_snapshot）上，由主线 Runner 与 Coordinator 实施。
"""

from __future__ import annotations

from typing import Any


def build_plan(_parameters: dict[str, Any]) -> list[dict[str, Any]]:
    def action(ref, code, step, group=None, method="OLT_RENDER"):
        return dict(ref=ref, action=code, step=step, group=group, method=method, wan=None)

    return [
        action("PREFLIGHT", "preflight", "PREFLIGHT"),
        action("AUTOFIND", "discover_onts", "AUTOFIND", "E1_OLT_AUTOFIND"),
        action("SNAPSHOT", "snapshot_ont", "REGISTER"),
        action("FREE_ID", "find_free_ont_id", "REGISTER"),
        action("DELETE_EXISTING", "delete_ont", "REGISTER"),
        action("REGISTER", "register_ont", "REGISTER"),
        action("REGISTER_VERIFY", "snapshot_ont", "REGISTER", "E2_REGISTRATION"),
        action("RESTORE", "restore_snapshot", "FINISH"),
        action("RESTORE_VERIFY", "snapshot_ont", "FINISH"),
    ]
