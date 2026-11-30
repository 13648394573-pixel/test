"""产测测试能力包 —— 资料层（Profile + 回读比对引擎）。

来源：瑞昱 / 海思 / MTK 三套产测指令。三套写的其实是同一批产测标识，
差异只在命令族、取值格式与生效流程，因此收敛为
「一个产测能力包 + 三个 VendorProfile」，而不是三个互不相干的包。

**当前状态：尚未注册为可执行 ``SkillPackage``，不产生可运行闭环。**
刻意如此，因为以下三项未确认，注册一个跑不动的包只会制造假闭环：

1. 设备通道：现有 ``local_runner`` 只有 OLT SSH / ONU Web / PC Probe，
   **没有 ONU 本地 shell（telnet/SSH）通道**，而三套产测全在 ONU 本地执行；
2. 期望值来源：资料里的 SN/MAC/SSID/客户代码都是单台样机示例，
   工单（MES / 首件 / .xls）的结构与字段映射未定义；
3. 瑞昱回读：资料只给了写入命令，没有逐字段回读命令与返回值，
   引擎已把这部分标为 UNVERIFIED 并阻断 PASS。

可以先离线验证的部分已全部落地并可运行：
    ``build_write_plan`` / ``parse_readback`` / ``compare``
以及 ``SOURCE_ISSUES``（13 条资料疑点，含 7 条 HIGH）。

确认上述三项后，本包补齐 ``definition.py`` / ``plan.py`` / ``evaluator.py``
并 ``register(...)`` 即可接入主线，主线与前端不需要改动。

自动化程度沿用用户拍板的 HYBRID：写入命令全部带审批标记，
敏感值由凭据系统注入，依赖人眼人耳的功能项保持 OPERATOR_CONFIRM。
"""

from app.skills.production_test import engine, fields, profiles
from app.skills.production_test.engine import (
    ComparisonReport,
    WritePlan,
    build_write_plan,
    compare,
    parse_readback,
    required_fields,
)
from app.skills.production_test.profiles import (
    HISILICON,
    MTK,
    REALTEK,
    SOURCE_ISSUES,
    VendorProfile,
    get_profile,
    list_profiles,
)

__all__ = [
    "HISILICON", "MTK", "REALTEK", "SOURCE_ISSUES",
    "ComparisonReport", "VendorProfile", "WritePlan",
    "build_write_plan", "compare", "engine", "fields", "get_profile",
    "list_profiles", "parse_readback", "profiles", "required_fields",
]
