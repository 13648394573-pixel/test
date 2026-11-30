"""三套产测指令 Profile 层验收测试（纯离线，不接触真机）。

覆盖：三套指令收敛为统一字段、写入命令按方案生成、敏感值不落明文、
回显解析与逐字段比对、能抓到真实 FAIL、瑞昱回读经 2026-11-28 真机验证后
的闭环、同一逻辑字段多物理键冲突、资料疑点显式登记、以及「产测包尚未
注册为可执行 SkillPackage」的诚实边界。

测试里的工单值全部是虚构样例，不含真机 MAC/SN/口令。
"""

from __future__ import annotations

import pytest

from app.skills import registry
from app.skills.production_test.engine import (
    CREDENTIAL_PLACEHOLDER,
    READBACK_CONFLICT_PREFIX,
    MissingExpectedValueError,
    build_context,
    build_write_plan,
    compare,
    parse_readback,
    required_fields,
)
from app.skills.production_test.fields import (
    FUNCTION_READ_FIELDS,
    SENSITIVE_FIELDS,
    LogicalField as F,
    UnsafeProductionValueError,
    gpon_sn_hex_from_mac,
    normalize,
    sn_from_mac,
)
from app.skills.production_test.profiles import (
    HISILICON,
    MTK,
    REALTEK,
    SOURCE_ISSUES,
    UnknownVendorProfileError,
    get_profile,
    list_profiles,
)


def work_order(**overrides):
    """示例工单：全部使用测试假值，不含资料里的任何真实口令/SN/MAC。"""
    data = {
        F.VENDOR_ID: "XPON",
        F.MANUFACTURER: "XPON",
        F.MAC: "60D2DDABCDEF",
        F.EPON_MAC: "60D2DDABCDEF",
        F.OUI: "60D2DD",
        F.SERIAL_NUMBER: "XPONDDABCDEF",
        F.GPON_SN: "XPONDDABCDEF",
        F.GPON_SN_HEX: "58504F4EDDABCDEF",
        F.PRODUCT_CLASS: "UN-M851",
        F.HW_VERSION: "V1.0",
        F.SW_VERSION: "V3.3.0-TEST",
        F.SW_BUILD_TIME: "2026-11-28_10:00:00",
        F.SSID_2G: "XPON-TEST",
        F.SSID_5G: "XPON-TEST-5G",
        F.WPA_2G: "TESTWPA2G",
        F.WPA_5G: "TESTWPA5G",
        F.WEB_USER: "TESTUSER",
        F.WEB_PASSWORD: "TESTWEBPWD",
        F.ADMIN_USER: "TESTADMIN",
        F.ADMIN_PASSWORD: "TESTADMINPWD",
        F.ADMIN_WEB_USER: "TESTWEBADMIN",
        F.ADMIN_WEB_PASSWORD: "TESTWEBADMINPWD",
        F.PRODUCT_DATE: "2026-11-28",
        F.CUSTOMER_CODE: "ctromfile_f.cfg",
    }
    data.update(overrides)
    return data


def readback_for(profile, expected, *, mac_as_colon=False):
    """模拟一次「写入完全成功」的回读：每个可回读字段都等于工单值。"""
    covered = {spec.field for spec in profile.reads
               if spec.field not in FUNCTION_READ_FIELDS}
    outputs = {field: value for field, value in expected.items() if field in covered}
    if mac_as_colon and F.MAC in outputs:
        compact = outputs[F.MAC]
        outputs[F.MAC] = ":".join(compact[i:i + 2] for i in range(0, 12, 2))
    return outputs


def realtek_expected():
    """瑞昱可回读字段对应的工单子集。"""
    covered = {spec.field for spec in REALTEK.reads
               if spec.field not in FUNCTION_READ_FIELDS}
    return {key: value for key, value in work_order().items() if key in covered}


