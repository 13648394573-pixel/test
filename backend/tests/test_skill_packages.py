"""可插拔能力包验收：注册表、独立安装、独立编排、人工审批门控、独立闭环。

设备 I/O 全部使用离线替身；不连接任何真实 OLT。
"""

from copy import deepcopy
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.evidence.storage import EvidenceStorage
from app.local_runner.contracts import ActionOutcome, ArtifactPayload, Observation
from app.main import create_app
from app.models.device import Device
from app.models.environment import EnvironmentProfile
from app.models.runner_registry import RunnerPlugin
from app.models.test_execution import RunResult, TestProject, TestRun
from app.skill_catalog.repository import SkillCatalogRepository
from app.skill_catalog.service import SkillCatalogService
from app.skill_execution.coordinator import SkillCoordinator
from app.skill_execution.repository import SkillExecutionRepository
from app.skill_execution.service import CreateSkillExecutionCommand, SkillExecutionService
from app.skills import registry
from app.skills.onu_registration import DEFINITION, MUTATION_ACTIONS, registration_checks


REGISTRATION_CODE = "ONU_REGISTRATION"
LEGACY_CODE = registry.LEGACY_SKILL_CODE


def test_registry_exposes_independent_packages() -> None:
    packages = {item.skill_code: item for item in registry.list_packages()}
    assert set(packages) == {REGISTRATION_CODE, LEGACY_CODE}
    assert packages[REGISTRATION_CODE].meta.plugin_code != packages[LEGACY_CODE].meta.plugin_code
    assert registry.plugin_codes() == ("ONU_LOCAL_RUNNER", "ONU_REGISTRATION_RUNNER")
    for package in packages.values():
        assert package.automation_mode == "HYBRID"
        assert package.human_approval_gate is True
        assert package.mutation_actions
        assert len(package.definition_hash()) == 64
    assert registry.get("onu-registration").skill_code == REGISTRATION_CODE
    assert registry.get("registration").skill_code == REGISTRATION_CODE
    assert registry.get("onu-registration-dual-wan").skill_code == LEGACY_CODE
    with pytest.raises(registry.UnknownSkillPackageError):
        registry.get("NOT_A_SKILL")


def test_registration_definition_is_scoped_to_registration() -> None:
    keys = {item.key for item in DEFINITION.parameters}
    assert not keys & {"ipoe_vlan", "pppoe_vlan", "ping_target", "evaluation_policy"}
    assert tuple(item.code for item in DEFINITION.requirements) == ("ONU_REPORTED", "ONU_REGISTERED")
    assert tuple(item.code for item in DEFINITION.evidence) == ("E1_OLT_AUTOFIND", "E2_REGISTRATION")
    assert registry.get(REGISTRATION_CODE).mutation_actions == MUTATION_ACTIONS
    step_codes = {item.code for item in DEFINITION.steps}
    assert all(item.step_code in step_codes for item in DEFINITION.actions)
    plan = registry.get(REGISTRATION_CODE).build_plan({})
    actions = {step["action"] for step in plan}
    assert not actions & {"provision_ipoe", "provision_pppoe", "read_wan_info", "pc_connectivity_probe"}
    assert actions & set(MUTATION_ACTIONS)


def test_packages_install_independently_in_one_database(db_session) -> None:
    service = SkillCatalogService(SkillCatalogRepository(db_session))
    registration = service.install_draft(REGISTRATION_CODE)
    legacy = service.install_onu_registration_dual_wan_draft()

    assert registration.skill_id != legacy.skill_id
    assert registration.created is True and legacy.created is True
    assert registration.evidence_codes == ("E1_OLT_AUTOFIND", "E2_REGISTRATION")
    assert len(legacy.evidence_codes) == 6
    assert service.install_draft("onu-registration").created is False

    detail = service.get(registration.skill_id)
    assert detail["skill_code"] == REGISTRATION_CODE
    assert detail["standard"]["standard_code"] == "UNPON_ONU_REGISTRATION"
    assert detail["standard_profile"]["profile_code"] == "UNPON_REGISTRATION_BASELINE"
    assert [item["rule_code"] for item in detail["evidence_rules"]] == [
        "E1_OLT_AUTOFIND", "E2_REGISTRATION",
    ]
    assert detail["runner_statuses"] == ["DEVELOPMENT"]
    assert len(detail["parameters"]) == len(DEFINITION.parameters)

    plugin_codes = {item.plugin_code for item in db_session.scalars(select(RunnerPlugin)).all()}
    assert plugin_codes == {"ONU_LOCAL_RUNNER", "ONU_REGISTRATION_RUNNER"}
    assert len(db_session.scalars(select(TestProject)).all()) == 0  # no accidental side effects


