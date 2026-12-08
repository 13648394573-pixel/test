"""产测指令生成与回读比对引擎（与厂商无关、可离线运行）。

三段式闭环，对应三套资料共有的流程：
    1. ``build_write_plan``  工单取值 -> 带审批标记的写入命令序列
    2. ``parse_readback``     厂商回显 -> 统一逻辑字段
    3. ``compare``           工单值 vs 回读值 -> PASS / FAIL / BLOCKED

设计红线：
- 计划快照**不含任何口令明文**：敏感字段由凭据系统在执行前注入；
- 回读命令若为推测（``verified=False``），结果一律 UNVERIFIED 并阻断 PASS，
  绝不因为「值恰好对上」就判通过；
- 写入命令的取值全部经白名单校验，防止工单值里夹带 shell 元字符；
- 功能项中依赖人眼人耳的判定保持 OPERATOR_CONFIRM，不伪造机器结论。
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping

from app.skills.production_test.fields import (
    FUNCTION_READ_FIELDS,
    IDENTITY_FIELDS,
    SENSITIVE_FIELDS,
    LogicalField as F,
    assert_safe,
    gpon_sn_hex_from_mac,
    normalize,
    oui_from_mac,
    sn_from_mac,
)
from app.skills.production_test.profiles import (
    SOURCE_ISSUES,
    CommandStep,
    ReadCommand,
    VendorProfile,
)


CREDENTIAL_PLACEHOLDER = "__CREDENTIAL_INJECT__"
_TEMPLATE_FIELD = re.compile(r"\{([A-Z][A-Z0-9_]*)\}")


class MissingExpectedValueError(ValueError):
    """工单缺少该 Profile 写入命令所必需的字段；拒绝生成半成品命令。"""


class ProfileTemplateError(ValueError):
    """Profile 模板引用了无法解析的占位符。"""


# -- 1. 工单取值 -> 写入计划 ----------------------------------------------

@dataclass(frozen=True)
class PlannedCommand:
    command: str
    phase: str
    field: F | None
    requires_approval: bool
    when: str = ""
    requires_credential_injection: bool = False
    note: str = ""


@dataclass(frozen=True)
class WritePlan:
    profile_code: str
    credential_ref: str
    steps: tuple[PlannedCommand, ...]

    @property
    def commands(self) -> tuple[str, ...]:
        return tuple(item.command for item in self.steps)

    @property
    def approval_required(self) -> bool:
        return any(item.requires_approval for item in self.steps)

    @property
    def conditional_steps(self) -> tuple[PlannedCommand, ...]:
        return tuple(item for item in self.steps if item.when)


def _coerce(expected: Mapping[Any, Any]) -> dict[F, str]:
    result: dict[F, str] = {}
    for key, value in expected.items():
        field = key if isinstance(key, F) else F(str(key).upper())
        result[field] = assert_safe(field, value)
    return result


def build_context(expected: Mapping[Any, Any],
                  profile: VendorProfile | None = None,
                  *,
                  inject_sensitive: bool = False) -> dict[str, str]:
    """构建命令模板上下文：方案固有值 + 规范化工单值 + 派生格式 + 敏感字段占位。

    派生只用于「同一事实的不同写法」（如 MAC 的冒号形式、OUI），不作为
    独立的判定依据；未提供的字段不会被悄悄编造。

    ``inject_sensitive=True`` 仅供**产测表单**使用：操作者在表单里显式填写的
    WEB / 超级账号口令会保留真实值，以便生成可下发命令；该开关默认关闭，
    ``build_write_plan`` 及所有离线计划快照仍强制把敏感字段替换为
    ``CREDENTIAL_PLACEHOLDER``，不落盘任何口令明文。
    """
    values = _coerce(expected)
    ctx: dict[str, str] = {}
    if profile is not None:
        ctx.update({str(key): str(value)
                    for key, value in profile.fixed_values.items()})
    ctx.update({field.value: value for field, value in values.items()})

    mac = values.get(F.MAC)
    if mac:
        compact = normalize(F.MAC, mac)
        ctx["MAC"] = compact
        ctx["MAC_COLON"] = ":".join(compact[i:i + 2] for i in range(0, 12, 2))
        ctx.setdefault("OUI", oui_from_mac(compact))
        ctx.setdefault("EPON_MAC", compact)
        vendor = values.get(F.VENDOR_ID, "")
        if vendor and "GPON_SN_HEX_BYTES" not in ctx:
            raw = gpon_sn_hex_from_mac(vendor, compact)
            ctx["GPON_SN_HEX_BYTES"] = " ".join(
                f"0x{raw[i:i + 2]}" for i in range(0, len(raw), 2)
            )
        if vendor:
            ctx.setdefault("SERIAL_NUMBER", sn_from_mac(vendor, compact))
    ctx.setdefault("GPON_SN", values.get(F.SERIAL_NUMBER, ""))
    ctx.setdefault("MANUFACTURER", values.get(F.VENDOR_ID, ""))
    if F.SSID_2G in values:
        ctx.setdefault("SSID_5G", f"{values[F.SSID_2G]}-5G")

    # 计划快照绝不落口令明文；执行前由 keyring resolver 替换占位符。
    # 表单通道例外：口令只在 Workbench 进程内存中，且对外展示一律脱敏。
    if not inject_sensitive:
        for field in SENSITIVE_FIELDS:
            if field.value in ctx:
                ctx[field.value] = CREDENTIAL_PLACEHOLDER
    return ctx


def required_fields(profile: VendorProfile) -> frozenset[str]:
    """该 Profile 所有写入/前置/生效命令模板引用的字段名，用于工单完整性校验。"""
    names: set[str] = set()
    for step in profile.all_steps:
        names.update(_TEMPLATE_FIELD.findall(step.command))
    return frozenset(names)


def build_write_plan(profile: VendorProfile, expected: Mapping[Any, Any]) -> WritePlan:
    ctx = build_context(expected, profile)
    missing = sorted(name for name in required_fields(profile)
                     if name not in ctx or ctx[name] == "")
    if missing:
        raise MissingExpectedValueError(
            f"{profile.code}: work order is missing required fields: {', '.join(missing)}"
        )

    steps: list[PlannedCommand] = []
    for step in profile.all_steps:
        try:
            command = step.command.format(**ctx)
        except KeyError as error:
            raise ProfileTemplateError(
                f"{profile.code}: unresolved placeholder {error} in {step.command!r}"
            ) from error
        steps.append(PlannedCommand(
            command=command,
            phase=step.phase,
            field=step.field,
            requires_approval=step.requires_approval,
            when=step.when,
            requires_credential_injection=CREDENTIAL_PLACEHOLDER in command,
            note=step.note,
        ))
    return WritePlan(profile.code, profile.credential_ref, tuple(steps))


# -- 2. 厂商回显 -> 统一逻辑字段 ------------------------------------------

def _extract(raw: str, mode: str) -> str:
    lines = [line.strip() for line in str(raw).splitlines() if line.strip()]
    if mode == "multiline":
        return "\n".join(lines)
    if not lines:
        return ""
    line = lines[0]
    if mode == "colon":
        return line.rsplit(":", 1)[-1].strip()
    if mode == "equals":
        return line.split("=", 1)[-1].strip()
    return line if mode in {"raw", "hex_bytes"} else line


#: 同一逻辑字段的多个物理键回读不一致时写入的哨兵值，``compare`` 会据此判 FAIL。
READBACK_CONFLICT_PREFIX = "__CONFLICT__:"


def parse_readback(profile: VendorProfile,
                   outputs: Mapping[Any, Any]) -> dict[F, str]:
    """把按 ``ReadCommand.field`` 索引的原始回显解析为规范化值。

    多行功能观测（网口/USB）保留原始行，供后续机器判定或人工确认。

    同一逻辑字段可能对应多个物理键（真机实测：瑞昱 ``PRODUCT_CLASS`` 对应
    ``HW_CWMP_PRODUCTCLASS`` / ``GPON_ONU_MODEL`` / ``EPON_EXTONU_MODEL``，
    ``VENDOR_ID`` 对应 ``HW_CWMP_MANUFACTURER`` / ``PON_VENDOR_ID``）。
    这些键必须逐个核对：若其中任何一个与其余不一致，不能被静默覆盖，
    否则「三写两错」会被误判为 PASS。冲突时写入哨兵值让 ``compare`` 判 FAIL；
    敏感字段的冲突详情只保留脱敏标记，不落入口令明文。
    """
    raw_map: dict[F, Any] = {}
    command_map: dict[str, str] = {}
    for key, value in outputs.items():
        if isinstance(key, F):
            raw_map[key] = value
            continue
        text = str(key)
        try:
            raw_map[F(text.upper())] = value
        except ValueError:
            # 键不是逻辑字段名时按回读命令索引，让多物理键各自带上自己的回显。
            command_map[text] = str(value)

    per_field: dict[F, list[str]] = {}
    for spec in profile.reads:
        if spec.command in command_map:
            raw = command_map[spec.command]
        elif spec.field in raw_map:
            raw = str(raw_map[spec.field])
        else:
            continue
        value = _extract(raw, spec.extract)
        normalized = (value if spec.field in FUNCTION_READ_FIELDS
                      else normalize(spec.field, value))
        per_field.setdefault(spec.field, []).append(normalized)

    observed: dict[F, str] = {}
    for field, values in per_field.items():
        distinct = sorted(set(values))
        if len(distinct) > 1:
            detail = ("<REDACTED>" if field in SENSITIVE_FIELDS
                      else "|".join(distinct))
            observed[field] = f"{READBACK_CONFLICT_PREFIX}{detail}"
        else:
            observed[field] = distinct[0] if distinct else ""
    return observed


# -- 3. 工单值 vs 回读值 -> 判定 -----------------------------------------

@dataclass(frozen=True)
class FieldComparison:
    field: F
    expected: str
    observed: str | None
    status: str                              # PASS / FAIL / MISSING / UNVERIFIED
    note: str = ""


@dataclass(frozen=True)
class RuleResult:
    code: str
    status: str                              # PASS / FAIL / SKIPPED
    detail: str


@dataclass(frozen=True)
class ComparisonReport:
    profile_code: str
    fields: tuple[FieldComparison, ...]
    rules: tuple[RuleResult, ...]
    observations: tuple[FieldComparison, ...]
    verdict: str                             # PASS / FAIL / BLOCKED
    reasons: tuple[str, ...]
    open_issues: tuple[str, ...]

    @property
    def failed_fields(self) -> tuple[F, ...]:
        return tuple(item.field for item in self.fields if item.status == "FAIL")


def _consistency_rules(expected: dict[F, str]) -> tuple[RuleResult, ...]:
    """跨字段一致性：抓「单字段对得上、但整机标识不自洽」的错料。"""
    results: list[RuleResult] = []

    def add(code: str, ok: bool | None, detail: str) -> None:
        results.append(RuleResult(code, "SKIPPED" if ok is None else ("PASS" if ok else "FAIL"),
                                  detail))

    mac, vendor, sn = expected.get(F.MAC), expected.get(F.VENDOR_ID), expected.get(F.SERIAL_NUMBER)
    if mac and vendor and sn:
        derived = sn_from_mac(vendor, mac)
        add("SN_MATCHES_MAC", sn == derived,
            f"SN={sn} / 由 MAC 推导={derived}")
    else:
        add("SN_MATCHES_MAC", None, "缺少 MAC / VENDOR_ID / SERIAL_NUMBER")

    if F.OUI in expected and mac:
        add("OUI_MATCHES_MAC", expected[F.OUI] == oui_from_mac(mac),
            f"OUI={expected[F.OUI]} / MAC 前 3 字节={oui_from_mac(mac)}")
    else:
        add("OUI_MATCHES_MAC", None, "缺少 OUI 或 MAC")

    if F.GPON_SN in expected and sn:
        add("GPON_SN_MATCHES_SN", expected[F.GPON_SN] == sn,
            f"GPON_SN={expected[F.GPON_SN]} / SN={sn}")
    else:
        add("GPON_SN_MATCHES_SN", None, "缺少 GPON_SN 或 SN")

    if F.SSID_2G in expected and F.SSID_5G in expected:
        add("SSID_5G_SUFFIX", expected[F.SSID_5G] == f"{expected[F.SSID_2G]}-5G",
            f"5G={expected[F.SSID_5G]}")
    else:
        add("SSID_5G_SUFFIX", None, "缺少 2.4G/5G SSID")

    for code, field in (("WPA_2G_LENGTH", F.WPA_2G), ("WPA_5G_LENGTH", F.WPA_5G)):
        if field in expected:
            add(code, len(expected[field]) >= 8, f"长度={len(expected[field])}")
        else:
            add(code, None, "缺少该字段")

    if F.EPON_MAC in expected and mac:
        add("EPON_MAC_MATCHES_MAC", expected[F.EPON_MAC] == normalize(F.MAC, mac),
            "EPON/LLID MAC 应与网关 MAC 一致")
    else:
        add("EPON_MAC_MATCHES_MAC", None, "缺少 EPON_MAC 或 MAC")

    return tuple(results)


def _display(field: F, value: str | None) -> str | None:
    """比对已完成；结果对象与报告理由里不得出现口令明文。"""
    if value is None or value == "" or value.startswith(READBACK_CONFLICT_PREFIX):
        return value
    return "<REDACTED>" if field in SENSITIVE_FIELDS else value


def compare(profile: VendorProfile,
            expected: Mapping[Any, Any],
            observed: Mapping[F, str]) -> ComparisonReport:
    values = _coerce(expected)
    specs: dict[F, ReadCommand] = {}
    for spec in profile.reads:
        specs.setdefault(spec.field, spec)

    comparisons: list[FieldComparison] = []
    observations: list[FieldComparison] = []
    for field in IDENTITY_FIELDS:
        if field not in values:
            continue
        want = values[field]
        got = observed.get(field)
        spec = specs.get(field)
        item = FieldComparison(field, _display(field, want), _display(field, got), "MISSING")
        if spec is None:
            item = FieldComparison(field, _display(field, want), _display(field, got), "MISSING", "该方案没有此字段的回读命令")
        elif not spec.command:
            item = FieldComparison(field, _display(field, want), _display(field, got), "MISSING",
                                   "资料未提供该项回读命令，需人工确认")
        elif got is None or got == "":
            item = FieldComparison(field, _display(field, want), _display(field, got), "MISSING", "未采集到回显")
        elif not spec.verified:
            item = FieldComparison(field, _display(field, want), _display(field, got), "UNVERIFIED",
                                   "回读命令为推测，资料未验证，不得据此判 PASS")
        elif got != want:
            item = FieldComparison(field, _display(field, want), _display(field, got), "FAIL", "回读值与工单不一致")
        else:
            item = FieldComparison(field, _display(field, want), _display(field, got), "PASS")
        comparisons.append(item)

    for field in FUNCTION_READ_FIELDS:
        if field in observed:
            observations.append(FieldComparison(field, "", observed[field], "PASS",
                                                "功能观测原始回显"))

    rules = _consistency_rules(values)
    reasons: list[str] = []
    reasons.extend(f"{item.field.value}: {item.note or item.status} "
                   f"(期望={item.expected} 回读={item.observed})"
                   for item in comparisons if item.status != "PASS")
    reasons.extend(f"规则 {rule.code}: {rule.detail}"
                   for rule in rules if rule.status == "FAIL")

    has_fail = (any(item.status == "FAIL" for item in comparisons)
                or any(rule.status == "FAIL" for rule in rules))
    has_blocked = any(item.status in {"MISSING", "UNVERIFIED"} for item in comparisons)
    verdict = "FAIL" if has_fail else ("BLOCKED" if has_blocked else "PASS")

    open_issues = tuple(issue.code for issue in SOURCE_ISSUES
                        if issue.severity == "HIGH")
    return ComparisonReport(profile.code, tuple(comparisons), rules,
                            tuple(observations), verdict, tuple(reasons), open_issues)