def realtek_device_outputs(expected):
    """按真机形态构造回显：以命令为键，逐行 ``KEY=VALUE``，末尾带 shell 提示符。"""
    outputs = {}
    for spec in REALTEK.reads:
        # XPON_MODE 是方案固有值（fixed_values），不属于工单字段。
        value = expected.get(spec.field,
                             REALTEK.fixed_values.get(spec.field.value, ""))
        if spec.field == F.MAC:
            value = value.lower()          # 真机 flash get 回显为小写
        key = spec.command.split()[-1]
        outputs[spec.command] = f"{key}={value}\n# "
    return outputs


# ---------------------------------------------------------------------------
# Profile 注册与解析
# ---------------------------------------------------------------------------

def test_three_vendor_profiles_are_distinct_and_credential_free() -> None:
    profiles = list_profiles()
    assert {item.code for item in profiles} == {"REALTEK", "HISILICON", "MTK"}
    assert len({item.command_family for item in profiles}) == 3
    for profile in profiles:
        assert profile.credential_ref.startswith("keyring://")
        assert profile.writes and profile.commit and profile.reads
    assert get_profile("M851") is MTK
    assert get_profile("AX3000") is HISILICON
    assert get_profile("UN-WIFI5") is REALTEK
    with pytest.raises(UnknownVendorProfileError):
        get_profile("NOT_A_CHIPSET")


def test_derivation_rules_match_documented_samples() -> None:
    """三套资料中的 SN / GPON SN 样例都满足同一条派生规则。"""
    assert sn_from_mac("XPON", "60D2DD9661F6") == "XPONDD9661F6"          # 瑞昱
    assert sn_from_mac("BTPT", "60D2DD1D4CF3") == "BTPTDD1D4CF3"          # 1-3-7 系列
    assert sn_from_mac("XPON", "60:D2:DD:91:C1:E6") == "XPONDD91C1E6"      # 海思
    assert sn_from_mac("XPON", "60d2dd91c111") == "XPONDD91C111"           # MTK
    assert sn_from_mac("XPON", "60D2DDAC6AE3") == "XPONDDAC6AE3"           # MTK 写入侧
    assert gpon_sn_hex_from_mac("XPON", "60:D2:DD:91:C1:E6") == "58504F4EDD91C1E6"
    assert normalize(F.GPON_SN_HEX, "0x58 0x50 0x4F 0x4E 0xDD 0x91 0xC1 0xE6") \
        == "58504F4EDD91C1E6"


def test_xpon_mode_is_profile_owned_not_work_order_owned() -> None:
    assert REALTEK.fixed_values["XPON_MODE"] == "1"
    assert MTK.fixed_values["XPON_MODE"] == "XPON"
    assert "flash set XPON_MODE 1" in build_write_plan(REALTEK, work_order()).commands
    assert "prolinecmd xponmode set XPON" in build_write_plan(MTK, work_order()).commands


# ---------------------------------------------------------------------------
# 写入计划：按方案生成、审批门控、条件步骤、注入防护
# ---------------------------------------------------------------------------

def test_each_profile_generates_its_own_command_family() -> None:
    plans = {profile.code: build_write_plan(profile, work_order())
             for profile in list_profiles()}
    assert any("flash set" in cmd for cmd in plans["REALTEK"].commands)
    assert any("hi_cfm set" in cmd for cmd in plans["HISILICON"].commands)
    assert any("prolinecmd" in cmd and " set " in cmd
               for cmd in plans["MTK"].commands)
    assert len(set(plans["REALTEK"].commands)
               & set(plans["HISILICON"].commands)
               & set(plans["MTK"].commands)) == 0
    for code, plan in plans.items():
        assert plan.approval_required, code
        assert all(step.requires_approval for step in plan.steps), code


def test_commit_procedures_follow_each_vendor_document() -> None:
    commits = {profile.code: [step.command for step in profile.commit]
               for profile in list_profiles()}
    assert commits["REALTEK"] == ["flash default cs", "reboot"]
    assert "hi_cfm test restore" in commits["HISILICON"]
    assert commits["MTK"] == ["prolinecmd restore default"]


