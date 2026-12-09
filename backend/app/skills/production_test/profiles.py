"""三套产测指令的声明式 Profile（资料层）。

对应资料（只读来源；代码内只保留字段结构与少量非敏感回显样例，
不复制资料里的 telnet / WEB 登录凭据）：
  - 瑞昱：``D:/Desktop/产测/瑞昱产测指令.txt``、``1-3-7系列复制.txt``
  - 海思：``D:/Desktop/产测/海思产测指令_260627(1).txt``、``海思PON-AX3000产测命令.txt``
  - MTK ：``D:/Desktop/MTK/M851/MTK产测读取指令_M851.txt``、``MTK-PON-M851产测.txt``、``851产测.txt``

一个 Profile = 一套芯片方案的「怎么连、怎么写、怎么生效、怎么读回、怎么做功能检查」。
判定逻辑（``engine.py``）与主线平台都与厂商无关；加第四套方案只需在此新增一个
Profile 并注册，不需要改判定引擎、skill_catalog 或 skill_execution。

状态说明：本层是**可离线验证的资料层**，尚未注册为可执行 ``SkillPackage``。
原因见 ``SOURCE_ISSUES`` 与包 ``__init__`` 文档：ONU 本地 shell 通道、工单期望值
来源、瑞昱回读命令三项尚未拍板，注册一个跑不动的包会制造假闭环。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from app.skills.production_test.fields import LogicalField as F


@dataclass(frozen=True)
class CommandStep:
    """一条产测命令。``when`` 非空表示条件步骤，执行前需人工确认是否适用。"""

    command: str
    phase: str                              # PRE_WRITE / WRITE / COMMIT
    field: F | None = None
    requires_approval: bool = True
    when: str = ""
    note: str = ""


@dataclass(frozen=True)
class ReadCommand:
    """一条回读命令及其回显提取规则。

    ``verified=False`` 表示该命令并非资料给出、而是按命令族推测，回读结果只能
    标记为 UNVERIFIED，不得据此判定 PASS（防止「假验收」）。
    """

    field: F
    command: str
    extract: str = "raw"                    # raw / colon / equals / hex_bytes / multiline
    verified: bool = True
    sample: str | None = None               # 资料里给出的返回值样例


@dataclass(frozen=True)
class FunctionalCheck:
    """产测工位的功能检查项。

    ``verdict=OPERATOR_CONFIRM`` 表示资料中的判定依赖人眼/人耳（灯亮、铃响、
    按键打印），在 HYBRID 半自动模式下由人工确认，平台只负责发命令与采集回显。
    """

    code: str
    label: str
    commands: tuple[str, ...]               # 「开始测试」动作，逐条下发
    verdict: str                            # OPERATOR_CONFIRM / MACHINE
    expected_signal: str
    note: str = ""
    #: 「结束 / 复位」动作：start 与 stop 必须拆成两个按钮，
    #: 否则点「开始」会立刻复位，测试观察不到。
    cleanup: tuple[str, ...] = ()
    restore: tuple[str, ...] = ()           # 独立的「恢复正常」动作（目前仅瑞昱 LED）
    source: str = ""                        # 命令来源资料文件名，页面可核对


@dataclass(frozen=True)
class VendorProfile:
    code: str
    name: str
    models: tuple[str, ...]
    credential_ref: str                     # keyring 引用；代码内禁止明文口令
    command_family: str
    pre_write: tuple[CommandStep, ...]
    writes: tuple[CommandStep, ...]
    commit: tuple[CommandStep, ...]
    reads: tuple[ReadCommand, ...]
    functional: tuple[FunctionalCheck, ...]
    quirks: tuple[str, ...] = ()
    #: 方案固有的「进入产测模式」动作（含 reboot）。只在操作者点独立按钮时执行，
    #: 不自动嵌入写入 / 功能测试流程；为空表示该方案无需该步骤。
    factory_mode: tuple[CommandStep, ...] = ()
    #: 方案固有取值（同一逻辑字段在不同芯片方案里写法不同，不应由工单提供）。
    #: 约定为只读；工单若显式给出同名字段则以工单为准。
    fixed_values: Mapping[str, str] = field(default_factory=dict)

    @property
    def all_steps(self) -> tuple[CommandStep, ...]:
        return self.pre_write + self.writes + self.commit

    @property
    def unverified_reads(self) -> tuple[F, ...]:
        return tuple(item.field for item in self.reads if not item.verified)


def _w(template: str, field: F | None = None, note: str = "") -> CommandStep:
    return CommandStep(template, "WRITE", field, True, "", note)


def _pre(template: str, when: str = "", note: str = "") -> CommandStep:
    return CommandStep(template, "PRE_WRITE", None, True, when, note)


def _commit(template: str, note: str = "") -> CommandStep:
    return CommandStep(template, "COMMIT", None, True, "", note)


# -- 瑞昱（Realtek）：flash set / flash default cs / reboot ------------------
REALTEK = VendorProfile(
    code="REALTEK",
    name="瑞昱方案产测",
    models=("9617C", "9607C_FQ", "07DQ", "1-3-7 系列", "UN-G728AX",
            "UN-WIFI5"),  # UN-WIFI5 为 2026-11-28 真机实测机型
    credential_ref="keyring://production-test/realtek/telnet",
    command_family="flash set",
    pre_write=(
        _pre("flash set PON_DETECT_CONTROL_FLAG 1",
             when="仅 9617C / 9607C_FQ / 07DQ 等需开启 XPON 的型号",
             note="3 条 PON_DETECT 命令须同时设置，缺一可能导致 PON 模式不生效"),
        _pre("flash set PON_DETECT_AVAILABLE_GPON_FLAG 1",
             when="同上"),
        _pre("flash set PON_DETECT_AVAILABLE_EPON_FLAG 1",
             when="同上"),
    ),
    writes=(
        _w("flash set XPON_MODE {XPON_MODE}", F.XPON_MODE),
        _w("flash set HW_SERIAL_NO {SERIAL_NUMBER}", F.SERIAL_NUMBER),
        _w("flash set HW_CWMP_MANUFACTURER {VENDOR_ID}", F.VENDOR_ID),
        _w("flash set ELAN_MAC_ADDR {MAC}", F.MAC, "资料为无冒号 12 位大写 hex"),
        _w("flash set GPON_SN {GPON_SN}", F.GPON_SN),
        _w('flash set HW_CWMP_PRODUCTCLASS "{PRODUCT_CLASS}"', F.PRODUCT_CLASS),
        _w('flash set GPON_ONU_MODEL "{PRODUCT_CLASS}"', F.PRODUCT_CLASS),
        _w('flash set EPON_EXTONU_MODEL "{PRODUCT_CLASS}"', F.PRODUCT_CLASS),
        _w("flash set PON_VENDOR_ID {VENDOR_ID}", F.VENDOR_ID),
        _w("flash set NORMAL_NAME {WEB_USER}", F.WEB_USER),
        _w("flash set NORMAL_PASSWORD {WEB_PASSWORD}", F.WEB_PASSWORD),
        _w("flash set SUPER_NAME {ADMIN_USER}", F.ADMIN_USER),
        _w("flash set SUPER_PASSWORD {ADMIN_PASSWORD}", F.ADMIN_PASSWORD),
        _w("flash set HW_HWVER {HW_VERSION}", F.HW_VERSION),
        _w("flash set DEFAULT_WLAN_SSID {SSID_2G}", F.SSID_2G),
        _w("flash set DEFAULT_WLAN_WPAKEY {WPA_2G}", F.WPA_2G),
        _w("flash set DEFAULT_WLAN_SSID_5G {SSID_5G}", F.SSID_5G),
        _w("flash set DEFAULT_WLAN_WPAKEY_5G {WPA_5G}", F.WPA_5G),
        _w("flash set CONFIG_NAME {CUSTOMER_CODE}", F.CUSTOMER_CODE,
           "资料出现 factory / C11470-03 / C38763-03 三种取值，必须按工单注入"),
    ),
    commit=(
        _commit("flash default cs", "恢复出厂使写入生效"),
        _commit("reboot", "重启后回读校验；重启期间设备不可达，需等待与重连"),
    ),
    reads=(
        # 2026-11-28 真机实测（RTK_GW / V2.2.0-260430，telnet 192.168.1.1）：
        #  * flash get <MIB-NAME> [...] 对所有键通用，且支持一次多键；
        #  * 回显为逐行 KEY=VALUE；不存在的键返回空行而非报错；
        #  * MAC 回显为小写，由 fields.normalize 统一大写后比对；
        #  * 必须先 su - 取得 root，否则 /dev/voip/mgr 报 Permission denied；
        #  * 回读取 flash get（当前值），flash get_def 是编译期出厂默认，不可混用。
        # 真机实际标识（MAC/SN/口令）刻意不写入本仓库。
        #
        # 顺序与条数严格取自《读取指令更新.txt》瑞昱段（共 23 条，由上到下）：
        # 版本 → 3 条 PON 探测标志 → XPON 模式 → SN / 厂商 / MAC / GPON_SN →
        # 型号三键 → 厂商 ID → 普通账号双键 → 超级账号双键 → 硬件版本 →
        # 2.4G / 5G SSID 与口令四键 → 客户代码。不要再往里塞其它方案的命令。
        ReadCommand(F.SW_VERSION, "cat /etc/version", "raw", True),
        # 3 条 PON_DETECT 资料已给命令，但真机（RTX_GW）flash get 返回空行，
        # 键名/适用性仍待确认，故标 verified=False，页面按「资料未验证」展示，
        # 不得据此判 PASS。
        ReadCommand(F.PON_DETECT_CONTROL_FLAG, "flash get PON_DETECT_CONTROL_FLAG",
                    "equals", False),
        ReadCommand(F.PON_DETECT_AVAILABLE_GPON_FLAG,
                    "flash get PON_DETECT_AVAILABLE_GPON_FLAG", "equals", False),
        ReadCommand(F.PON_DETECT_AVAILABLE_EPON_FLAG,
                    "flash get PON_DETECT_AVAILABLE_EPON_FLAG", "equals", False),
        ReadCommand(F.XPON_MODE, "flash get XPON_MODE", "equals", True),
        ReadCommand(F.SERIAL_NUMBER, "flash get HW_SERIAL_NO", "equals", True),
        ReadCommand(F.VENDOR_ID, "flash get HW_CWMP_MANUFACTURER", "equals", True),
        ReadCommand(F.MAC, "flash get ELAN_MAC_ADDR", "equals", True),
        ReadCommand(F.GPON_SN, "flash get GPON_SN", "equals", True),
        ReadCommand(F.PRODUCT_CLASS, "flash get HW_CWMP_PRODUCTCLASS", "equals", True),
        ReadCommand(F.PRODUCT_CLASS, "flash get GPON_ONU_MODEL", "equals", True),
        ReadCommand(F.PRODUCT_CLASS, "flash get EPON_EXTONU_MODEL", "equals", True),
        ReadCommand(F.VENDOR_ID, "flash get PON_VENDOR_ID", "equals", True),
        ReadCommand(F.WEB_USER, "flash get NORMAL_NAME", "equals", True),
        ReadCommand(F.WEB_PASSWORD, "flash get NORMAL_PASSWORD", "equals", True),
        ReadCommand(F.ADMIN_USER, "flash get SUPER_NAME", "equals", True),
        ReadCommand(F.ADMIN_PASSWORD, "flash get SUPER_PASSWORD", "equals", True),
        ReadCommand(F.HW_VERSION, "flash get HW_HWVER", "equals", True),
        ReadCommand(F.SSID_2G, "flash get DEFAULT_WLAN_SSID", "equals", True),
        ReadCommand(F.WPA_2G, "flash get DEFAULT_WLAN_WPAKEY", "equals", True),
        ReadCommand(F.SSID_5G, "flash get DEFAULT_WLAN_SSID_5G", "equals", True),
        ReadCommand(F.WPA_5G, "flash get DEFAULT_WLAN_WPAKEY_5G", "equals", True),
        ReadCommand(F.CUSTOMER_CODE, "flash get CONFIG_NAME", "equals", True),
    ),
    functional=(
        FunctionalCheck("VOICE", "语音振铃", ("mpring 0 1",), "OPERATOR_CONFIRM",
                        "人工确认听筒振铃；结束时执行 mpring 0 0",
                        cleanup=("mpring 0 0",), source="瑞昱产测指令.txt"),
        FunctionalCheck("BUTTON", "按键",
                        ("consoleset on", "echo btn_test 1 > /var/run/systemd.fifo"),
                        "MACHINE",
                        "依次按下 WPS / WIFI / Reset；结束时读回显，三行 "
                        "WPS / WIFI / Reset Button success! 齐全自动 PASS，缺一自动 FAIL",
                        cleanup=("consoleset off",), source="瑞昱产测指令.txt"),
        FunctionalCheck("LED", "指示灯", ("mpctl led on",), "OPERATOR_CONFIRM",
                        "人工确认全亮 / 全灭 / 恢复正常逻辑；三个动作各自单独下发",
                        cleanup=("mpctl led off",), restore=("mpctl led restore",),
                        source="瑞昱产测指令.txt"),
        FunctionalCheck("USB", "USB 口识别", ("ls mnt",), "MACHINE", "回显中出现 U 盘挂载目录",
                        source="瑞昱产测指令.txt"),
        FunctionalCheck("VERSION", "版本与编译时间", ("cat /etc/version",), "MACHINE",
                        "回显可读取版本信息，作为证据留存", source="瑞昱产测指令.txt"),
    ),
    quirks=(
        "写入后必须 flash default cs + reboot 才生效，回读须在重启完成后进行",
        "3 条 PON_DETECT 为型号相关条件命令，不能无条件下发；本机 flash get 三键返回空，需确认键名/适用性",
        "回读已由 2026-11-28 真机验证：flash get <KEY> 通用、回显 KEY=VALUE、支持一次多键",
        "telnet 登录为 uid=1(useradmin)，必须先 su - 取得 root 才能执行 flash（本机免密，属固件安全缺口）",
        "flash get 读当前配置，flash get_def 读编译期出厂默认（如 ELAN_MAC_ADDR 为芯片原厂值），两者不可混用",
        "2026-11-28 带审批写入实测：flash set 写 hs 区且即时生效；flash default cs 只重置 cs 区（609 键，含 LAN_IP_ADDR/LAN_DHCP/WAN_MODE），不冲掉 hs 区产测值；reboot 后写入值仍保留（H1 成立）",
        "cs 区含管理 IP 与 DHCP 开关，执行 flash default cs 后设备可能换 IP / telnet 失联；回滚须按 flash all cs 全量基线逐键恢复",
        "实测 reboot 后首次 telnet 恢复耗时 >5 分钟、第二次约 1m45s；Runner 重连窗口不能按常规 60~180s 设计",
        "写入实测只改 HW_HWVER 单键并已回滚至 V1.0，全量基线复核一致；未触碰 MAC/SN/口令/SSID",
        "回显 MAC 为小写，SSID 等大小写可能与工单不同，统一由 fields.normalize 归一后比对",
    ),
    fixed_values={"XPON_MODE": "1"},
)


# -- 海思（HiSilicon）：hi_cfm set / board+config / test restore -------------
HISILICON = VendorProfile(
    code="HISILICON",
    name="海思 AX3000 方案产测",
    models=("AX3000", "PON-AX3000", "GLS-9623", "T5311H72"),
    credential_ref="keyring://production-test/hisilicon/telnet",
    command_family="hi_cfm set",
    # 进入产测模式改为独立按钮（factory_mode），不自动嵌进写入流程；
    # 写入序列中的固定前置命令（echo factory.txt / 补 customer_code 节点）
    # 以 field=None 的 PRE_WRITE 步骤排在对应写入命令之前，由表单计划按位置下发。
    pre_write=(),
    writes=(
        _w("hi_cfm set sysinfo.equipment_id {PRODUCT_CLASS}", F.PRODUCT_CLASS),
        _w("hi_cfm set sysinfo.vendor_id {VENDOR_ID}", F.VENDOR_ID),
        _w("hi_cfm set sysinfo.manufacturer {MANUFACTURER}", F.MANUFACTURER),
        _w("hi_cfm set sysinfo.hw_version {HW_VERSION}", F.HW_VERSION),
        _w("hi_cfm set sysinfo.gateway_mac {MAC_COLON}", F.MAC,
           "资料要求带冒号，与瑞昱的无冒号格式不同"),
        _w("hi_cfm set sysinfo.llid0_mac {MAC_COLON}", F.EPON_MAC),
        _w("hi_cfm set sysinfo.auid.sn {GPON_SN_HEX_BYTES}", F.GPON_SN_HEX,
           "8 字节 hex：4 字节厂商 ASCII + MAC 第 3~6 字节"),
        _w("hi_cfm set sysinfo.product_sn {SERIAL_NUMBER}", F.SERIAL_NUMBER),
        _w("hi_cfm set sysinfo.sw_version {SW_VERSION}", F.SW_VERSION),
        _w("hi_cfm set sysinfo.manufactureroui {OUI}", F.OUI),
        _w("hi_cfm set default.ssidname {SSID_2G}", F.SSID_2G),
        _w("hi_cfm set default.ssidpwd {WPA_2G}", F.WPA_2G),
        _w("hi_cfm set default.ssidname5g {SSID_5G}", F.SSID_5G),
        _w("hi_cfm set default.ssidpwd5g {WPA_5G}", F.WPA_5G),
        _w("hi_cfm set default.username {WEB_USER}", F.WEB_USER),
        _w("hi_cfm set default.userpwd {WEB_PASSWORD}", F.WEB_PASSWORD),
        _w("hi_cfm set default.productdate {PRODUCT_DATE}", F.PRODUCT_DATE,
           "资料中该行写作 hi_cfm get，另一份为 hi_cfm set；按 set 处理并列为待确认"),
        # 资料要求：写超级用户名密码前先补 factory.txt（固定值，非工单输入）。
        _pre("echo adminusername={ADMIN_USER} >> /usr/local/factory/factory.txt",
             note="写入超级用户名密码前必须执行"),
        _pre("echo  adminuserpwd={ADMIN_PASSWORD} >> /usr/local/factory/factory.txt",
             note="写入超级用户名密码前必须执行"),
        _w("hi_cfm set default.adminusername {ADMIN_USER}", F.ADMIN_USER),
        _w("hi_cfm set default.adminuserpwd {ADMIN_PASSWORD}", F.ADMIN_PASSWORD),
        # 资料要求：客户代码写不进去时先备份 / 补节点 / 确认；作为写入前的固定步骤。
        _pre("cp -p /usr/local/factory/sysinfo.xml /usr/local/factory/sysinfo.xml.bak",
             note="1. 备份当前产测数据"),
        _pre("if ! grep -q '<customer_code[ >]' /usr/local/factory/sysinfo.xml; then",
             note="2. 仅补充缺少的 customer_code 节点"),
        _pre("sed -i '/<\\/sysinfo>/i\\    <customer_code value=\"default\"></customer_code>' /usr/local/factory/sysinfo.xml",
             note="2. 仅补充缺少的 customer_code 节点"),
        _pre("fi", note="2. 仅补充缺少的 customer_code 节点"),
        _pre("hi_cfm get sysinfo.customer_code", note="3. 确认节点已添加"),
        _w("hi_cfm set sysinfo.customer_code {CUSTOMER_CODE}", F.CUSTOMER_CODE),
    ),
    commit=(
        _commit("rm /usr/local/factory/board.xml"),
        _commit("hi_cfm board"),
        _commit("hi_cfm config"),
        _commit("hi_cfm test restore", "恢复出厂并生效"),
    ),
    reads=(
        # 顺序与条数严格取自《读取指令更新.txt》海思段（由上到下 20 条）：
        # equipment_id → vendor_id → manufacturer → hw_version → gateway_mac →
        # auid.sn → product_sn → sw_version → manufactureroui → factory.txt 的四条
        # SSID / 口令 grep → defaultconfig.xml 的四条账号 grep → productdate →
        # customer_code → 整份 factory.txt（查看 onu 基本产测信息）。
        # 这里不得出现瑞昱 flash get / MTK prolinecmd 命令。
        ReadCommand(F.PRODUCT_CLASS, "hi_cfm get sysinfo.equipment_id"),
        ReadCommand(F.VENDOR_ID, "hi_cfm get sysinfo.vendor_id"),
        ReadCommand(F.MANUFACTURER, "hi_cfm get sysinfo.manufacturer"),
        ReadCommand(F.HW_VERSION, "hi_cfm get sysinfo.hw_version"),
        ReadCommand(F.MAC, "hi_cfm get sysinfo.gateway_mac"),
        ReadCommand(F.GPON_SN_HEX, "hi_cfm get sysinfo.auid.sn", "hex_bytes"),
        ReadCommand(F.SERIAL_NUMBER, "hi_cfm get sysinfo.product_sn"),
        ReadCommand(F.SW_VERSION, "hi_cfm get sysinfo.sw_version"),
        ReadCommand(F.OUI, "hi_cfm get sysinfo.manufactureroui"),
        ReadCommand(F.SSID_2G, "cat /usr/local/factory/factory.txt | grep ssidname", "equals"),
        ReadCommand(F.WPA_2G, "cat /usr/local/factory/factory.txt | grep ssidpwd", "equals"),
        ReadCommand(F.SSID_5G, "cat /usr/local/factory/factory.txt | grep ssidname5g", "equals"),
        ReadCommand(F.WPA_5G, "cat /usr/local/factory/factory.txt | grep ssidpwd5g", "equals"),
        ReadCommand(F.ADMIN_USER,
                    "cat /usr/local/factory/defaultconfig.xml | grep aucTeleAccountName", "equals"),
        ReadCommand(F.ADMIN_PASSWORD,
                    "cat /usr/local/factory/defaultconfig.xml | grep aucTeleAccountPassword", "equals"),
        ReadCommand(F.WEB_USER,
                    "cat /usr/local/factory/defaultconfig.xml | grep aucUserAccountName", "equals"),
        ReadCommand(F.WEB_PASSWORD,
                    "cat /usr/local/factory/defaultconfig.xml | grep aucUserAccountPassword", "equals"),
        ReadCommand(F.PRODUCT_DATE, "cat /usr/local/factory/factory.txt | grep productdate", "equals"),
        ReadCommand(F.CUSTOMER_CODE, "hi_cfm get sysinfo.customer_code"),
        ReadCommand(F.FACTORY_INFO, "cat /usr/local/factory/factory.txt", "multiline"),
        # 第 21 条：现场确认的 EPON_MAC 回读，正式纳入海思读取指令表（独立一条，
        # 字段归属 EPON_MAC，终端操控读取表可见、可执行，并进入回读比对）。写入
        # 序列会下发 hi_cfm set sysinfo.llid0_mac，缺回读将无法校验该字段。
        ReadCommand(F.EPON_MAC, "hi_cfm get sysinfo.llid0_mac", "raw"),
    ),
    functional=(
        FunctionalCheck("LED", "指示灯", ("hi_cfm test led on",),
                        "OPERATOR_CONFIRM", "人工确认全亮 / 全灭 / 恢复正常逻辑；三个动作各自单独下发",
                        cleanup=("hi_cfm test led off",),
                        restore=("hi_cfm test led auto",),
                        source="海思PON-AX3000产测命令.txt"),
        FunctionalCheck("BUTTON", "按键", ("hi_cfm test button start",),
                        "OPERATOR_CONFIRM", "按下打印 pressed、释放打印 released",
                        cleanup=("hi_cfm test button end",),
                        source="海思PON-AX3000产测命令.txt"),
        FunctionalCheck("VOICE", "语音振铃",
                        ("hi_ipc /home/cmd/voice/test/start_ring -v chan_idx 0",),
                        "OPERATOR_CONFIRM", "人工确认振铃；结束执行 stop_ring",
                        cleanup=("hi_ipc /home/cmd/voice/test/stop_ring -v chan_idx 0",),
                        source="海思PON-AX3000产测命令.txt"),
        FunctionalCheck("USB", "USB 口识别", ("mount | grep usb",), "MACHINE",
                        "回显中出现 usb 挂载项", source="海思PON-AX3000产测命令.txt"),
    ),
    quirks=(
        "WEB 超级用户与 default.adminusername 在资料中取值不同（前者用于 factory.txt / WEB 登录），需确认二者是否应一致",
        "原文档把 rm board.xml / hi_cfm board / hi_cfm config 放在写入序列中段，与 commit 顺序需现场确认",
        "资料含 flash_eraseall /dev/mtd12~14 擦除命令，属不可逆操作，未纳入任何自动计划",
        "hi_cfm set default.productdate 与 hi_cfm get default.productdate 在两份资料中冲突",
        "EPON_MAC 回读资料缺项，已作为第 21 条正式并入 reads，使用现场确认的 "
        "hi_cfm get sysinfo.llid0_mac；"
        "5G SSID 与普通用户名密码回读正确，其余字段回读不一致属固件未修复缺陷",
        "海思写入结果表只记录写入值与回读值，不出 PASS / FAIL 总判定，由人工复核",
    ),
    factory_mode=(
        _pre("hi_cfm set sysinfo.factory 1", note="进入产测模式"),
        _pre("reboot", note="重启后等待重连再执行其他操作"),
    ),
)


# -- MTK（M851）：prolinecmd set / sys mac / restore default ----------------
MTK = VendorProfile(
    code="MTK",
    name="MTK 方案产测（M851 / M831）",
    models=("M851", "M831", "UN-M851"),
    credential_ref="keyring://production-test/mtk/shell",
    command_family="prolinecmd <key> set",
    pre_write=(
        _pre("prolinecmd clear 1", note="清空既有产测信息后再写入"),
    ),
    writes=(
        _w("sys mac {MAC} -n", F.MAC, "资料为无冒号 12 位大写 hex"),
        _w("prolinecmd hwver set {HW_VERSION}", F.HW_VERSION),
        _w("prolinecmd manufacturerOUI set {OUI}", F.OUI,
           "851产测.txt 中该行缺 set 且取值写成了厂商码，按 M851 产测文件更正"),
        _w("prolinecmd serialnum set {SERIAL_NUMBER}", F.SERIAL_NUMBER),
        _w("prolinecmd xponsn set {GPON_SN}", F.GPON_SN),
        _w("prolinecmd ssid set {SSID_2G}", F.SSID_2G),
        _w("prolinecmd ssidac set {SSID_5G}", F.SSID_5G),
        _w("prolinecmd wpakey set {WPA_2G}", F.WPA_2G),
        _w("prolinecmd wpakeyac set {WPA_5G}", F.WPA_5G),
        _w("prolinecmd webAccount set {WEB_USER}", F.WEB_USER),
        _w("prolinecmd webpwd set {WEB_PASSWORD}", F.WEB_PASSWORD),
        _w("prolinecmd xponmode set {XPON_MODE}", F.XPON_MODE),
        _w("prolinecmd productclass set {PRODUCT_CLASS}", F.PRODUCT_CLASS),
        _w("prolinecmd romfileselect set {CUSTOMER_CODE}", F.CUSTOMER_CODE,
           "中性配置 ctromfile_f.cfg / 客户定制 ctromfile_<code>.cfg / 空值用生产配置"),
    ),
    commit=(
        _commit("prolinecmd restore default", "恢复出厂使写入生效；此后才回读校验"),
    ),
    reads=(
        # 顺序与条数严格取自《读取指令更新.txt》MTK 段（由上到下 19 条）：
        # USB 识别 → MAC → 软件版本 → 编译时间 → 生产厂商 → 硬件版本 →
        # 设备型号 → SN → GPON_SN → 厂商 OUI → 设备模式 → 普通用户名 →
        # 普通用户名密码 → 2.4G SSID/密码 → 5G SSID/密码 → 客户代码 → 网口速率。
        # "读取普通用户名" 在资料里是空项，命令留空待补，严禁编造。
        ReadCommand(F.USB_MOUNT, "grep -i usb /proc/mounts | cut -d\" \" -f2",
                    "multiline", True, "/tmp/mnt/usb1_1\n/tmp/mnt/usb2_1"),
        ReadCommand(F.MAC, "cat /sys/class/net/br0/address", "raw", True,
                    "60:d2:dd:91:c1:11"),
        ReadCommand(F.SW_VERSION,
                    "grep '^CustomerSWVersion=' /etc/deviceParaStatic.conf | cut -d= -f2",
                    "raw", True, "V3.3.0-20261029"),
        ReadCommand(F.SW_BUILD_TIME,
                    "grep '^CustomerSwVersionTime=' /etc/deviceParaStatic.conf | cut -d= -f2",
                    "raw", True, "2026-10-29_14:27:45"),
        ReadCommand(F.MANUFACTURER,
                    "grep '^Manufacturer=' /etc/deviceParaStatic.conf | cut -d= -f2",
                    "raw", True, "UN"),
        ReadCommand(F.HW_VERSION, "prolinecmd hwver display 2>/dev/null | cut -d: -f2",
                    "raw", True, "V1.0"),
        ReadCommand(F.PRODUCT_CLASS, "prolinecmd productclass display 2>/dev/null | cut -d: -f2",
                    "raw", True, "UN-M851"),
        ReadCommand(F.SERIAL_NUMBER, "prolinecmd serialnum display 2>/dev/null | cut -d: -f2",
                    "raw", True, "XPONDD91C111"),
        ReadCommand(F.GPON_SN, "prolinecmd xponsn display 2>/dev/null | cut -d: -f2",
                    "raw", True, "XPONDD91C111"),
        ReadCommand(F.OUI, "prolinecmd manufacturerOUI display 2>/dev/null | cut -d: -f2",
                    "raw", True, "60D2DD"),
        ReadCommand(F.XPON_MODE, "prolinecmd xponmode display 2>/dev/null | cut -d: -f2",
                    "raw", True, "XPON"),
        # 资料「读取普通用户名」为空：命令留空、verified=False，页面显示
        # 「资料未提供，待补」且不给执行按钮；不得填 webAccount 等推测命令。
        ReadCommand(F.WEB_USER, "", "raw", False),
        ReadCommand(F.WEB_PASSWORD, "prolinecmd webpwd display 2>/dev/null | cut -d: -f2"),
        ReadCommand(F.SSID_2G, "prolinecmd ssid display 2>/dev/null | cut -d: -f2",
                    "raw", True, "XPON-1234"),
        ReadCommand(F.WPA_2G, "prolinecmd wpakey display 2>/dev/null | cut -d: -f2"),
        ReadCommand(F.SSID_5G, "prolinecmd ssidac display 2>/dev/null | cut -d: -f2",
                    "raw", True, "XPON-1234-5G"),
        ReadCommand(F.WPA_5G, "prolinecmd wpakeyac display 2>/dev/null | cut -d: -f2"),
        ReadCommand(F.CUSTOMER_CODE, "prolinecmd romfileselect display 2>/dev/null | cut -d: -f2",
                    "raw", True, "ctromfile_C10858-03.cfg"),
        ReadCommand(F.PORT_LINK, "grep '^Port[1-4]' /proc/tc3162/gsw_link_st",
                    "multiline", True,
                    "Port1 : Down\nPort2 : Down\nPort3 : 1000M/Full Duplex FC: TX\nPort4 : Down"),
    ),
    functional=(
        FunctionalCheck("VOICE", "语音振铃", ("/usr/script/voip_ring.sh 0 30",),
                        "OPERATOR_CONFIRM", "约 30 秒响 6 轮，人工确认",
                        cleanup=("/usr/script/voip_ring.sh stop",),
                        source="MTK-PON-M851产测.txt"),
        FunctionalCheck("LED", "指示灯", ("sys led on",),
                        "OPERATOR_CONFIRM", "人工确认全亮",
                        cleanup=("sys led off",), source="MTK-PON-M851产测.txt"),
        FunctionalCheck("BUTTON", "按键", ("sys button disable",),
                        "OPERATOR_CONFIRM", "开始按键测试，人工确认按键打印",
                        cleanup=("sys button enable",), source="MTK-PON-M851产测.txt"),
        FunctionalCheck("USB", "USB 口识别", ("grep -i usb /proc/mounts | cut -d\" \" -f2",),
                        "MACHINE", "回显出现 /tmp/mnt/usb*_1 挂载点",
                        source="MTK产测读取指令_M851.txt"),
        FunctionalCheck("PORT_LINK", "网口速率",
                        ("grep '^Port[1-4]' /proc/tc3162/gsw_link_st",),
                        "MACHINE", "至少 1 个端口为非 Down 且速率符合工单"),
        FunctionalCheck("OPTICAL_CAL", "BOSA 校准", ("prolinecmd mt7570bob display",),
                        "MACHINE", "回显含校准值，需定义合格阈值"),
        FunctionalCheck("WIFI_CAL", "WiFi 校准", ("iwpriv ra0 e2p", "iwpriv rai0 e2p"),
                        "MACHINE", "回显含校准值，需定义合格阈值"),
    ),
    quirks=(
        "deviceParaStatic.conf 与 deviceParastatic.conf 在两份资料中大小写不一致；Linux 大小写敏感，写入前须核实真实路径",
        "SSID 后缀在部分样例等于 MAC 后 4 位、部分不等，不能由 MAC 推导，必须来自工单",
        "romfileselect 取值决定恢复出厂后加载哪份配置，错值会直接改变整机默认配置",
        "长发光检查（echo power_on 1 > /proc/pon_phy/debug）会改变光口状态且仅重启失效，未纳入自动计划",
    ),
    fixed_values={"XPON_MODE": "XPON"},
)


PROFILES: dict[str, VendorProfile] = {
    item.code: item for item in (REALTEK, HISILICON, MTK)
}


class UnknownVendorProfileError(LookupError):
    pass


def get_profile(code_or_model: str) -> VendorProfile:
    key = str(code_or_model).strip().upper()
    if key in PROFILES:
        return PROFILES[key]
    for profile in PROFILES.values():
        if key in {model.upper() for model in profile.models}:
            return profile
    raise UnknownVendorProfileError(f"Unknown production-test vendor profile: {code_or_model}")


def list_profiles() -> tuple[VendorProfile, ...]:
    return tuple(PROFILES[key] for key in sorted(PROFILES))


@dataclass(frozen=True)
class SourceIssue:
    """资料中不能直接固化为自动判定的疑点；每条都必须在现场确认前保持开放。"""

    code: str
    source: str
    detail: str
    question: str
    severity: str                            # HIGH / MEDIUM / LOW


SOURCE_ISSUES: tuple[SourceIssue, ...] = (
    # REALTEK_NO_READBACK / REALTEK_GET_DEF_SEMANTICS 已于 2026-11-28 真机实测关闭，结论见 REALTEK.reads / quirks。
    SourceIssue("REALTEK_ROOT_REQUIRED", "2026-11-28 真机实测",
                "telnet 登录后为 uid=1(useradmin)，flash 需打开 root:root 0644 的 /dev/voip/mgr；实测 su - 免密即可提权为 uid=0",
                "Runner 是否统一内置 su - 提权？免密提权是否需固件侧修复并纳入安全基线？", "HIGH"),
    # flash set 写 hs 区、default cs 只动 cs 区、reboot 后值保留（见 REALTEK.quirks）。
    SourceIssue("REALTEK_REBOOT_WINDOW", "2026-11-28 写入实测",
                "reboot 后首次 telnet 恢复耗时 >5 分钟（脚本 360s 重连窗口超时），第二次约 1m45s；期间 IP 可 ping 通但登录失败",
                "Runner 的重连超时与失联告警阈值定多少？是否需要上电/串口侧的健康探测？", "HIGH"),
    SourceIssue("REALTEK_PON_DETECT_KEYS", "2026-11-28 真机实测",
                "flash get PON_DETECT_CONTROL_FLAG / AVAILABLE_GPON_FLAG / AVAILABLE_EPON_FLAG 均返回空行",
                "是键名不同、本机型号不适用，还是这组值根本不落到 MIB？", "MEDIUM"),
    SourceIssue("HISILICON_PRODUCTDATE", "海思产测指令_260627(1).txt",
                "生产日期一行写作 hi_cfm get default.productdate <值>，另一份资料为 hi_cfm set",
                "确认是 set；并确认 get 的回显路径", "MEDIUM"),
    SourceIssue("HISILICON_COMMIT_ORDER", "海思产测指令_260627(1).txt",
                "rm board.xml / hi_cfm board / hi_cfm config 出现在写入序列中段，而非全部写完之后",
                "确认正确顺序，避免部分字段未生效就被恢复出厂", "HIGH"),
    SourceIssue("HISILICON_ADMIN_SPLIT", "海思产测指令_260627(1).txt",
                "factory.txt 中的 WEB 超级账号与 default.adminusername 取值不同",
                "二者是否应一致？分别对应哪个登录入口？", "MEDIUM"),
    SourceIssue("MTK_OUI_COMMAND", "产测/851产测.txt",
                "prolinecmd manufacturerOUI 一行缺 set 子命令，且取值写成了厂商码而非 OUI",
                "确认正确命令与取值来源", "MEDIUM"),
    SourceIssue("MTK_CONF_CASE", "MTK-PON-M851产测.txt / MTK产测读取指令_M851.txt",
                "deviceParaStatic.conf 与 deviceParastatic.conf 大小写不一致",
                "板上真实文件名是哪一个？", "HIGH"),
    SourceIssue("SSID_SUFFIX_RULE", "三套资料 + 2026-11-28 真机实测",
                "实测瑞昱样机 SSID=<厂商码>-<MAC 后 4 位>、5G=2.4G+'-5G' 成立，但资料中 BTPT 样例不成立",
                "SSID 是否统一由工单给定？可否把 MAC 后 4 位规则作为一致性校验而非生成规则？", "HIGH"),
    SourceIssue("EXPECTED_VALUES_SOURCE", "三套资料",
                "资料中的 SN/MAC/SSID/客户代码都是单台样机示例值，未给出期望值来源",
                "工单/MES/首件报告的结构与字段映射是什么？", "HIGH"),
    SourceIssue("PLAINTEXT_CREDENTIALS", "三套资料 + 2026-11-28 真机实测",
                "资料含 telnet/WEB 明文口令；实测 telnet 账号可免密 su - 取得 root，权限边界比资料描述更宽",
                "确认凭据引用命名与注入方式、资料是否需要脱敏归档；是否需限制产测账号的提权能力", "HIGH"),
    SourceIssue("DEVICE_CHANNEL", "TestWorkbench local_runner + 2026-11-28 真机实测",
                "通道已确认：telnet 192.168.1.1（br0 网关），登录后 su - 提权；但 local_runner 仍只有 OLT SSH / ONU Web / PC Probe，没有 ONU 本地 shell 通道",
                "按 telnet + 提权实现通道？多工位并发、地址冲突与断线重连如何处理？", "HIGH"),
    SourceIssue("FUNCTIONAL_VERDICT", "三套资料",
                "语音/按键/指示灯的判定依赖人眼人耳，无机器可读的成功信号",
                "哪些项保留人工确认，哪些项可以改为回显自动判定？", "MEDIUM"),
    SourceIssue("DANGEROUS_COMMANDS", "海思PON-AX3000产测命令.txt / 851产测.txt",
                "含 flash_eraseall mtd12~14、长发光开关等不可逆或改变光口状态的命令",
                "是否允许纳入自动计划？若允许，需要什么额外门控？", "HIGH"),
    SourceIssue("CUSTOMER_CODE_VARIANTS", "1-3-7系列复制.txt / MTK-PON-M851产测.txt",
                "同一方案出现多个 CONFIG_NAME / romfileselect 取值，分别对应不同客户配置",
                "按工单注入是否足够？是否需要按型号做白名单校验？", "MEDIUM"),
)
