"""TestWorkbench 可插拔测试能力包（同仓库形态）。

导入本包即完成内置能力包注册。新增一个测试类型（如产测、WAN 配置下发）的成本：

1. ``app/skills/<name>/definition.py`` 声明 ``CatalogDefinition``（参数/步骤/判定/证据/动作）；
2. ``plan.py`` 提供 ``build_plan(parameters)``，写入类动作必须留在计划里由主线门控；
3. ``evaluator.py`` 提供 ``evaluate(...)``，默认复用主线标准+证据引擎，不得放宽 PASS；
4. ``__init__.py`` 组装 ``SkillPackage`` 并 ``register(...)``；
5. 在本文件增加一行导入即可。无需修改 skill_catalog / skill_execution / 前端。

安装：``POST /api/skills/catalog/{skill_code|slug}/install-draft``
发现：``GET  /api/skills/catalog/packages``

自动化程度固定为 HYBRID：写入动作须人工确认精确 preview_hash，
恢复须验证，带 runtime_binding 的执行完成还须人工 LOCK；平台不提供无人值守写入。
"""

from app.skills import registry
from app.skills import dual_wan  # noqa: F401  (side-effect registration)
from app.skills import onu_registration  # noqa: F401  (side-effect registration)
from app.skills import production_test  # 资料层：Profile + 比对引擎，暂未注册 SkillPackage

__all__ = ["registry", "dual_wan", "onu_registration", "production_test"]