def test_conditional_steps_are_marked_for_operator_decision() -> None:
    realtek = build_write_plan(REALTEK, work_order())
    assert len(realtek.conditional_steps) == 3
    assert all("PON_DETECT" in step.command for step in realtek.conditional_steps)
    hisilicon = build_write_plan(HISILICON, work_order())
    assert len(hisilicon.conditional_steps) == 2
    assert all("sysinfo.factory" in step.command
               for step in hisilicon.conditional_steps)


def test_no_plaintext_secret_ever_enters_the_plan_snapshot() -> None:
    for profile in list_profiles():
        plan = build_write_plan(profile, work_order())
        text = "\n".join(plan.commands)
        for marker in ("TESTWEBPWD", "TESTADMINPWD", "TESTWEBADMINPWD",
                       "TESTWPA2G", "TESTWPA5G"):
            assert marker not in text, (profile.code, marker)
        injected = [step for step in plan.steps if step.requires_credential_injection]
        assert injected, profile.code
        assert all(CREDENTIAL_PLACEHOLDER in step.command for step in injected)


def test_shell_metacharacters_in_work_order_are_rejected() -> None:
    with pytest.raises(UnsafeProductionValueError):
        build_write_plan(MTK, work_order(**{F.SSID_2G: "XPON-TEST; reboot"}))
    with pytest.raises(UnsafeProductionValueError):
        build_context({F.MAC: "60D2DDABCDEF$(id)"})


def test_missing_work_order_field_blocks_command_generation() -> None:
    incomplete = {key: value for key, value in work_order().items()
                  if key != F.PRODUCT_CLASS}
    with pytest.raises(MissingExpectedValueError) as error:
        build_write_plan(MTK, incomplete)
    assert "PRODUCT_CLASS" in str(error.value)


def test_dangerous_commands_are_never_in_any_plan() -> None:
    for profile in list_profiles():
        text = "\n".join(build_write_plan(profile, work_order()).commands)
        for forbidden in ("flash_eraseall", "mtd12", "power_on", "voip_load.sh"):
            assert forbidden not in text, (profile.code, forbidden)


def test_required_fields_are_resolvable_for_every_profile() -> None:
    for profile in list_profiles():
        ctx = build_context(work_order(), profile)
        unresolved = [name for name in required_fields(profile) if not ctx.get(name)]
        assert unresolved == [], (profile.code, unresolved)


# ---------------------------------------------------------------------------
# 回显解析
# ---------------------------------------------------------------------------

def test_mtk_documented_samples_parse_into_unified_fields() -> None:
    outputs = {spec.field: spec.sample for spec in MTK.reads if spec.sample}
    observed = parse_readback(MTK, outputs)
    assert observed[F.MAC] == "60D2DD91C111"           # 冒号 + 小写 -> 统一格式
    assert observed[F.PRODUCT_CLASS] == "UN-M851"
    assert observed[F.SERIAL_NUMBER] == "XPONDD91C111"
    assert observed[F.SW_BUILD_TIME] == "2026-10-29_14:27:45"
    assert "Port3" in observed[F.PORT_LINK]
    assert "/tmp/mnt/usb1_1" in observed[F.USB_MOUNT]


def test_hisilicon_hex_and_key_value_readback_parse() -> None:
    observed = parse_readback(HISILICON, {
        F.GPON_SN_HEX: "0x58 0x50 0x4F 0x4E 0xDD 0xAB 0xCD 0xEF",
        F.SSID_2G: "ssidname=XPON-TEST",
        F.MAC: "60:D2:DD:AB:CD:EF",
    })
    assert observed[F.GPON_SN_HEX] == "58504F4EDDABCDEF"
    assert observed[F.SSID_2G] == "XPON-TEST"
    assert observed[F.MAC] == "60D2DDABCDEF"


# ---------------------------------------------------------------------------
# 判定：PASS / FAIL / BLOCKED
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("profile,mac_as_colon", [
    (MTK, False), (HISILICON, True), (REALTEK, False),
])
def test_complete_verified_readback_yields_pass(profile, mac_as_colon) -> None:
    covered = {spec.field for spec in profile.reads
               if spec.field not in FUNCTION_READ_FIELDS}
    expected = {key: value for key, value in work_order().items() if key in covered}
    observed = parse_readback(profile, readback_for(profile, expected,
                                                    mac_as_colon=mac_as_colon))
    report = compare(profile, expected, observed)
    assert report.verdict == "PASS", (profile.code, report.reasons)
    assert all(item.status == "PASS" for item in report.fields)