def test_unknown_package_cannot_be_installed(db_session) -> None:
    service = SkillCatalogService(SkillCatalogRepository(db_session))
    with pytest.raises(registry.UnknownSkillPackageError):
        service.install_draft("PRODUCTION_TEST_NOT_REGISTERED")


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        _env_file=None,
        allow_metadata_create_all=True,
        database_url=f"sqlite:///{(tmp_path / 'packages-api.db').as_posix()}",
        log_file=str(tmp_path / "api.log"),
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def test_catalog_api_discovers_and_installs_any_package(client: TestClient) -> None:
    packages = client.get("/api/skills/catalog/packages").json()
    assert {item["skill_code"] for item in packages} == {REGISTRATION_CODE, LEGACY_CODE}
    registration = next(item for item in packages if item["skill_code"] == REGISTRATION_CODE)
    assert registration["human_approval_gate"] is True
    assert registration["automation_mode"] == "HYBRID"

    created = client.post("/api/skills/catalog/ONU_REGISTRATION/install-draft")
    assert created.status_code == 201
    repeated = client.post("/api/skills/catalog/onu-registration/install-draft")
    assert repeated.status_code == 200 and repeated.json()["created"] is False
    assert client.post("/api/skills/catalog/not-a-package/install-draft").status_code == 404

    legacy = client.post("/api/skills/catalog/onu-registration-dual-wan/install-draft")
    assert legacy.status_code == 201
    installed = client.get("/api/skills").json()
    assert {item["skill_code"] for item in installed} == {REGISTRATION_CODE, LEGACY_CODE}


@pytest.fixture
def registration_fixture(db_session):
    install = SkillCatalogService(SkillCatalogRepository(db_session)).install_draft(REGISTRATION_CODE)
    device = Device(device_type="ONU", vendor="Fixture", model="Fixture",
                    serial_number="AABBCCDDEEFF0011")
    project = TestProject(name="注册测试实验室", version="fixture")
    environment = EnvironmentProfile(name="注册测试环境", enabled=True)
    db_session.add_all([device, project, environment])
    db_session.commit()
    parameters = dict(
        olt_target_ref="lab.olt", olt_access_ref="olt.access",
        onu_web_target_ref="lab.onu", onu_web_access_ref="onu.access",
        pppoe_access_ref="ppp.access", onu_serial_number=device.serial_number,
        frame=0, slot=2, pon_port=9, ont_id=12,
        line_profile_id=10, service_profile_id=10,
    )
    command = CreateSkillExecutionCommand(project.id, device.id, environment.id,
                                          install.skill_id, parameters)
    repo = SkillExecutionRepository(db_session)
    service = SkillExecutionService(repo, credential_available=lambda ref: True)
    return service, repo, command


def test_registration_execution_uses_its_own_plan(db_session, registration_fixture) -> None:
    service, _, command = registration_fixture
    execution = service.create_execution(command)
    run = db_session.get(TestRun, execution.test_run_id)
    result = db_session.get(RunResult, execution.run_result_id)

    assert run.execution_plan_snapshot["version"] == 1
    refs = [step["ref"] for step in run.execution_plan_snapshot["steps"]]
    assert "AUTOFIND" in refs and "REGISTER" in refs
    assert not any(ref.startswith(("IPOE", "PPPOE")) for ref in refs)
    assert result.skill_snapshot["skill_code"] == REGISTRATION_CODE
    assert result.parameter_snapshot["execution_mode"] == "REGISTRATION_ONLY"
    assert len(run.standard_snapshot["rules"]) == 2
    assert [item["rule_code"] for item in result.skill_snapshot["evidence_rules"]] == [
        "E1_OLT_AUTOFIND", "E2_REGISTRATION",
    ]
    assert execution.plugin_snapshot == {
        "code": "ONU_REGISTRATION_RUNNER", "version": DEFINITION.version,
    }


