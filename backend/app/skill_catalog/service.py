"""按能力包安装测试技能。

所有内容均来自 ``app.skills`` 注册表解析出的 ``SkillPackage``，本模块不再引用
任何单件 CATALOG。旧入口 ``install_onu_registration_dual_wan_draft()`` 保留为
默认包的薄封装，既有 API 与测试不受影响。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.models.runner_registry import RunnerAction, RunnerPlugin, SkillRunnerBinding
from app.models.test_case import CaseStep, TestCase
from app.models.test_intelligence import (
    SkillCase,
    SkillEvidenceRule,
    SkillExecutionRule,
    SkillParameter,
    SkillStandardBinding,
    SkillStep,
    Template,
    TemplateCase,
    TestSkill,
)
from app.models.test_standard import (
    StandardProfile,
    StandardProfileItem,
    StandardRequirement,
    TestStandard,
)
from app.skills import registry
from app.skills.contract import SkillPackage
from app.skill_catalog.repository import SkillCatalogRepository


class CatalogVersionConflictError(Exception):
    pass


class SkillCatalogNotFoundError(Exception):
    pass


@dataclass(frozen=True)
class CatalogInstallResult:
    skill_id: str
    created: bool
    definition_hash: str
    evidence_codes: tuple[str, ...]


def catalog_definition_hash() -> str:
    """兼容函数：原始大 Skill 的定义哈希。"""
    return registry.default_package().definition_hash()


def package_definition_hash(target: str | SkillPackage | None) -> str:
    return _resolve_package(target, registry.default_package()).definition_hash()


def _resolve_package(
    target: str | SkillPackage | None, fallback: SkillPackage
) -> SkillPackage:
    if isinstance(target, SkillPackage):
        return target
    if target is None:
        return fallback
    return registry.get(target)


class SkillCatalogService:
    HASH_TAG_PREFIX = "definition-sha256:"

    def __init__(self, repository: SkillCatalogRepository, package: SkillPackage | None = None):
        self.repository = repository
        self.package = package or registry.default_package()

    def install_draft(self, target: str | SkillPackage | None = None) -> CatalogInstallResult:
        """安装任意已注册能力包；重复安装按定义哈希做幂等与冲突检测。"""
        package = _resolve_package(target, self.package)
        definition = package.definition
        definition_hash = package.definition_hash()
        expected_tag = f"{self.HASH_TAG_PREFIX}{definition_hash}"
        existing = self.repository.find_skill(definition.skill_code, definition.version)
        if existing is not None:
            if expected_tag not in existing.tags:
                raise CatalogVersionConflictError(
                    "Catalog version exists with a different definition"
                )
            return self._install_result(existing, False, package)

        try:
            test_case = self._create_test_case(package)
            standard, requirements = self._create_standard(package)
            profile = StandardProfile(
                profile_code=definition.standard_profile_code,
                version=1,
                name=package.meta.profile_name,
                description=package.meta.profile_description,
                merge_policy="ALL_MANDATORY_MUST_PASS",
                status="DRAFT",
            )
            profile.items.append(
                StandardProfileItem(standard=standard, required=True, display_order=1)
            )
            template = Template(
                template_code=definition.template_code,
                version=1,
                name=package.meta.template_name,
                description=package.meta.template_description,
                status="DRAFT",
            )
            template.cases.append(
                TemplateCase(test_case=test_case, display_order=1, required=True)
            )
            skill = self._create_skill(package, expected_tag, test_case)
            plugin = self._create_plugin(package, definition_hash)
            self.repository.add(profile)
            self.repository.add(template)
            self.repository.add(skill)
            self.repository.add(plugin)
            self.repository.flush()
            self._bind_standard(package, skill, requirements)
            self._bind_actions(package, skill, plugin)
            self.repository.commit()
        except Exception:
            self.repository.rollback()
            raise
        return self._install_result(skill, True, package)

    def install_onu_registration_dual_wan_draft(self) -> CatalogInstallResult:
        """旧端点兼容入口。"""
        return self.install_draft(registry.default_package())

    def list(self) -> list[dict[str, Any]]:
        return [self._summary(skill) for skill in self.repository.list_skills()]

    def list_packages(self) -> list[dict[str, Any]]:
        return [package.describe() for package in registry.list_packages()]

    def get(self, skill_id: str) -> dict[str, Any]:
        skill = self.repository.get_skill(skill_id)
        if skill is None:
            raise SkillCatalogNotFoundError(skill_id)
        definition_hash = self._stored_hash(skill)
        package = registry.try_get(skill.skill_code, self.package)
        standards = {
            binding.requirement.standard for binding in skill.standard_bindings
        }
        standard = next(iter(standards), None)
        profile = self.repository.get_profile(package.definition.standard_profile_code)
        actions = [
            {
                "action_code": binding.runner_action.action_code,
                "phase": binding.phase,
                "required": binding.required,
            }
            for binding in sorted(
                skill.runner_bindings,
                key=lambda item: (item.phase, item.display_order),
            )
        ]
        runner_statuses = sorted(
            {binding.runner_action.plugin.status for binding in skill.runner_bindings}
        )
        return {
            **self._summary(skill),
            "objective": skill.objective,
            "description": skill.description,
            "definition_hash": definition_hash,
            "parameters": [
                {
                    "key": item.param_key,
                    "label": item.label,
                    "data_type": item.data_type,
                    "source": item.source,
                    "required": item.required,
                    "default": item.default_value,
                    "constraints": item.constraints_json,
                    "sensitive": item.sensitive,
                }
                for item in skill.parameters
            ],
            "steps": [
                {
                    "step_no": item.step_no,
                    "title": item.title,
                    "action": item.action,
                    "expected_observation": item.expected_observation,
                    "execution_mode": item.execution_mode,
                    "evidence_rule_refs": item.evidence_rule_refs,
                }
                for item in skill.steps
            ],
            "evidence_rules": [
                {
                    "rule_code": item.rule_code,
                    "title": item.title,
                    "description": item.description,
                    "required_for": item.required_for,
                    "min_count": item.min_count,
                    "sensitive_content": item.sensitive_content,
                }
                for item in skill.evidence_rules
            ],
            "standard": None
            if standard is None
            else {
                "standard_code": standard.standard_code,
                "version": standard.version,
                "status": standard.status,
            },
            "standard_profile": None
            if profile is None
            else {
                "profile_code": profile.profile_code,
                "version": profile.version,
                "status": profile.status,
            },
            "actions": actions,
            "runner_statuses": runner_statuses,
        }

    def _create_test_case(self, package: SkillPackage) -> TestCase:
        definition, meta = package.definition, package.meta
        test_case = TestCase(
            case_code=definition.test_case_code,
            title=definition.name,
            device_type=meta.test_case_device_type,
            category=meta.category,
            priority=meta.test_case_priority,
            preconditions=meta.preconditions,
            description=definition.description,
            enabled=True,
        )
        for number, step in enumerate(definition.steps, start=1):
            test_case.steps.append(
                CaseStep(
                    step_number=number,
                    action=step.action,
                    expected_result=step.expected_observation,
                )
            )
        return test_case

    def _create_standard(self, package: SkillPackage) -> tuple[TestStandard, dict[str, StandardRequirement]]:
        definition, meta = package.definition, package.meta
        standard = TestStandard(
            standard_code=definition.standard_code,
            version=definition.standard_version,
            title=meta.standard_title,
            source_type="INTERNAL",
            issuer="UNPON",
            language_code="zh-CN",
            status="DRAFT",
            source_reference=meta.standard_source_reference,
            description=meta.standard_description,
        )
        requirements: dict[str, StandardRequirement] = {}
        for number, item in enumerate(definition.requirements, start=1):
            requirement = StandardRequirement(
                requirement_code=item.code,
                title=item.title,
                description=item.description,
                requirement_level="MANDATORY",
                applicability={"olt": list(definition.supported_olts)},
                data_type=item.data_type,
                operator=item.operator,
                expected_value=item.expected,
                source_text_reference=f"Skill {definition.skill_code}/{item.code}",
                display_order=number,
            )
            standard.requirements.append(requirement)
            requirements[item.code] = requirement
        return standard, requirements

    def _create_skill(self, package: SkillPackage, hash_tag: str, test_case: TestCase) -> TestSkill:
        definition, meta = package.definition, package.meta
        skill = TestSkill(
            skill_code=definition.skill_code,
            version=definition.version,
            spec_version="1.0",
            name=definition.name,
            objective=definition.objective,
            description=definition.description,
            status="DRAFT",
            applicable_devices=[{"device_type": meta.test_case_device_type, "olt": item}
                                for item in definition.supported_olts],
            preconditions=[{"code": "LOCAL_LAB_READY", "required": True}],
            environment_requirements=[{"code": "OFFLINE_LOCAL_RUNNER", "required": True}],
            validation_methods=[{"code": "STANDARD_RULES_AND_EVIDENCE"}],
            outputs=[{"code": "VERDICT"}, {"code": "EVIDENCE_CHAIN"}],
            tags=[*meta.tags, hash_tag],
        )
        for number, item in enumerate(definition.parameters, start=1):
            skill.parameters.append(
                SkillParameter(
                    param_key=item.key,
                    label=item.label,
                    data_type=item.data_type,
                    source=item.source,
                    required=item.required,
                    default_value=item.default,
                    constraints_json=item.constraints,
                    sensitive=item.sensitive,
                    description=item.description,
                    display_order=number,
                )
            )
        for number, item in enumerate(definition.steps, start=1):
            skill.steps.append(
                SkillStep(
                    step_no=number,
                    title=item.title,
                    action=item.action,
                    expected_observation=item.expected_observation,
                    execution_mode=item.execution_mode,
                    required=True,
                    evidence_rule_refs=list(item.evidence_refs),
                )
            )
        for number, item in enumerate(definition.evidence, start=1):
            skill.evidence_rules.append(
                SkillEvidenceRule(
                    rule_code=item.code,
                    category="SCREENSHOT",
                    title=item.title,
                    required_for=list(item.required_for),
                    min_count=item.min_count,
                    max_count=item.max_count,
                    description=item.description,
                    sensitive_content=item.sensitive_content,
                    display_order=number,
                )
            )
        skill.case_bindings.append(SkillCase(test_case=test_case, parameter_values={}))
        return skill

    def _create_plugin(self, package: SkillPackage, definition_hash: str) -> RunnerPlugin:
        definition, meta = package.definition, package.meta
        plugin = RunnerPlugin(
            plugin_code=meta.plugin_code,
            version=definition.version,
            status="DEVELOPMENT",
            manifest_json={
                "catalog": definition.skill_code,
                "definition_hash": definition_hash,
                "platform": "windows-local",
                "allow_listed": True,
            },
            package_sha256=definition_hash,
            install_path_ref=meta.plugin_install_path,
        )
        for item in definition.actions:
            plugin.actions.append(
                RunnerAction(
                    action_code=item.code,
                    phase=item.phase,
                    input_schema={"type": "object", "additionalProperties": False},
                    output_schema={"observations": list(item.observation_keys)},
                    timeout_seconds=item.timeout_seconds,
                    idempotent=item.idempotent,
                    recovery_capability=item.recovery_capability,
                    adapter_selector=dict(meta.adapter_selector),
                )
            )
        return plugin

    def _bind_standard(
        self,
        package: SkillPackage,
        skill: TestSkill,
        requirements: dict[str, StandardRequirement],
    ) -> None:
        for priority, item in enumerate(package.definition.requirements, start=1):
            binding = SkillStandardBinding(
                binding_code=f"BIND_{item.code}",
                requirement=requirements[item.code],
                fact_key=item.fact_key,
                on_match="PASS_CONDITION",
                on_mismatch="FAIL",
                on_missing="BLOCKED",
            )
            skill.standard_bindings.append(binding)
            self.repository.flush()
            skill.execution_rules.append(
                SkillExecutionRule(
                    rule_code=f"PASS_{item.code}",
                    result_type="PASS",
                    fact_key=item.fact_key,
                    operator=item.operator,
                    required=True,
                    priority=priority,
                    message=item.description,
                    evaluation_source="STANDARD",
                    standard_binding=binding,
                )
            )
            skill.execution_rules.append(
                SkillExecutionRule(
                    rule_code=f"BLOCKED_{item.code}",
                    result_type="BLOCKED",
                    fact_key=item.fact_key,
                    operator="NOT_EXISTS",
                    required=True,
                    priority=priority,
                    message=f"缺少判定事实：{item.title}",
                    evaluation_source="FIXED",
                )
            )

    def _bind_actions(self, package: SkillPackage, skill: TestSkill, plugin: RunnerPlugin) -> None:
        definition = package.definition
        step_by_code = dict(zip((item.code for item in definition.steps), skill.steps))
        action_by_code = {item.action_code: item for item in plugin.actions}
        phase_order: dict[str, int] = {}
        for item in definition.actions:
            phase_order[item.phase] = phase_order.get(item.phase, 0) + 1
            skill.runner_bindings.append(
                SkillRunnerBinding(
                    skill_step=step_by_code.get(item.step_code),
                    runner_action=action_by_code[item.code],
                    phase=item.phase,
                    parameter_mapping={"source": "execution_snapshot"},
                    observation_mapping={key: key for key in item.observation_keys},
                    adapter_selector=dict(package.meta.adapter_selector),
                    required=True,
                    display_order=phase_order[item.phase],
                )
            )

    def _install_result(
        self, skill: TestSkill, created: bool, package: SkillPackage
    ) -> CatalogInstallResult:
        return CatalogInstallResult(
            skill_id=skill.id,
            created=created,
            definition_hash=package.definition_hash(),
            evidence_codes=tuple(item.code for item in package.definition.evidence),
        )

    def _stored_hash(self, skill: TestSkill) -> str:
        for tag in skill.tags:
            if tag.startswith(self.HASH_TAG_PREFIX):
                return tag.removeprefix(self.HASH_TAG_PREFIX)
        return ""

    def _summary(self, skill: TestSkill) -> dict[str, Any]:
        supported = [
            item["olt"] for item in skill.applicable_devices if item.get("olt")
        ]
        return {
            "id": skill.id,
            "skill_code": skill.skill_code,
            "version": skill.version,
            "name": skill.name,
            "status": skill.status,
            "supported_olts": supported,
            "definition_hash": self._stored_hash(skill),
        }
