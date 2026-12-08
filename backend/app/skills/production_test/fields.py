"""产测统一字段字典与规范化规则。

三套芯片方案（瑞昱 ``flash set`` / 海思 ``hi_cfm set`` / MTK ``prolinecmd``）
写的是同一批「产测标识」，只是命令族、取值格式与生效流程不同。本模块把它们
收敛成与厂商无关的逻辑字段，使判定引擎只依赖逻辑字段；新增一套方案只需要
新增一个 ``VendorProfile``，不必改动判定逻辑。

安全约定：本模块及整个 ``production_test`` 包**不内嵌任何真实登录凭据**
（telnet / WEB 账号口令）。所有取值由工单/凭据系统在执行期注入，代码只持有
字段名、格式规则与少量非敏感回显样例（样机标识仅用于离线解析回归）。
"""

from __future__ import annotations

from enum import Enum
import re


class LogicalField(str, Enum):
    """跨三套方案共用的产测标识字段。"""

    PRODUCT_CLASS = "PRODUCT_CLASS"        # 设备型号 / equipment_id / productclass
    VENDOR_ID = "VENDOR_ID"                # 厂商 ID（XPON / BTPT / HWTC）
    MANUFACTURER = "MANUFACTURER"          # TR069 厂商名
    SERIAL_NUMBER = "SERIAL_NUMBER"        # 产品 SN（ASCII）
    GPON_SN = "GPON_SN"                    # GPON SN（ASCII）
    GPON_SN_HEX = "GPON_SN_HEX"            # GPON SN（8 字节 hex，海思 auid.sn）
    MAC = "MAC"                            # 网关 MAC（12 hex）
    EPON_MAC = "EPON_MAC"                  # EPON / LLID MAC（海思）
    OUI = "OUI"                            # MAC 前 3 字节（6 hex）
    HW_VERSION = "HW_VERSION"
    SW_VERSION = "SW_VERSION"
    SW_BUILD_TIME = "SW_BUILD_TIME"
    XPON_MODE = "XPON_MODE"
    SSID_2G = "SSID_2G"
    WPA_2G = "WPA_2G"
    SSID_5G = "SSID_5G"
    WPA_5G = "WPA_5G"
    WEB_USER = "WEB_USER"
    WEB_PASSWORD = "WEB_PASSWORD"
    ADMIN_USER = "ADMIN_USER"
    ADMIN_PASSWORD = "ADMIN_PASSWORD"
    ADMIN_WEB_USER = "ADMIN_WEB_USER"      # 海思 WEB 超级用户（写入 factory.txt）
    ADMIN_WEB_PASSWORD = "ADMIN_WEB_PASSWORD"
    CUSTOMER_CODE = "CUSTOMER_CODE"        # CONFIG_NAME / customer_code / romfileselect
    PRODUCT_DATE = "PRODUCT_DATE"
    PORT_LINK = "PORT_LINK"                # 功能观测：网口速率（多行回显）
    USB_MOUNT = "USB_MOUNT"                # 功能观测：U 盘挂载点（多行回显）
    # 以下为只读观测字段：资料只给「读取」不给「写入」，不参与写入比对。
    PON_DETECT_CONTROL_FLAG = "PON_DETECT_CONTROL_FLAG"          # 瑞昱 PON 探测总开关
    PON_DETECT_AVAILABLE_GPON_FLAG = "PON_DETECT_AVAILABLE_GPON_FLAG"
    PON_DETECT_AVAILABLE_EPON_FLAG = "PON_DETECT_AVAILABLE_EPON_FLAG"
    FACTORY_INFO = "FACTORY_INFO"          # 海思 factory.txt 整份产测信息（多行回显）


#: 需要凭据系统注入、不得写入计划快照明文的字段。
SENSITIVE_FIELDS = frozenset({
    LogicalField.WEB_PASSWORD,
    LogicalField.ADMIN_PASSWORD,
    LogicalField.ADMIN_WEB_USER,
    LogicalField.ADMIN_WEB_PASSWORD,
    LogicalField.WPA_2G,
    LogicalField.WPA_5G,
})

#: 口令类字段：放宽 ``! # * + = / ? ~``，但仍禁止空格、引号、反斜杠与 shell 元字符。
#: ``$ & ; | ( ) ` < >`` 一律拒绝。
CREDENTIAL_FIELDS = frozenset({
    LogicalField.WEB_PASSWORD,
    LogicalField.ADMIN_PASSWORD,
    LogicalField.ADMIN_WEB_PASSWORD,
    LogicalField.WPA_2G,
    LogicalField.WPA_5G,
})

HEX_FIELDS = frozenset({
    LogicalField.MAC, LogicalField.EPON_MAC, LogicalField.OUI,
    LogicalField.GPON_SN_HEX,
})