def test_registration_rejects_wan_only_parameters(db_session, registration_fixture) -> None:
    service, _, command = registration_fixture
    command.parameters["ipoe_vlan"] = 1000
    with pytest.raises(ValueError):
        service.create_execution(command)
    assert not db_session.scalars(select(TestRun)).all()


class FakeRegistrationDriver:
    """模拟 MA5800Actions：写入类动作必须凭精确 preview_hash 的人工确认才执行。"""

    def __init__(self):
        self.calls = []
        self.approved_writes = set()

    def __call__(self, context):
        action = context.action_code
        self.calls.append(action)
        facts = []
        if action == "snapshot_ont":
            snapshot = dict(registration=dict(
                fsp="0/2/9", ont_id=12, serial_number="AABBCCDDEEFF0011",
                line_profile_id=10, service_profile_id=10,
                run_state="online", config_state="normal", match_state="match"),
                wan=[], service_ports=[])
            facts.append(Observation("olt.configuration_snapshot", snapshot, "MA5800"))
        if action == "find_free_ont_id":
            facts.append(Observation("olt.free_ont_id", 12, "MA5800"))
        for key in ("olt.autofind.matched", "olt.registration.ready"):
            facts.append(Observation(key, True, "FIXTURE"))
        if action in MUTATION_ACTIONS:
            preview = {"action_code": action, "preview_hash": sha256(
                (action + str(context.parameters["ont_id"])).encode()).hexdigest()}
            approval = context.parameters.get("mutation_approval", {})
            if (approval.get("approved") is not True
                    or approval.get("preview_hash") != preview["preview_hash"]):
                return ActionOutcome("WAITING_OPERATOR",
                                     (Observation("mutation.preview", preview, "MA5800"),), ())
            self.approved_writes.add(action)
        return ActionOutcome("PASS", tuple(facts),
            (ArtifactPayload("fixture.png", "image/png", content=b"fixture-png-content",
                             redacted=True),))


def build_coordinator(service, repo, tmp_path):
    driver = FakeRegistrationDriver()
    service.coordinator = SkillCoordinator(
        repo, execute=driver,
        storage=EvidenceStorage(tmp_path / "ev", max_bytes=1024 * 1024),
        workspace=tmp_path / "runner",
    )
    return driver


def drain(service, repo, session_id):
    for _ in range(80):
        execution = repo.get(session_id)
        if execution.status in {"COMPLETED", "BLOCKED", "ERROR", "CANCELLED", "RECOVERY_REQUIRED"}:
            return execution
        if execution.status == "WAITING_OPERATOR":
            interaction = next(i for i in execution.operator_interactions if i.status == "PENDING")
            choice = "CONFIRM" if "CONFIRM" in interaction.options_json else interaction.options_json[0]
            service.respond(session_id, interaction.id, {
                "choice": choice, "approved": True,
                "preview_hash": interaction.impact_preview["preview_hash"],
            })
        else:
            before = len(repo.events(session_id))
            service.advance(session_id)
            assert len(repo.events(session_id)) > before
    pytest.fail("Coordinator did not terminate")


def test_registration_closes_loop_only_after_human_approval(db_session, registration_fixture, tmp_path) -> None:
    service, repo, command = registration_fixture
    driver = build_coordinator(service, repo, tmp_path)
    execution = service.create_execution(command)

    while repo.get(execution.id).status != "WAITING_OPERATOR":
        service.advance(execution.id)
    pending = next(i for i in repo.get(execution.id).operator_interactions if i.status == "PENDING")
    assert pending.interaction_type == "CONFIRMATION"
    assert pending.impact_preview["action_code"] in MUTATION_ACTIONS
    assert driver.approved_writes == set()  # 未经确认不得写入设备

    with pytest.raises(ValueError):
        service.respond(execution.id, pending.id, {
            "choice": "CONFIRM", "approved": True, "preview_hash": "wrong",
        })
    assert pending.status == "PENDING"

    final = drain(service, repo, execution.id)
    assert final.status == "COMPLETED"
    result = db_session.get(RunResult, execution.run_result_id)
    assert result.result == "PASS"
    assert result.functional_verdict == "PASS"
    assert result.evidence_validation["complete"] is True
    assert not set(driver.calls) & {"provision_ipoe", "provision_pppoe", "read_wan_info"}
    assert driver.approved_writes == set(MUTATION_ACTIONS)