def test_real_readback_mismatch_is_caught_as_fail() -> None:
    """核心回归：平台必须能抓到真实不一致，而不是永远判 PASS。"""
    covered = {spec.field for spec in MTK.reads
               if spec.field not in FUNCTION_READ_FIELDS}
    expected = {key: value for key, value in work_order().items() if key in covered}
    outputs = readback_for(MTK, expected)
    outputs[F.SERIAL_NUMBER] = "XPONDD000000"
    report = compare(MTK, expected, parse_readback(MTK, outputs))
    assert report.verdict == "FAIL"
    assert F.SERIAL_NUMBER in report.failed_fields
    assert any("SERIAL_NUMBER" in reason for reason in report.reasons)


def test_inconsistent_work_order_is_caught_even_when_readback_matches() -> None:
    """所有单字段都对得上、但 SN 与 MAC 不自洽，仍必须判 FAIL（错料）。"""
    covered = {spec.field for spec in MTK.reads
               if spec.field not in FUNCTION_READ_FIELDS}
    expected = {key: value for key, value in work_order().items() if key in covered}
    # 工单必然携带厂商码；MTK 没有对应回读命令，但一致性规则仍应据此参与判定。
    expected[F.VENDOR_ID] = "XPON"
    expected[F.SERIAL_NUMBER] = "WRONGSN123"
    expected[F.GPON_SN] = "WRONGSN123"
    outputs = readback_for(MTK, expected)
    report = compare(MTK, expected, parse_readback(MTK, outputs))
    assert report.verdict == "FAIL"
    assert any(rule.code == "SN_MATCHES_MAC" and rule.status == "FAIL"
               for rule in report.rules)
    assert all(item.status != "FAIL" for item in report.fields)


# ---------------------------------------------------------------------------
# 瑞昱：2026-11-28 真机验证后的回读闭环
# ---------------------------------------------------------------------------

def test_realtek_readback_commands_are_device_verified() -> None:
    """真机结论：flash get <KEY> 通用、回显 KEY=VALUE、先 su - 提权。"""
    assert REALTEK.unverified_reads == ()
    assert all(spec.extract == "equals" for spec in REALTEK.reads)
    assert all(spec.command.startswith("flash get ") for spec in REALTEK.reads)
    assert len([s for s in REALTEK.reads if s.field == F.PRODUCT_CLASS]) == 3
    assert len([s for s in REALTEK.reads if s.field == F.VENDOR_ID]) == 2
    assert "UN-WIFI5" in REALTEK.models
    assert any("su -" in item for item in REALTEK.quirks)
    assert any("get_def" in item for item in REALTEK.quirks)


def test_realtek_device_format_readback_yields_pass() -> None:
    """按真机回显形态（按命令索引、KEY=VALUE、小写 MAC）离线复现完整 PASS。"""
    expected = realtek_expected()
    observed = parse_readback(REALTEK, realtek_device_outputs(expected))
    assert observed[F.MAC] == "60D2DDABCDEF"
    assert observed[F.PRODUCT_CLASS] == "UN-M851"
    report = compare(REALTEK, expected, observed)
    assert report.verdict == "PASS", report.reasons
    assert all(item.status == "PASS" for item in report.fields)
    assert "REALTEK_NO_READBACK" not in report.open_issues


def test_realtek_readback_mismatch_is_caught_as_fail() -> None:
    """瑞昱解锁后仍必须能抓到真实 FAIL，而不是从 BLOCKED 变成永远 PASS。"""
    expected = realtek_expected()
    outputs = realtek_device_outputs(expected)
    outputs["flash get HW_SERIAL_NO"] = "HW_SERIAL_NO=XPONDD000000"
    report = compare(REALTEK, expected, parse_readback(REALTEK, outputs))
    assert report.verdict == "FAIL"
    assert F.SERIAL_NUMBER in report.failed_fields


