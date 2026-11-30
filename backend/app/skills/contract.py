"""可插拔测试能力包契约。

主线平台只依赖 ``SkillPackage`` 与 ``registry``：安装、参数校验、编排快照、
判定扩展点全部由能力包自带。能力包不拥有审批门控——门控属于主线
（``MA5800Actions._guarded_mutation`` + ``OperatorInteraction`` + LOCK），
因此任何包含写入类动作的能力包都必须声明 ``human_approval_gate=True``。

新增一个测试类型的成本 = 新增一个包 + 注册，不改动 skill_catalog / skill_execution。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any, Callable

from app.skill_catalog.definitions import CatalogDefinition


@dataclass(frozen=True)
class InstallMeta:
    """安装期元信息：把原本散落在 service.py 里的中文标题/标签/插件身份收拢到包内。"""

    slug: str
    category: str
    plugin_code: str
    plugin_install_path: str
    standard_title: str
    standard_source_reference: str
    standard_description: str
    profile_name: str
    profile_description: str
    template_name: str
    template_description: str
    preconditions: str
    tags: tuple[str, ...] = ()
    test_case_device_type: str = "ONU"
    test_case_priority: str = "P1"
    adapter_selector: dict[str, str] = field(
        default_factory=lambda: {"olt_vendor": "Huawei", "olt_model": "MA5800-X7"}
    )


@dataclass(frozen=True)
class SkillPackage:
    """一个可独立安装、独立编排、独立判定的测试能力包。"""

    definition: CatalogDefinition
    meta: InstallMeta
    build_plan: Callable[[dict[str, Any]], list[dict[str, Any]]]
    build_service_port_plan: Callable[[dict[str, Any], Any], dict[str, Any]] | None = None
    validate_extra: Callable[[dict[str, Any], Any], None] | None = None
    evaluator: Callable[..., Any] | None = None
    extra_parameters: frozenset[str] = frozenset()
    automation_mode: str = "HYBRID"
    human_approval_gate: bool = True
    mutation_actions: frozenset[str] = frozenset()
    summary: str = ""

    def __post_init__(self) -> None:
        if self.mutation_actions and not self.human_approval_gate:
            raise ValueError("Mutation actions require a human approval gate")
        if self.automation_mode not in {"HYBRID", "MANUAL", "UNATTENDED"}:
            raise ValueError("Unsupported automation mode")

    @property
    def skill_code(self) -> str:
        return self.definition.skill_code

    @property
    def version(self) -> str:
        return self.definition.version

    def definition_hash(self) -> str:
        return definition_hash(self.definition)

    def plan_snapshot(self, parameters: dict[str, Any], frozen_profile: Any = None) -> dict[str, Any]:
        """只有声明了 service-port 编排的包才会产出 version=2 计划。"""
        if frozen_profile is not None and self.build_service_port_plan is not None:
            return self.build_service_port_plan(parameters, frozen_profile)
        return {"version": 1, "steps": self.build_plan(parameters)}

    def validate_parameters(self, parameters: dict[str, Any], device: Any, credential_available) -> None:
        """通用参数校验；包特有约束通过 ``validate_extra`` 追加。"""
        allowed = {item.key for item in self.definition.parameters} | set(self.extra_parameters)
        if set(parameters) - allowed:
            raise ValueError("Unknown or unsafe execution parameter")
        for definition in self.definition.parameters:
            value = parameters.get(definition.key)
            if definition.required and (value is None or value == ""):
                raise ValueError("Required execution parameter missing")
            if definition.data_type == "INTEGER":
                if isinstance(value, str) and value.isascii() and value.isdigit():
                    value = parameters[definition.key] = int(value)
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError("Integer parameter required")
                if (value < definition.constraints.get("minimum", 0)
                        or value > definition.constraints.get("maximum", 4095)):
                    raise ValueError("Integer parameter out of range")
            elif definition.data_type == "ENUM" and value not in definition.constraints["choices"]:
                raise ValueError("Unsupported enum value")
            elif definition.data_type == "STRING" and not isinstance(value, str):
                raise ValueError("String parameter required")
            if definition.sensitive:
                if not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", value):
                    raise ValueError("Credential reference required, never plaintext")
                if not credential_available(value):
                    raise ValueError("Credential reference unavailable")
        if "onu_serial_number" in parameters:
            if str(parameters["onu_serial_number"]).upper() != device.serial_number.upper():
                raise ValueError("Device and execution serial do not match")
        if self.validate_extra is not None:
            self.validate_extra(parameters, device)

    def evaluate_result(self, facts, rules, evidence_rules, evidence, *, blocked: bool = False):
        """默认复用主线统一判定引擎；包可覆盖，但不得放宽 PASS 条件。"""
        from app.skill_execution.evaluator import evaluate as platform_evaluate

        evaluator = self.evaluator or platform_evaluate
        return evaluator(facts, rules, evidence_rules, evidence, blocked=blocked)

    def describe(self) -> dict[str, Any]:
        definition = self.definition
        return {
            "skill_code": definition.skill_code,
            "slug": self.meta.slug,
            "name": definition.name,
            "version": definition.version,
            "status": definition.status,
            "category": self.meta.category,
            "definition_hash": self.definition_hash(),
            "automation_mode": self.automation_mode,
            "human_approval_gate": self.human_approval_gate,
            "plugin_code": self.meta.plugin_code,
            "steps": tuple(item.code for item in definition.steps),
            "evidence_codes": tuple(item.code for item in definition.evidence),
            "mutation_actions": tuple(sorted(self.mutation_actions)),
            "summary": self.summary,
        }


def definition_hash(definition: CatalogDefinition) -> str:
    """定义哈希只覆盖 CatalogDefinition；安装元信息变化不会误判为定义漂移。"""
    payload = json.dumps(
        definition.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