#: 多行 / 只读观测字段，不参与「写入值 == 回读值」的逐字段比对。
FUNCTION_READ_FIELDS = frozenset({
    LogicalField.PORT_LINK, LogicalField.USB_MOUNT,
    LogicalField.PON_DETECT_CONTROL_FLAG,
    LogicalField.PON_DETECT_AVAILABLE_GPON_FLAG,
    LogicalField.PON_DETECT_AVAILABLE_EPON_FLAG,
    LogicalField.FACTORY_INFO,
})

#: 参与「写入后回读比对」的标识字段。
IDENTITY_FIELDS = tuple(
    field for field in LogicalField if field not in FUNCTION_READ_FIELDS
)

#: 命令注入防护：值会拼进 shell 命令，只允许安全字符，禁止空格与 shell 元字符。
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9._:%@\-]{1,64}$")
#: 口令允许常见特殊字符，但不允许空格、引号、反斜杠、反引号与 shell 元字符。
_SAFE_CREDENTIAL = re.compile(r"^[A-Za-z0-9._:%@!#*+=/?~\-]{1,64}$")
#: hex 类字段允许冒号分隔与 ``0xNN`` 字节串形式，但同样禁止 shell 元字符。
_SAFE_HEX_INPUT = re.compile(r"^[0-9A-Fa-f:xX.\-\s]{1,128}$")
_HEX_BYTES = re.compile(r"0x[0-9A-Fa-f]{2}")
_HEX_LENGTHS = {
    LogicalField.OUI: 6,
    LogicalField.MAC: 12,
    LogicalField.EPON_MAC: 12,
    LogicalField.GPON_SN_HEX: 16,
}


class UnsafeProductionValueError(ValueError):
    """工单取值包含可能改变 shell 语义的字符，拒绝生成写入命令。"""


def normalize(field: LogicalField, value: object) -> str:
    """把不同厂商的回显格式归一到统一比较形式。

    - MAC / OUI / GPON_SN_HEX：去分隔符、统一大写；
    - SN / 厂商 ID：统一大写；
    - 其余字段：去首尾空白与成对引号，保持原样（大小写敏感）。
    """
    raw = str(value).strip().strip('"').strip("'").strip()
    if field in HEX_FIELDS:
        if field == LogicalField.GPON_SN_HEX and raw.lower().startswith("0x"):
            return "".join(m[2:].upper() for m in _HEX_BYTES.findall(raw))
        return re.sub(r"[^0-9A-Fa-f]", "", raw).upper()
    if field in {LogicalField.SERIAL_NUMBER, LogicalField.GPON_SN,
                 LogicalField.VENDOR_ID, LogicalField.MANUFACTURER}:
        return raw.upper()
    return raw


def assert_safe(field: LogicalField, value: object) -> str:
    """生成命令前校验取值。

    必须先校验**原始输入**再规范化：否则 ``normalize`` 会把 ``$(...)`` 之类
    的字符悄悄洗掉，等于静默篡改工单值，比直接拒绝更危险。
    """
    raw = str(value).strip().strip('"').strip("'").strip()
    if field in HEX_FIELDS:
        pattern = _SAFE_HEX_INPUT
    elif field in CREDENTIAL_FIELDS:
        pattern = _SAFE_CREDENTIAL
    else:
        pattern = _SAFE_VALUE
    if not pattern.fullmatch(raw):
        raise UnsafeProductionValueError(
            f"{field.value}: value contains characters that are unsafe in a shell command"
        )
    normalized = normalize(field, raw)
    if field in HEX_FIELDS:
        if len(normalized) != _HEX_LENGTHS[field] or not re.fullmatch(r"[0-9A-F]+", normalized):
            raise UnsafeProductionValueError(
                f"{field.value}: expected {_HEX_LENGTHS[field]} hexadecimal characters"
            )
    return normalized


def sn_from_mac(vendor_id: str, mac: str) -> str:
    """由厂商前缀与 MAC 推导产品 SN。

    三套资料中的样例均满足 ``SN = <4 字母厂商码> + MAC 的第 3~6 字节``：
    ``60D2DD91C1E6`` + ``XPON`` -> ``XPONDD91C1E6``。用于检查工单取值一致性，
    不用于自动生成取值（客户可另有编码规则）。
    """
    compact = normalize(LogicalField.MAC, mac)
    if len(compact) != 12:
        raise UnsafeProductionValueError("MAC must be 12 hexadecimal characters")
    return f"{vendor_id.upper()}{compact[4:]}"


def gpon_sn_hex_from_mac(vendor_id: str, mac: str) -> str:
    """由厂商前缀与 MAC 推导 GPON SN 的 8 字节形式（海思 auid.sn）。"""
    compact = normalize(LogicalField.MAC, mac)
    if len(compact) != 12 or len(vendor_id) != 4:
        raise UnsafeProductionValueError("MAC/vendor prefix invalid for GPON SN derivation")
    vendor_bytes = vendor_id.upper().encode("ascii").hex().upper()
    return f"{vendor_bytes}{compact[4:]}"


def oui_from_mac(mac: str) -> str:
    return normalize(LogicalField.MAC, mac)[:6]