def test_multiple_mib_keys_for_one_field_conflict_is_a_fail() -> None:
    """PRODUCT_CLASS 有 3 个物理键：其中一个写错不能被静默覆盖成 PASS。"""
    expected = realtek_expected()
    outputs = realtek_device_outputs(expected)
    outputs["flash get EPON_EXTONU_MODEL"] = "EPON_EXTONU_MODEL=WRONG-MODEL"
    observed = parse_readback(REALTEK, outputs)
    assert observed[F.PRODUCT_CLASS].startswith(READBACK_CONFLICT_PREFIX)
    report = compare(REALTEK, expected, observed)
    assert report.verdict == "FAIL"
    assert F.PRODUCT_CLASS in report.failed_fields


def test_empty_realtek_readback_blocks_pass() -> None:
    """不存在的 MIB 键返回空行：绝不能把空回显当成「值对上了」。"""
    expected = realtek_expected()
    outputs = {spec.command: "" for spec in REALTEK.reads}
    report = compare(REALTEK, expected, parse_readback(REALTEK, outputs))
    assert report.verdict == "BLOCKED"
    assert all(item.status == "MISSING" for item in report.fields)


def test_sensitive_values_never_appear_in_comparison_report() -> None:
    """口令比对照常进行，但结果对象与判定理由里不得出现明文。"""
    expected = realtek_expected()
    outputs = realtek_device_outputs(expected)
    outputs["flash get NORMAL_PASSWORD"] = "NORMAL_PASSWORD=WRONGPWD"
    report = compare(REALTEK, expected, parse_readback(REALTEK, outputs))
    assert report.verdict == "FAIL"
    assert F.WEB_PASSWORD in report.failed_fields
    assert "TESTWEBPWD" not in "\n".join(report.reasons)
    assert all(item.expected == "<REDACTED>" for item in report.fields
               if item.field in SENSITIVE_FIELDS)


def test_missing_readback_blocks_verdict() -> None:
    covered = {spec.field for spec in MTK.reads
               if spec.field not in FUNCTION_READ_FIELDS}
    expected = {key: value for key, value in work_order().items() if key in covered}
    report = compare(MTK, expected, {})
    assert report.verdict == "BLOCKED"
    assert all(item.status == "MISSING" for item in report.fields)


def test_functional_checks_keep_operator_confirmation() -> None:
    for profile in list_profiles():
        assert any(item.verdict == "OPERATOR_CONFIRM" for item in profile.functional)
        assert any(item.code == "USB" for item in profile.functional)


# ---------------------------------------------------------------------------
# 资料疑点与诚实边界
# ---------------------------------------------------------------------------

def test_source_issues_are_explicit_and_actionable() -> None:
    codes = {issue.code for issue in SOURCE_ISSUES}
    assert {"DEVICE_CHANNEL", "EXPECTED_VALUES_SOURCE", "REALTEK_ROOT_REQUIRED",
            "REALTEK_REBOOT_WINDOW", "PLAINTEXT_CREDENTIALS", "SSID_SUFFIX_RULE",
            "MTK_CONF_CASE", "DANGEROUS_COMMANDS"} <= codes
    assert "REALTEK_NO_READBACK" not in codes          # 已由真机回读验证关闭
    assert "REALTEK_GET_DEF_SEMANTICS" not in codes     # 已由带审批写入实测关闭
    assert len(SOURCE_ISSUES) >= 10
    assert all(issue.question and issue.source and
               issue.severity in {"HIGH", "MEDIUM", "LOW"}
               for issue in SOURCE_ISSUES)
    assert sum(issue.severity == "HIGH" for issue in SOURCE_ISSUES) >= 5


def test_production_test_is_not_yet_an_executable_skill_package() -> None:
    """资料层已就位，但设备通道/期望值来源未定，刻意不注册假闭环。"""
    registered = {package.skill_code for package in registry.list_packages()}
    assert not any("PRODUCTION" in code for code in registered)
    assert "ONU_REGISTRATION" in registered
