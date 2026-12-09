"""产测表单 -> 写入计划（纯逻辑，可离线单测，不含任何设备 I/O）。

操作者选一套方案并填 **7 项必填**：SN / MAC / SSID 2.4G / SSID 5G /
厂商 ID / 客户代码 / **型号**；另可**选填两组账号口令**：普通 WEB 账号+口令、
超级账号+口令（必须成对填写，留空则保持设备现值、不下发口令类命令）。
本模块把 ``VendorProfile`` 的写入模板展开成逐条命令：

* 2.4G 与 5G SSID **各自独立填写**：客户常定制 5G 名称，不再由 2.4G 自动加
  ``-5G`` 后缀；厂商 ID、型号也由操作者填写，不再由 SN / MAC 推导；
* 型号在瑞昱方案里对应 3 个物理键（PRODUCTCLASS / GPON_ONU_MODEL /
  EPON_EXTONU_MODEL），会逐键写入、逐键回读比对；
* 账号口令只在 **Workbench 进程内存**里参与命令渲染与回读比对；审核弹窗、
  结果表、SSE 广播、日志、审计、证据一律显示 ``<REDACTED>``；
* 其余字段（版本 / WPA / 海思 factory.txt 超级 WEB 账号）**保持设备现值**，
  不下发、不编造；
* ``default cs`` / ``reboot`` / ``restore`` 等生效类命令只作为提示，不自动执行；
  由独立的「恢复出厂」按钮经按钮审核后下发（真机实测 reboot 后可能失联 >5 分钟）；
  「重启（reboot）」按钮同样走按钮审核，命令按方案资料取、缺失回退通用 ``reboot``，
  下发后由后台线程自动重连确认；
* 每条写入命令都带自己的回读命令，写后逐键比对；模板保留下来用于按基线回滚。

安全红线：用户输入先按 ``fields.assert_safe`` 校验原始值再规范化；渲染后的
命令禁止 shell 元字符；敏感字段不进入任何对外可读的快照；计划不含凭据引用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from app.skills.production_test.engine import CREDENTIAL_PLACEHOLDER, build_context
from app.skills.production_test.fields import (
    SENSITIVE_FIELDS,
    LogicalField as F,
    assert_safe,
    normalize,
)
from app.skills.production_test.profiles import get_profile, list_profiles

LABELS = {
    "sn": "SN", "mac": "MAC", "ssid": "SSID 2.4G", "ssid_5g": "SSID 5G",
    "vendor_id": "厂商 ID", "customer_code": "客户代码", "model": "型号",
    "auid_sn": "auid.sn",
    "web_user": "普通用户名", "web_password": "普通用户口令",
    "admin_user": "超级用户名", "admin_password": "超级用户口令",
}
FORM_FIELDS = {
    "sn": F.SERIAL_NUMBER,
    "mac": F.MAC,
    "ssid": F.SSID_2G,
    "ssid_5g": F.SSID_5G,
    "vendor_id": F.VENDOR_ID,
    "customer_code": F.CUSTOMER_CODE,
    "model": F.PRODUCT_CLASS,
    "auid_sn": F.GPON_SN_HEX,
    "web_user": F.WEB_USER,
    "web_password": F.WEB_PASSWORD,
    "admin_user": F.ADMIN_USER,
    "admin_password": F.ADMIN_PASSWORD,
}

#: 7 项必填；其余 4 个账号口令为可选组，留空即「保持设备现值」。
REQUIRED_KEYS = ("sn", "mac", "ssid", "ssid_5g", "vendor_id",
                 "customer_code", "model")
#: 账号与口令必须成对，避免只改用户名不改口令导致设备锁死。
CREDENTIAL_GROUPS = (
    ("web_user", "web_password"),
    ("admin_user", "admin_password"),
)
CREDENTIAL_KEYS = tuple(key for group in CREDENTIAL_GROUPS for key in group)

#: 允许由表单驱动的字段：必填输入 + 可选账号口令 + 由它们派生的「同一事实的不同写法」。
TARGET_FIELDS = frozenset({
    F.SERIAL_NUMBER, F.GPON_SN, F.MAC, F.OUI, F.EPON_MAC, F.GPON_SN_HEX,
    F.SSID_2G, F.SSID_5G, F.CUSTOMER_CODE, F.VENDOR_ID, F.PRODUCT_CLASS,
    F.MANUFACTURER, F.WEB_USER, F.WEB_PASSWORD, F.ADMIN_USER, F.ADMIN_PASSWORD,
})

_PLACEHOLDER = re.compile(r"\{([A-Z][A-Z0-9_]*)\}")
_UNSAFE_COMMAND = re.compile(r"[;`$()|><\n\r\\]")
_UNSAFE_ROLLBACK_VALUE = re.compile(r"[;`$()|><\n\r\\'\"]")
_FLASH_SET = re.compile(r"^flash set ([A-Z][A-Z0-9_]*) ")


class FormError(ValueError):
    """表单取值不合法或无法生成安全的写入计划。"""


@dataclass(frozen=True)
class FormStep:
    field: str
    template: str
    placeholder: str
    command: str
    target_value: str          # 命令里实际写入的值（回滚时按此替换）
    expected: str              # 规范化后的期望值（写后回读比对）
    read_command: str
    read_extract: str
    note: str
    sensitive: bool = False    # 口令类字段：对外展示一律脱敏

    def masked_command(self) -> str:
        """把模板里的敏感值换成 <REDACTED>，绝不外泄操作者填写的口令。"""
        if not self.sensitive:
            return self.command
        return self.template.replace("{" + self.placeholder + "}", "<REDACTED>")

    def masked_rollback_command(self) -> str:
        if not self.sensitive:
            return ""
        return self.template.replace("{" + self.placeholder + "}", "<REDACTED>")

    def display_value(self, value: str) -> str:
        """结果表里的期望值/回读值脱敏（比对仍用内存中的真实值）。"""
        return "<REDACTED>" if self.sensitive else value

    def rollback_command(self, baseline_raw: str) -> str:
        """把模板里的目标值换成写入前采集到的基线值。"""
        if not baseline_raw or _UNSAFE_ROLLBACK_VALUE.search(baseline_raw):
            raise FormError("基线值含非法字符，拒绝生成不安全的回滚命令")
        command = self.template.replace("{" + self.placeholder + "}", baseline_raw)
        if _UNSAFE_COMMAND.search(command):
            raise FormError("回滚命令含不安全字符，已拒绝")
        return command

    def as_dict(self) -> dict[str, str]:
        return {
            "field": self.field, "command": self.masked_command(),
            "target": self.display_value(self.target_value),
            "read": self.read_command or "（资料未给出回读命令）",
            "note": self.note,
        }


@dataclass(frozen=True)
class FormPlan:
    profile_code: str
    profile_name: str
    command_family: str
    inputs: dict[str, str]
    derived: dict[str, str]
    steps: tuple[FormStep, ...]
    skipped: tuple[str, ...]
    commit_hint: tuple[str, ...]
    quirks: tuple[str, ...]
    credentials_included: bool = False
    #: ``(写入步骤序号, 固定命令)``：资料给出的前置命令，按序号交错下发。
    #: 序号等于「它前面已生成的写入步骤数」，因此会在对应写入命令之前执行。
    pre_steps: tuple[tuple[int, str], ...] = ()

    @property
    def commands(self) -> tuple[str, ...]:
        return tuple(item.command for item in self.steps)

    def preview(self) -> dict[str, Any]:
        """供人工审核的摘要；只含操作者自己填写的值与派生值，口令一律脱敏。"""
        return {
            "产测方案": f"{self.profile_code} / {self.profile_name}",
            "命令族": self.command_family,
            "SN": self.inputs["sn"],
            "MAC": self.inputs["mac"],
            "SSID 2.4G": self.inputs["ssid"],
            "SSID 5G": self.inputs["ssid_5g"],
            "厂商 ID": self.inputs["vendor_id"],
            "客户代码": self.inputs["customer_code"],
            "型号": self.inputs["model"],
            "账号口令": ("已填写普通 / 超级账号口令；审核与结果中一律 <REDACTED>"
                     if self.credentials_included
                     else "留空，保持设备现值（不下发任何口令类命令）"),
            "自动派生": "  |  ".join(f"{k}={v}" for k, v in self.derived.items()),
            "写入条数": str(len(self.steps)),
            "前置命令": f"{len(self.pre_steps)} 条（资料固定值，不含工单输入；见审核清单）",
            "保持不变": f"{len(self.skipped)} 条（版本 / WPA / 未填写的账号口令等不下发）",
            "生效步骤": "；".join(self.commit_hint) + "（不自动执行；请用『恢复出厂』按钮审核后下发）",
            "风险": "改写设备标识；写入后请核对结果表，必要时重新生成计划覆盖",
        }


def profile_options() -> list[dict[str, str]]:
    return [{"code": p.code, "name": p.name, "family": p.command_family}
            for p in list_profiles()]


def clean_form(raw: Mapping[str, Any]) -> dict[str, str]:
    """逐项校验：先校验原始输入，再规范化（顺序不能反，防止注入被静默洗掉）。

    7 项必填；账号口令为可选组，但同一组的用户名与口令必须同时提供。
    """
    result: dict[str, str] = {}
    for key, field in FORM_FIELDS.items():
        value = str(raw.get(key, "")).strip()
        if key not in REQUIRED_KEYS and not value:
            continue
        if not value:
            raise FormError(f"缺少 {LABELS[key]}")
        try:
            result[key] = assert_safe(field, value)
        except ValueError as exc:
            raise FormError(f"{LABELS[key]} 不合法：{exc}") from exc
    for user_key, password_key in CREDENTIAL_GROUPS:
        if (user_key in result) != (password_key in result):
            raise FormError(
                f"{LABELS[user_key]} 与 {LABELS[password_key]} 必须成对填写，"
                "或都留空以保持设备现值"
            )
    return result


def _read_spec(profile: Any, field: F, command: str) -> tuple[str, str]:
    # 瑞昱 flash get 逐键回读已由真机验证，可覆盖同一逻辑字段写在多个键上的情况。
    hit = _FLASH_SET.match(command)
    if hit:
        return f"flash get {hit.group(1)}", "equals"
    for spec in profile.reads:
        if spec.field == field:
            return spec.command, spec.extract
    return "", "raw"


def build_plan(profile_code: str, raw: Mapping[str, Any]) -> FormPlan:
    profile = get_profile(profile_code)
    form = clean_form(raw)
    expected: dict[F, str] = {
        F.SERIAL_NUMBER: form["sn"],
        F.MAC: form["mac"],
        F.SSID_2G: form["ssid"],
        F.SSID_5G: form["ssid_5g"],
        F.VENDOR_ID: form["vendor_id"],
        F.CUSTOMER_CODE: form["customer_code"],
        F.PRODUCT_CLASS: form["model"],
        # 海思 sysinfo.manufacturer 与 vendor_id 是同一个厂商 ID 的两处写入。
        F.MANUFACTURER: form["vendor_id"],
    }
    # auid.sn 允许与「厂商 ID + MAC」派生值不同：填了就用操作者给的值覆盖派生。
    if "auid_sn" in form:
        expected[F.GPON_SN_HEX] = form["auid_sn"]
    for key in CREDENTIAL_KEYS:
        if key in form:
            expected[FORM_FIELDS[key]] = form[key]

    # 表单通道：口令保留在进程内存里用于渲染命令，绝不进入对外快照。
    ctx = build_context(expected, profile, inject_sensitive=True)
    if F.GPON_SN_HEX in expected:
        compact = normalize(F.GPON_SN_HEX, expected[F.GPON_SN_HEX])
        ctx["GPON_SN_HEX_BYTES"] = " ".join(
            f"0x{compact[i:i + 2]}" for i in range(0, len(compact), 2))
    derived = {
        key: ctx[key]
        for key in ("GPON_SN", "OUI", "EPON_MAC", "MAC_COLON",
                    "GPON_SN_HEX_BYTES", "MANUFACTURER")
        if key in ctx and ctx[key]
    }

    steps: list[FormStep] = []
    skipped: list[str] = []
    pre_steps: list[tuple[int, str]] = []
    pending_pre: list[str] = []
    for step in profile.writes:
        if step.field is None:
            # 资料固定前置命令（echo factory.txt / 补 customer_code 节点）：绑定到
            # 紧随其后的写入步骤；该写入被跳过时一并跳过，避免「没写超级账号却仍
            # 往 factory.txt 追加行」。
            # 单行 PRE_WRITE 允许携带 ``{占位符}``：模板里的账号口令位必须由现场
            # 表单填写值渲染，绝不允许占位符原样下发到真机。占位符缺值、或渲染出
            # shell 元字符时一律跳过并记入 skipped，不把半成品塞进计划。
            if not (step.phase == "PRE_WRITE" and step.command.strip()
                    and "\n" not in step.command):
                skipped.append("固定前置步骤: 多行，未纳入表单计划")
                continue
            names = _PLACEHOLDER.findall(step.command)
            absent = [name for name in names
                      if name not in ctx or not ctx[name]]
            if absent:
                skipped.append(
                    "固定前置步骤: 占位符 "
                    + ",".join(absent)
                    + " 未填写，已跳过"
                )
                continue
            if any(_UNSAFE_ROLLBACK_VALUE.search(ctx[name]) for name in names):
                skipped.append("固定前置步骤: 渲染值含不安全字符，已跳过")
                continue
            text = step.command.format(**ctx) if names else step.command
            pending_pre.append(text.strip())
            continue
        waiting = pending_pre
        pending_pre = []
        if step.field not in TARGET_FIELDS:
            skipped.append(f"{step.field.value}: 非表单字段，保持设备现值")
            continue
        names = _PLACEHOLDER.findall(step.command)
        if len(names) != 1 or names[0] not in ctx or not ctx[names[0]]:
            skipped.append(f"{step.field.value}: 未填写 / 缺少可用取值，保持设备现值")
            continue
        if CREDENTIAL_PLACEHOLDER in step.command:
            raise FormError(f"{step.field.value}: 敏感字段命令不得进入表单计划")
        command = step.command.format(**ctx)
        if _UNSAFE_COMMAND.search(command):
            raise FormError(f"{step.field.value}: 命令含不安全字符")
        for text in waiting:
            pre_steps.append((len(steps), text))
        target_value = ctx[names[0]]
        read_command, read_extract = _read_spec(profile, step.field, command)
        steps.append(FormStep(
            field=step.field.value,
            template=step.command,
            placeholder=names[0],
            command=command,
            target_value=target_value,
            expected=normalize(step.field, target_value),
            read_command=read_command,
            read_extract=read_extract,
            note=step.note,
            sensitive=step.field in SENSITIVE_FIELDS,
        ))
    if not steps:
        raise FormError(f"{profile.code}: 没有可由表单驱动的写入命令")

    return FormPlan(
        profile_code=profile.code,
        profile_name=profile.name,
        command_family=profile.command_family,
        inputs=form,
        derived=derived,
        steps=tuple(steps),
        skipped=tuple(skipped),
        commit_hint=tuple(item.command for item in profile.commit),
        quirks=tuple(profile.quirks),
        credentials_included=any(key in form for key in CREDENTIAL_KEYS),
        pre_steps=tuple(pre_steps),
    )


def extract_readback(raw: str, mode: str) -> str:
    """最小化回显提取（避免 GUI 进程加载判定引擎）。

    ``raw`` 模式额外兼容 ``key=value`` / ``key: value``：海思/MTK 资料里
    部分回读命令只标了默认 raw，若整行原样交给 ``normalize``，键名里的
    字母（如 gateway_mac 中的 a/c/e）会被当成 hex 混进 MAC，造成假 FAIL。
    纯值行（含无空格冒号 MAC）保持原样。
    """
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
    if "=" in line:
        return line.split("=", 1)[1].strip()
    if ": " in line:
        return line.rsplit(": ", 1)[-1].strip()
    return line


# -- 功能测试框：语音 / 按键 / 指示灯 / USB -------------------------------
#: 页面四个测试框的固定顺序；资料层里还有 VERSION / PORT_LINK 等附加检查，
#: 不占桌面框位，继续由终端快捷指令与 Profile.reads 覆盖。
FUNCTION_TEST_ORDER = (
    ("VOICE", "语音测试"),
    ("BUTTON", "按键测试"),
    ("LED", "指示灯测试"),
    ("USB", "USB 测试"),
)
FUNCTION_TEST_KEYS = frozenset(key for key, _ in FUNCTION_TEST_ORDER)
FUNCTION_TEST_PHASES = frozenset({"start", "stop", "restore"})


def functional_catalog() -> dict[str, Any]:
    """构建三套方案 × 四个测试框的只读视图，供页面直接渲染。

    命令全部来自 ``VendorProfile.functional``（资料层已审核），这里不引入
    任何新命令；``start`` 是开始动作，``cleanup`` 是结束 / 复位动作。
    """
    out: dict[str, Any] = {}
    for profile in list_profiles():
        checks = {item.code: item for item in profile.functional}
        tests: list[dict[str, Any]] = []
        for key, label in FUNCTION_TEST_ORDER:
            item = checks.get(key)
            tests.append({
                "key": key,
                "label": label,
                "start": list(item.commands) if item else [],
                "stop": list(item.cleanup) if item else [],
                "restore": list(item.restore) if item else [],
                "mode": item.verdict if item else "OPERATOR_CONFIRM",
                "signal": item.expected_signal if item else "",
                "note": item.note if item else "",
                "source": item.source if item else "",
                "available": item is not None,
            })
        out[profile.code] = {"name": profile.name, "tests": tests}
    return out


def functional_commands(code: str, key: str, phase: str) -> tuple[str, ...]:
    """服务端下发功能测试命令的**唯一**来源。

    前端只传方案 code / 测试 key / 阶段，命令重新从已审核 Profile 查表，
    绝不执行前端传来的命令字符串；未知组合一律拒绝。
    """
    if phase not in FUNCTION_TEST_PHASES or key not in FUNCTION_TEST_KEYS:
        raise ValueError(f"未知的功能测试阶段或项目：{phase}/{key}")
    profile = get_profile(code)
    checks = {item.code: item for item in profile.functional}
    item = checks.get(key)
    if item is None:
        raise LookupError(f"方案 {code} 的资料里没有 {key} 测试命令")
    if phase == "start":
        commands = item.commands
    elif phase == "stop":
        commands = item.cleanup
    else:
        commands = item.restore
    return tuple(text.strip() for text in commands if text.strip())


#: 「设备重启」回退命令：方案资料未给出 reboot 时使用通用写法。
REBOOT_FALLBACK = "reboot"
#: 只认资料里独立的 reboot 条目（``reboot`` / ``reboot -f``），其它命令一律不匹配。
_REBOOT_STEP = re.compile(r"^reboot(?:\s|$)")
#: 命令里出现 shell 元字符即视为不安全，不允许下发。
_REBOOT_UNSAFE = re.compile(r"[;`$()|><\n\r\\]")


def reboot_command(profile: Any) -> tuple[str, str]:
    """取该方案资料的「设备重启」命令，返回 ``(命令, 来源说明)``。

    三套方案的资料写法不同：瑞昱在 ``commit`` 末尾、海思在 ``factory_mode``
    序列里都写了 ``reboot``；MTK 资料未给 reboot，回退通用 ``reboot``。
    命令只从已审核 ``VendorProfile`` 的条目里取，绝不接受前端传入的字符串。
    """
    for group, group_name in ((profile.factory_mode, "factory_mode 序列"),
                              (profile.pre_write, "写入前置序列"),
                              (profile.writes, "写入序列"),
                              (profile.commit, "生效序列")):
        for step in group:
            text = (step.command or "").strip()
            if not text or _REBOOT_UNSAFE.search(text) or not _REBOOT_STEP.match(text):
                continue
            note = step.note or "资料 reboot 条目"
            return text, f"{group_name}：{note}"
    return REBOOT_FALLBACK, "方案资料未提供 reboot，回退通用 reboot"


def read_catalog() -> dict[str, Any]:
    """三套方案的读取指令目录，供「终端操控」的读取指令折叠表渲染。

    命令全部来自已审核 ``VendorProfile.reads``；页面只展示与执行，不允许前端
    传任意命令字符串。每条只带本方案自己的命令，页面不得再拼接跨方案
    「常用指令」，否则切换方案后会串台。

    - ``verified=False``：资料未验证，页面标注「资料未验证」，不得据此判 PASS；
    - ``command`` 为空字符串：资料该项留空（如 MTK 读取普通用户名），
      页面显示「资料未提供，待补」且不提供执行按钮。
    """
    out: dict[str, Any] = {}
    for profile in list_profiles():
        reads = [{"field": spec.field.value,
                  "command": spec.command,
                  "verified": spec.verified}
                 for spec in profile.reads]
        out[profile.code] = {
            "name": profile.name,
            "reads": reads,
            "count": len(reads),
            "pending": sum(1 for item in reads if not item["command"]),
        }
    return out