def test_interrupted_registration_execution_is_recovered(db_session, registration_fixture, tmp_path) -> None:
    service, repo, command = registration_fixture
    build_coordinator(service, repo, tmp_path)
    execution = service.create_execution(command)
    execution.status = "RUNNING"
    db_session.commit()
    assert service.coordinator.recover_interrupted() == 1
    assert repo.get(execution.id).status == "RECOVERY_REQUIRED"


def test_registration_execution_is_readable_via_api(registration_fixture, tmp_path) -> None:
    """HTTP 视图同样按包解析：新插件码与 REGISTRATION_ONLY 模式不再被旧门控挡住。"""
    from app.local_runner.credentials import CredentialResolver, FakeCredentialStore

    _, repo, command = registration_fixture
    resolver = CredentialResolver(FakeCredentialStore())
    for ref in ("olt.access", "onu.access", "ppp.access"):
        resolver.enroll(ref, "must-not-echo")
    settings = Settings(
        _env_file=None, allow_metadata_create_all=True,
        database_url=str(repo.session.get_bind().url), log_file=str(tmp_path / "api.log"),
        evidence_root=str(tmp_path / "evidence"),
        local_runner_evidence_root=str(tmp_path / "runner"),
    )
    app = create_app(settings, credential_resolver=resolver)

    class RuntimeStub:
        def available(self, _reference):
            return True

        def resolve_binding(self, _parameters):
            return None  # 注册样板为 V1 计划，不需要 service-port profile

        def for_binding(self, _binding, _history_reader):
            raise AssertionError("No device action is permitted in this HTTP view test")

    app.state.skill_execution_runtime = RuntimeStub()
    payload = dict(project_id=command.project_id, device_id=command.device_id,
                   environment_id=command.environment_id, skill_id=command.skill_id,
                   parameters=command.parameters)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        created = client.post("/api/skill-executions", json=payload)
        assert created.status_code == 201, created.text
        view = created.json()
        assert view["skill_code"] == REGISTRATION_CODE
        assert view["wan_mode"] == "REGISTRATION_ONLY"
        detail = client.get("/api/skill-executions/" + view["session_id"])
        assert detail.status_code == 200, detail.text
        assert detail.json()["skill_code"] == REGISTRATION_CODE
        assert "must-not-echo" not in detail.text


def test_registration_evaluator_delegates_to_platform(db_session) -> None:
    package = registry.get(REGISTRATION_CODE)
    rules = [
        {"code": "ONU_REPORTED", "fact_key": "olt.autofind.matched", "operator": "EQ",
         "expected": True, "required": True},
        {"code": "ONU_REGISTERED", "fact_key": "olt.registration.ready", "operator": "EQ",
         "expected": True, "required": True},
    ]
    evidence_rules = [
        {"rule_code": "E1_OLT_AUTOFIND", "min_count": 1, "capture_methods": ["OLT_RENDER"]},
        {"rule_code": "E2_REGISTRATION", "min_count": 1, "capture_methods": ["OLT_RENDER"]},
    ]
    evidence = [
        {"id": "1", "rule_code": "E1_OLT_AUTOFIND", "capture_method": "OLT_RENDER",
         "category": "SCREENSHOT", "redacted": True, "hash_valid": True},
        {"id": "2", "rule_code": "E2_REGISTRATION", "capture_method": "OLT_RENDER",
         "category": "SCREENSHOT", "redacted": True, "hash_valid": True},
    ]
    facts = {"olt.autofind.matched": True, "olt.registration.ready": True}
    assert registration_checks(facts) == {
        "autofind_matched": True, "registration_ready": True, "facts_present": True,
    }
    passed = package.evaluate_result(facts, rules, evidence_rules, deepcopy(evidence))
    assert passed.overall_result == "PASS"
    incomplete = package.evaluate_result({"olt.autofind.matched": True}, rules,
                                         evidence_rules, deepcopy(evidence))
    assert incomplete.overall_result == "BLOCKED"
    assert "ONU_REGISTERED" in [item["code"] for item in incomplete.evaluations]
