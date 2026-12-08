"""TestWorkbench 终端控制台：真机状态实时显示 + 受人工审批门控的操控。

这是「同仓库可插拔包 / HYBRID 半自动」在终端侧的唯一交互入口：

  * 默认 **只读**：面板显示 ONU 链路、关键 flash 值、已注册能力包、最近证据；
  * 命令可在终端直接操控真机回读、探查、看命令清单与证据；
  * 写入类动作默认拒绝，必须 ``--enable-write`` + 逐条 ``APPROVE <preview_hash>``；
    ``default cs`` / ``reboot`` 还需独立的 ``--ack-danger``；
  * 凭据只走环境变量或运行时交互输入，绝不写入源码、日志、面板或审计文件；
  * 所有输出与审计记录对 MAC/SN/口令类键脱敏；
  * 纯标准库，Windows Terminal / Git Bash 均可直接运行（不依赖 curses / rich）。

用法::

    # 一键启动（推荐，自动使用后端 venv 与 UTF-8 代码页）
    tools\\start-console.cmd

    # 等价命令
    app-src\\backend\\.venv\\Scripts\\python.exe tools\\workbench_console.py
    ... tools\\workbench_console.py --once                 # 只打一帧面板
    ... tools\\workbench_console.py --enable-write        # 打开写入闸（仍需逐条审批）
    ... tools\\workbench_console.py --enable-write --ack-danger   # 允许 Phase B

环境变量（缺失时交互询问，不落盘）：``PT_TELNET_USER`` / ``PT_TELNET_PASSWORD``，
可选 ``PT_SU_PASSWORD``。离线查看用 ``--no-device``（不连真机，仅看包/证据/清单）。

面板与命令的完整说明见 ``app-src/docs/PRODUCTION_WRITE_TEST_PLAN.md`` 第 9 节。
"""

from __future__ import annotations

import argparse
from datetime import datetime
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import unicodedata
from typing import Any

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
_BACKEND = _ROOT / "app-src" / "backend"
_ARTIFACTS = _ROOT / "artifacts" / "production-write-test"
for _path in (str(_HERE), str(_BACKEND)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

def _ensure_venv() -> None:
    """系统 Python 缺后端依赖时自动切到 app-src/backend/.venv（保证注册表可读）。"""
    if os.environ.get("TW_CONSOLE_VENV") == "1":
        return
    venv_python = _BACKEND / ".venv" / "Scripts" / "python.exe"
    if not venv_python.exists() or Path(sys.executable).resolve() == venv_python.resolve():
        return
    try:
        import importlib.util
        if importlib.util.find_spec("pydantic") is not None:
            return
    except Exception:
        pass
    env = os.environ.copy()
    env["TW_CONSOLE_VENV"] = "1"
    print("检测到系统 Python 缺后端依赖，自动切换到 app-src/backend/.venv ...")
    code = subprocess.call(
        [str(venv_python), str(Path(__file__).resolve()), *sys.argv[1:]], env=env
    )
    raise SystemExit(code)


_ensure_venv()

from probe_production_readback import TelnetSession  # noqa: E402

try:  # 后端 venv 存在时可列出真实注册表；系统 Python 缺依赖时降级为静态清单
    from app.skills import registry as _registry  # noqa: E402
except Exception:  # pragma: no cover - 依赖缺失时的降级路径
    _registry = None

try:
    from run_production_write_test import (  # noqa: E402
        PHASE_A_COMMANDS, PHASE_B_COMMANDS, ROLLBACK_COMMANDS,
        CS_KEYS, TEST_KEY, TEST_VALUE,
    )
except Exception:  # pragma: no cover
    PHASE_A_COMMANDS = ("<unavailable>",)
    PHASE_B_COMMANDS = ("<unavailable>",)
    ROLLBACK_COMMANDS = ("<unavailable>",)
    CS_KEYS = ()
    TEST_KEY, TEST_VALUE = "HW_HWVER", "TWTEST1128"


WIDTH = 78
SENSITIVE_KEY = re.compile(
    r"PASSWORD|WPAKEY|SECRET|TOKEN|WEP|NORMAL_NAME|SUPER_NAME|SERIAL|SN$|MAC|_SN", re.I
)
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
VALUE_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
WRITABLE_KEYS = frozenset({TEST_KEY, *CS_KEYS})
DANGER_RE = re.compile(
    r"(?:\bset\b|\bdefault\b|\breboot\b|\brm\b|erase|restore|power_on|"
    r"\becho\b|\badd\b|\bdel\b|\bclear\b|;|`|\$\(|\bsu\b)"
)
READ_PREFIXES = (
    "flash get ", "flash get_def ", "flash all ",
    "cat ", "id", "uname -a", "ifconfig br0", "grep ", "ls ",
    # 资料里的海思 / MTK 只读回显命令，允许直接粘进终端执行。
    "prolinecmd ", "hi_cfm get ",
)
CAT_ALLOWED = frozenset({
    "cat /proc/uptime", "cat /etc/version", "cat /proc/version",
    "cat /proc/cpuinfo", "cat /proc/meminfo", "cat /proc/mounts",
    "cat /proc/net/dev", "cat /proc/tc3162/gsw_link_st",
    "cat /sys/class/net/br0/address",
    "cat /etc/deviceParaStatic.conf", "cat /etc/deviceParastatic.conf",
    "cat /usr/local/factory/defaultconfig.xml",
    # 海思产测资料里的 SSID / WPA / 生产日期回读；纯 cat + grep，不改文件。
    "cat /usr/local/factory/factory.txt",
})
STATUS_KEYS = ("HW_HWVER", "LAN_IP_ADDR", "LAN_DHCP", "WAN_MODE")


def looks_like_device_command(line: str) -> bool:
    """整行看起来就是一条设备原生只读命令（而非控制台包装命令）。

    桌面终端以前只认 ``read KEY`` / ``all hs`` 这类包装命令，操作者直接粘贴
    资料里的 ``flash get HW_HWVER`` 会被判「未知命令：flash」，看起来像
    「执行没用」。这里让原生只读命令也能直接进白名单通道。
    """
    return str(line).strip().startswith(READ_PREFIXES)


#: 管道尾段白名单：资料里的回读命令大量使用 ``| cut -d= -f2`` / ``| grep``。
#: 只放行不含 shell 元字符的固定形式，禁止任意管道程序。
_PIPE_SPLIT = re.compile(r"\s*\|\s*(?=(?:grep|cut|head|tail|wc|sort|uniq|tr)\b)")
_PIPE_TAIL = re.compile(
    r"(?:"
    r"grep(?: -(?:i|E|n|in|iE))? (?:'[^'`$;|<>\n]+'|\"[^\"`$;|<>\n]+\"|[A-Za-z0-9_^.$*\[\]+\-]+)"
    r"|cut -d(?:'[^']'|\"[^\"]\"|[^\s]) -f[0-9]+(?:-[0-9]+)?"
    r"|head -[0-9]+|tail -[0-9]+|wc -l|sort|uniq"
    r"|tr -d '[^']*'"
    r")"
)
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")


class GateViolation(RuntimeError):
    """命令未通过只读白名单或写入审批门控。"""


# -- 终端绘制 --------------------------------------------------------------
_COLOR_ON = False


def enable_color(no_color: bool) -> None:
    global _COLOR_ON
    if no_color or not sys.stdout.isatty():
        _COLOR_ON = False
        return
    if os.name == "nt":
        try:
            import ctypes
            kernel = ctypes.windll.kernel32
            mode = ctypes.c_uint()
            handle = kernel.GetStdHandle(-11)
            if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel.SetConsoleMode(handle, mode.value | 0x0004)
            else:
                return
        except Exception:
            return
    _COLOR_ON = True


def color(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR_ON else text


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def wlen(text: str) -> int:
    """显示宽度：中文/全角按 2，ANSI 颜色序列按 0。"""
    return sum(_char_width(ch) for ch in ANSI_RE.sub("", text))


def clip(text: str, limit: int) -> str:
    out, used, index = "", 0, 0
    while index < len(text):
        match = ANSI_RE.match(text, index)
        if match:
            out += match.group()
            index = match.end()
            continue
        ch = text[index]
        width = _char_width(ch)
        if used + width > limit:
            break
        out, used, index = out + ch, used + width, index + 1
    return out


def rule(left: str, middle: str, right: str) -> str:
    return left + middle * (WIDTH - 2) + right


def row(text: str = "", tone: str = "") -> str:
    body = clip(text, WIDTH - 4)
    body += " " * max(0, WIDTH - 4 - wlen(body))
    return "║ " + color(body, tone) + " ║"


def clear_screen() -> None:
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


# -- 设备会话 --------------------------------------------------------------
def assert_console_read(command: str) -> None:
    candidate = command.strip()
    if not candidate.startswith(READ_PREFIXES):
        raise GateViolation(f"只读白名单外命令：{command!r}")
    if candidate.startswith("cat "):
        head = _PIPE_SPLIT.split(candidate)[0].strip()
        if head not in CAT_ALLOWED:
            raise GateViolation(
                f"cat 只允许读取这些只读文件（可接 | grep 过滤）："
                f"{sorted(CAT_ALLOWED)}：{command!r}")
    scrubbed = re.sub(r"2>/dev/null", "", candidate)
    hit = DANGER_RE.search(scrubbed)
    if hit:
        raise GateViolation(f"命令含写入/破坏性语义 {hit.group()!r}：{command!r}")
    if ">" in scrubbed or "<" in scrubbed:
        raise GateViolation(f"命令含重定向：{command!r}")
    # 引号里的 | 是 pattern 字符，不是管道；只校验引号外的管道尾段。
    unquoted = _QUOTED.sub("''", candidate)
    if "|" in unquoted:
        tails = _PIPE_SPLIT.split(candidate)[1:]
        if not tails or any(
            not _PIPE_TAIL.fullmatch(tail.replace("2>/dev/null", "").strip())
            for tail in tails
        ):
            raise GateViolation(
                f"只允许 | grep / cut / head / tail / wc / sort / uniq / tr 的只读管道：{command!r}")
    if candidate.startswith(("flash get ", "flash get_def ")) and "|" not in unquoted:
        keys = candidate.split()[2:]
        if not keys or not all(KEY_RE.fullmatch(key) for key in keys):
            raise GateViolation(f"flash 键名不合法：{' '.join(keys)!r}")


def value_of(raw: str, key: str) -> str:
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    for line in lines:
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    return lines[-1] if lines else ""


#: 写入命令里的口令恒为最后一个 token，替换为 <REDACTED>；
#: 只匹配写入命令行，避免误伤只读命令里的 PASSWORD 关键字。
_WRITE_COMMAND = re.compile(
    r"^(?:flash set|hi_cfm set|prolinecmd [A-Za-z0-9_]+ set)\b", re.I)
_SECRET_KEYWORD = re.compile(r"PASSWORD|WPAKEY|WEBPWD|USERPWD|SECRET|TOKEN", re.I)


def scrub_text(text: str) -> str:
    out = []
    for line in text.splitlines():
        stripped = line.strip()
        if "=" in line and SENSITIVE_KEY.search(line.split("=", 1)[0]):
            out.append(line.split("=", 1)[0] + "=<REDACTED>")
        elif _WRITE_COMMAND.match(stripped) and _SECRET_KEYWORD.search(line):
            # 写入值是最后一个 token；兼容 prolinecmd webpwd set <value> 这类键在中间的命令。
            head, sep, _tail = line.rpartition(" ")
            out.append(head + sep + "<REDACTED>" if head and sep else "<REDACTED>")
        else:
            out.append(line)
    return "\n".join(out)


class ConsoleSession(TelnetSession):
    def console_run(self, command: str, seconds: float = 0.9) -> str:
        assert_console_read(command)
        return scrub_text(self._body(self.send(command, seconds), command))

    def console_reveal(self, command: str, seconds: float = 0.9) -> str:
        """终端显式开启「显示原始回显」时的只读通道，不做脱敏。

        仍走 ``assert_console_read`` 白名单；结果只经本机 SSE 展示，
        不写审计 / 证据文件。供核对 SUPER_NAME / SUPER_PASSWORD 等写入值，
        默认关闭，关闭时所有回显继续按 ``scrub_text`` 脱敏。
        """
        assert_console_read(command)
        return self._body(self.send(command, seconds), command)

    def console_write(self, command: str, seconds: float = 1.0) -> str:
        """绕过 TelnetSession.run 的只读断言，由控制台门控在调用前校验。"""
        return scrub_text(self._body(self.send(command, seconds), command))

    def console_readback(self, command: str, seconds: float = 0.9) -> str:
        """产测表单回读：命令必须来自已审核的 Profile.reads，且不做脱敏。

        常规 console_run/console_write 会把 MAC/SN 类 KEY=VALUE 改成
        <REDACTED>，逐键比对需要原始值；此通道只由 production_form 生成的
        只读命令使用，结果仅在内存中比对，不写日志/审计/证据文件。
        """
        assert_profile_read(command)
        return self._body(self.send(command, seconds), command)


#: 产测表单专用的回读白名单：命令来自已审核的 VendorProfile.reads，
#: 允许只读管道 / cut / grep，禁止写入语义与 shell 元字符。
_PROFILE_READ_UNSAFE = re.compile(
    r"[;`$()\\]|\$\{|&&|\b(?:rm|reboot|erase|flash_eraseall|restore|power_on|mkfs|dd|mtd)\b",
    re.I,
)
_PROFILE_READ_WRITE_WORD = re.compile(r"\b(?:set|default|clear|add|del|commit)\b", re.I)


def assert_profile_read(command: str) -> None:
    scrubbed = command.replace("2>/dev/null", "")
    if _PROFILE_READ_UNSAFE.search(scrubbed) or ">" in scrubbed or "<" in scrubbed:
        raise GateViolation(f"产测回读命令含危险语义：{command!r}")
    if _PROFILE_READ_WRITE_WORD.search(scrubbed):
        raise GateViolation(f"产测回读命令含写入语义：{command!r}")


def assert_write(command: str, *, dangerous_allowed: bool) -> None:
    match = re.fullmatch(r"flash set ([A-Z][A-Z0-9_]*) ([A-Za-z0-9._:-]{1,64})", command)
    if match:
        key, value = match.groups()
        if key not in WRITABLE_KEYS:
            raise GateViolation(f"键 {key!r} 不在可写白名单（禁止 MAC/SN/口令/SSID）")
        if SENSITIVE_KEY.search(key) or not VALUE_RE.fullmatch(value):
            raise GateViolation(f"值或键未通过字符集校验：{key!r}")
        return
    if command in ("flash default cs", "reboot"):
        if not dangerous_allowed:
            raise GateViolation(f"{command!r} 需 --ack-danger（会重置 cs 区 / 造成失联窗口）")
        return
    raise GateViolation(f"写入白名单外命令：{command!r}")


# -- 状态采集 / 静态信息 --------------------------------------------------
def collect_status(session: ConsoleSession | None, host: str, profile: str) -> dict[str, Any]:
    state: dict[str, Any] = {
        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "host": host, "profile": profile, "online": False,
        "privilege": "-", "uptime": "-", "values": {}, "get_def": "-",
    }
    if session is None:
        return state
    try:
        state["privilege"] = "uid=0(root)" if "uid=0" in session.console_run("id", 0.9) else "non-root"
        uptime_raw = value_of(session.console_run("cat /proc/uptime", 0.9), "uptime").split()
        state["uptime"] = uptime_raw[0][:12] if uptime_raw else "-"
        # 真机已验证 flash get 支持一次多键、回显逐行 KEY=VALUE；把原来 4 次
        # 往返合并成 1 次，是状态采集从 ~5s 降到 ~1s 的关键一步。
        combined = "flash get " + " ".join(STATUS_KEYS)
        raw = session.console_run(combined, 1.0)
        state["values"] = {key: value_of(raw, key) for key in STATUS_KEYS}
        for key in [k for k, v in state["values"].items() if not v]:
            # 个别固件不返回多键 / 键缺失时只补缺失项，避免状态栏空白。
            state["values"][key] = value_of(
                session.console_run(f"flash get {key}", 0.9), key)
        state["get_def"] = value_of(
            session.console_run("flash get_def HW_HWVER", 0.9), "HW_HWVER")
        state["online"] = True
    except Exception as exc:  # 单次探查失败不影响控制台继续可用
        state["privilege"] = f"采集异常：{type(exc).__name__}"
    return state


def package_lines() -> list[str]:
    lines: list[str] = []
    if _registry is not None:
        for package in _registry.list_packages():
            meta = package.meta
            lines.append(f"[PKG] {meta.slug:<30} {meta.plugin_code:<26} HYBRID")
    else:
        lines.append("[PKG] onu-registration               (注册表需后端 venv 依赖)")
        lines.append("[PKG] onu-registration-dual-wan      (注册表需后端 venv 依赖)")
    lines.append("[DATA] production_test  REALTEK/HISILICON/MTK  资料层/未注册 SkillPackage")
    return lines


def evidence_lines() -> list[str]:
    if not _ARTIFACTS.exists():
        return ["（暂无证据目录）"]
    files = sorted(_ARTIFACTS.glob("evidence-*.json"), reverse=True)
    if not files:
        return ["（暂无 evidence-*.json）"]
    lines = []
    for path in files[:3]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            conclusion = payload.get("conclusion", {})
            rollback = conclusion.get("rollback", {}) or {}
            verdict = str(conclusion.get("verdict", "-"))
            lines.append(
                f"{path.name}  {conclusion.get('mode', '-')}  "
                f"verdict={verdict}  rollback_ok={rollback.get('ok', '-')}"
            )
            if verdict == "UNKNOWN":
                lines.append("  ↳ 首次重连超时记为 UNKNOWN；回滚前回读值经回放判 H1，见文档 §8")
        except Exception as exc:
            lines.append(f"{path.name}  <解析失败 {type(exc).__name__}>")
    lines.append(f"共 {len(files)} 份证据 / {len(list(_ARTIFACTS.glob('baseline-*.json')))} 份基线（勿外发）")
    return lines


def render_panel(state: dict[str, Any], *, write_enabled: bool, danger_ack: bool) -> str:
    gate = "WRITE-ENABLED" if write_enabled else "READ-ONLY"
    if danger_ack:
        gate += " + DANGER-ACK"
    link = color("ONLINE", "1;32") if state["online"] else color("OFFLINE", "1;31")
    uptime = state["uptime"] if state["uptime"] == "-" else state["uptime"] + "s"
    lines = [
        rule("╔", "═", "╗"),
        row(f" TestWorkbench 终端控制台   {state['profile']}   {state['host']}:23", "1;36"),
        row(f" {state['at']}   链路={link}   权限={state['privilege']}   uptime={uptime}"),
        row(f" 门控={color(gate, '1;33')}   凭据=环境变量/交互输入（不落盘）"),
        rule("╠", "═", "╣"),
        row(" 设备关键值（实时回读 / 脱敏）", "1;36"),
    ]
    values = state["values"]
    for key in STATUS_KEYS:
        suffix = f"   get_def={state['get_def']}" if key == "HW_HWVER" else ""
        lines.append(row(f"   {key:<16}= {values.get(key, '-') or '-'}{suffix}"))
    lines.append(row("   HW_SERIAL_NO / MAC / 口令 = <REDACTED>"))
    lines += [rule("╠", "═", "╣"), row(" 能力包（同仓库可插拔 / HYBRID）", "1;36")]
    lines.extend(row(" " + line) for line in package_lines())
    lines += [rule("╠", "═", "╣"), row(" 最近实测证据", "1;36")]
    lines.extend(row(" " + line) for line in evidence_lines())
    lines += [
        rule("╠", "═", "╣"),
        row(" status | read KEY | all hs|cs [N] | diag | raw CMD | watch [SEC] [N]", "1;36"),
        row(" packages | plan [A|B|R] | evidence | help | quit"),
        row(" 原生只读命令可直接粘贴：flash get KEY / cat /etc/version", "1;36"),
        row(" set KEY VALUE | phase A|B | rollback   ← 需 --enable-write + APPROVE", "1;33"),
        rule("╚", "═", "╝"),
    ]
    return "\n".join(lines)


# -- 审批与审计 ------------------------------------------------------------
def approval(preview: dict[str, Any]) -> bool:
    digest = hashlib.sha256(
        json.dumps(preview, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:8]
    print(color("── 写入审批门控 ──", "1;33"))
    for key, value in preview.items():
        print(f"   {key:<18}: {value}")
    print(f"   preview_hash     : {digest}")
    answer = input(f"   输入  {color('APPROVE ' + digest, '1;32')}  确认执行，其它任意输入取消 > ").strip()
    if answer != f"APPROVE {digest}":
        print("   已取消：未下发任何写入命令")
        return False
    return True


def audit(action: str, **fields: Any) -> None:
    _ARTIFACTS.mkdir(parents=True, exist_ok=True)
    record = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "action": action}
    for key, value in fields.items():
        record[key] = "<REDACTED>" if SENSITIVE_KEY.search(key) else value
    with (_ARTIFACTS / "console-audit.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def latest_baseline_value(key: str) -> str:
    files = sorted(_ARTIFACTS.glob("baseline-*.json"), reverse=True)
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        for section in ("get", "cs_all", "hs_all"):
            value = (payload.get(section) or {}).get(key)
            if value:
                return str(value)
    raise GateViolation(f"基线文件里找不到 {key!r} 的原值，拒绝回滚写入")


# -- 命令分发 --------------------------------------------------------------
class Console:
    def __init__(self, args: argparse.Namespace, user: str, password: str) -> None:
        self.args = args
        self.user, self.password = user, password
        self.session: ConsoleSession | None = None
        self.state: dict[str, Any] = {}
        self.connect()

    def connect(self) -> None:
        if self.args.no_device:
            print(color("离线模式：不连接真机，面板显示静态信息", "1;33"))
        else:
            try:
                session = ConsoleSession(self.args.host, self.args.port)
                try:
                    session.login(self.user, self.password, elevate=not self.args.no_su)
                except Exception:
                    session.close()
                    raise
                self.session = session
            except Exception as exc:
                print(color(f"设备连接失败：{type(exc).__name__}: {exc}", "1;31"))
                print("  仍可离线使用 packages / plan / evidence / help，或重连后输入 status")
        self.refresh()

    def refresh(self) -> None:
        self.state = collect_status(self.session, self.args.host, self.args.profile)

    def panel(self) -> None:
        if not self.args.once:
            clear_screen()
        print(render_panel(
            self.state,
            write_enabled=self.args.enable_write,
            danger_ack=self.args.ack_danger,
        ))

    # -- 只读命令 ----------------------------------------------------------
    def cmd_status(self, *_: str) -> None:
        self.refresh()
        self.panel()

    def cmd_read(self, *tokens: str) -> None:
        if len(tokens) != 1 or not KEY_RE.fullmatch(tokens[0]):
            raise GateViolation("用法：read <FLASH_KEY>，键名须为大写字母/数字/下划线")
        self.require_device()
        raw = self.session.console_run(f"flash get {tokens[0]}")
        print(f"  {tokens[0]} = {value_of(raw, tokens[0]) or '<空>'}")

    def cmd_all(self, *tokens: str) -> None:
        region = (tokens[0] if tokens else "hs").lower()
        if region not in ("hs", "cs"):
            raise GateViolation("用法：all hs|cs [行数]")
        limit = int(tokens[1]) if len(tokens) > 1 and tokens[1].isdigit() else 30
        self.require_device()
        raw = self.session.console_run(f"flash all {region}", seconds=2.2)
        pairs = [
            line.strip() for line in raw.splitlines()
            if "=" in line and re.match(r"^[A-Za-z0-9_.]+=", line.strip())
        ]
        print(color(f"  flash all {region}: 共 {len(pairs)} 键，显示前 {min(limit, len(pairs))} 条（脱敏）", "1;36"))
        for line in pairs[:limit]:
            print("   " + line)
        if len(pairs) > limit:
            print(f"   ... 其余 {len(pairs) - limit} 条省略")

    def cmd_diag(self, *_: str) -> None:
        self.require_device()
        for command in ("id", "uname -a", "cat /proc/uptime", "ifconfig br0"):
            print(color(f"  $ {command}", "1;36"))
            print("   " + self.session.console_run(command).replace("\n", "\n   "))

    def cmd_raw(self, *tokens: str) -> None:
        command = " ".join(tokens)
        if not command:
            raise GateViolation("用法：raw '<只读命令>'")
        assert_console_read(command)
        self.require_device()
        print(self.session.console_run(command))

    def cmd_watch(self, *tokens: str) -> None:
        interval = int(tokens[0]) if tokens and tokens[0].isdigit() else 5
        rounds = int(tokens[1]) if len(tokens) > 1 and tokens[1].isdigit() else 0
        print(f"  每 {interval}s 刷新面板，Ctrl+C 返回命令行" + (f"（共 {rounds} 帧）" if rounds else ""))
        count = 0
        try:
            while rounds == 0 or count < rounds:
                self.refresh()
                self.panel()
                count += 1
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n  已停止刷新")

    def cmd_packages(self, *_: str) -> None:
        print(color("  已注册能力包：", "1;36"))
        for line in package_lines():
            print("   " + line)
        print("  安装端点：POST /api/skills/catalog/{skill_code|slug}/install-draft")
        print("  发现端点：GET  /api/skills/catalog/packages")

    def cmd_plan(self, *tokens: str) -> None:
        which = (tokens[0] if tokens else "A").upper()
        groups = {"A": PHASE_A_COMMANDS, "B": PHASE_B_COMMANDS, "R": ROLLBACK_COMMANDS}
        if which not in groups:
            raise GateViolation("用法：plan A|B|R")
        print(color(f"  Phase {which} / 回滚清单（只打印，不执行）：", "1;36"))
        for index, command in enumerate(groups[which], 1):
            print(f"   {index:>2}. {command}")

    def cmd_evidence(self, *_: str) -> None:
        print(color("  证据文件：", "1;36"))
        for line in evidence_lines():
            print("   " + line)
        print(f"  目录：{_ARTIFACTS}")

    # -- 写入命令 ----------------------------------------------------------
    def require_device(self) -> None:
        if self.session is None:
            raise GateViolation("设备未连接：该命令需要在线会话")

    def require_write(self) -> None:
        if not self.args.enable_write:
            raise GateViolation("写入被拒绝：请以 --enable-write 启动控制台")

    def cmd_set(self, *tokens: str) -> None:
        if len(tokens) != 2:
            raise GateViolation("用法：set <KEY> <VALUE>")
        key, value = tokens
        if not KEY_RE.fullmatch(key) or not VALUE_RE.fullmatch(value):
            raise GateViolation("键名或取值未通过字符集校验")
        command = f"flash set {key} {value}"
        assert_write(command, dangerous_allowed=self.args.ack_danger)
        self.require_write()
        self.require_device()
        before = value_of(self.session.console_run(f"flash get {key}"), key)
        preview = {
            "action": command, "key": key, "before": before, "after": value,
            "scope": "cs/网络配置" if key in CS_KEYS else "hs/产测标识",
            "rollback": f"flash set {key} {before or '<V0>'}",
            "risk": "即时生效；不自动重启；不触碰 MAC/SN/口令/SSID",
        }
        if not approval(preview):
            return
        self.session.console_write(command)
        after = value_of(self.session.console_run(f"flash get {key}"), key)
        ok = after == value
        print(color(f"  写入完成：{key}: {before} -> {after}  [{'OK' if ok else 'MISMATCH'}]",
                    "1;32" if ok else "1;31"))
        audit("set", key=key, before=before, requested=value, observed=after, ok=ok)
        self.refresh()

    def cmd_phase(self, *tokens: str) -> None:
        phase = (tokens[0] if tokens else "").upper()
        if phase not in ("A", "B"):
            raise GateViolation("用法：phase A|B")
        if phase == "B" and not self.args.ack_danger:
            raise GateViolation("Phase B 含 default cs / reboot，需 --ack-danger 第二道闸")
        self.require_write()
        self.require_device()
        preview = {
            "action": f"run_production_write_test.py --phase {phase}",
            "test_key": TEST_KEY, "test_value": TEST_VALUE,
            "device": self.args.host,
            "side_effect": "重置 cs 区 + reboot + 最长 7 分钟失联" if phase == "B" else "单键写入 + 立即回滚",
            "rollback": "脚本内置 R2 无条件全量回滚与复核；不成功即非 0 退出",
        }
        if not approval(preview):
            return
        command = [
            sys.executable, str(_HERE / "run_production_write_test.py"),
            "--mode", "run", "--phase", phase, "--confirm",
            "--reconnect-timeout", "420", "--host", self.args.host,
        ]
        if phase == "B":
            command.append("--ack-default-cs")
        env = os.environ.copy()
        env["PT_TELNET_USER"], env["PT_TELNET_PASSWORD"] = self.user, self.password
        print(color(f"  已放行，执行子进程：{' '.join(command[1:])}", "1;33"))
        process = subprocess.Popen(
            command, cwd=str(_ROOT), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", bufsize=1,
        )
        assert process.stdout is not None
        for line in process.stdout:
            print("   " + line.rstrip())
        code = process.wait()
        print(color(f"  子进程退出码：{code}", "1;32" if code == 0 else "1;31"))
        audit(f"phase-{phase}", returncode=code, host=self.args.host)
        self.refresh()

    def cmd_rollback(self, *_: str) -> None:
        self.require_write()
        self.require_device()
        target = latest_baseline_value(TEST_KEY)
        current = value_of(self.session.console_run(f"flash get {TEST_KEY}"), TEST_KEY)
        if current == target:
            print(f"  无需回滚：{TEST_KEY} 已等于基线值 {target}")
            return
        preview = {
            "action": f"flash set {TEST_KEY} {target}",
            "source": "最新 baseline-*.json（R1 单键回滚）",
            "before": current, "after": target,
            "rollback": "无需再回滚；随后执行 status 复核",
        }
        if not approval(preview):
            return
        command = f"flash set {TEST_KEY} {target}"
        assert_write(command, dangerous_allowed=False)
        self.session.console_write(command)
        after = value_of(self.session.console_run(f"flash get {TEST_KEY}"), TEST_KEY)
        print(color(f"  回滚：{current} -> {after}（基线 {target}）", "1;32" if after == target else "1;31"))
        audit("rollback", key=TEST_KEY, before=current, target=target, observed=after)
        self.refresh()

    # -- 主循环 ------------------------------------------------------------
    HELP = """  只读：status / read KEY / all hs|cs [N] / diag / raw CMD / watch [SEC] [N]
         packages / plan A|B|R / evidence / help / quit
         也可直接粘贴设备只读命令：flash get KEY / flash all hs / cat /etc/version
         / prolinecmd ... display / hi_cfm get ... / grep ... | cut -d= -f2
  写入：set KEY VALUE / phase A|B / rollback
        （需 --enable-write，逐条输入 APPROVE <preview_hash>；Phase B 另需 --ack-danger）
  提示：命令用空格分隔；raw 后面的命令可加引号；Ctrl+C 中断当前刷新，Ctrl+D 退出。"""

    def loop(self) -> int:
        self.panel()
        print(self.HELP)
        handlers = {
            "status": self.cmd_status, "s": self.cmd_status,
            "read": self.cmd_read, "all": self.cmd_all, "diag": self.cmd_diag,
            "raw": self.cmd_raw, "watch": self.cmd_watch,
            "packages": self.cmd_packages, "plan": self.cmd_plan,
            "evidence": self.cmd_evidence, "set": self.cmd_set,
            "phase": self.cmd_phase, "rollback": self.cmd_rollback,
        }
        while True:
            try:
                line = input(color("tw> ", "1;36")).strip()
            except (EOFError, KeyboardInterrupt):
                print("\n  退出控制台")
                break
            if not line:
                continue
            if line.lower() in ("quit", "exit", "q"):
                break
            if line in ("help", "?"):
                print(self.HELP)
                continue
            try:
                tokens = shlex.split(line)
            except ValueError as exc:
                print(f"  命令解析失败：{exc}")
                continue
            handler = handlers.get(tokens[0].lower())
            call_args = tokens[1:]
            # 与桌面终端一致：资料里的原生只读命令可直接粘贴，不必加 raw 前缀。
            if handler is None and looks_like_device_command(line):
                handler, call_args = self.cmd_raw, (line,)
            if handler is None:
                print(f"  未知命令：{tokens[0]}（输入 help 查看命令）")
                continue
            try:
                handler(*call_args)
            except GateViolation as exc:
                print(color(f"  门控拒绝：{exc}", "1;31"))
            except Exception as exc:
                print(color(f"  执行失败：{type(exc).__name__}: {exc}", "1;31"))
        return 0

    def close(self) -> None:
        if self.session is not None:
            self.session.close()
            self.session = None


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="TestWorkbench 终端控制台（默认只读）")
    parser.add_argument("--host", default="192.168.1.1")
    parser.add_argument("--port", type=int, default=23)
    parser.add_argument("--profile", default="REALTEK")
    parser.add_argument("--no-su", action="store_true", help="设备本身即 root 时不提权")
    parser.add_argument("--no-device", action="store_true", help="离线：不连真机")
    parser.add_argument("--once", action="store_true", help="只打印一帧面板后退出")
    parser.add_argument("--enable-write", action="store_true", help="打开写入闸（仍需逐条审批）")
    parser.add_argument("--ack-danger", action="store_true", help="允许 Phase B 的 default cs / reboot")
    parser.add_argument("--no-color", action="store_true")
    args = parser.parse_args()
    if args.ack_danger and not args.enable_write:
        parser.error("--ack-danger 必须与 --enable-write 同时使用")
    enable_color(args.no_color)

    user = os.environ.get("PT_TELNET_USER", "")
    password = os.environ.get("PT_TELNET_PASSWORD", "")
    if not args.no_device:
        if not user:
            user = input("Telnet 账号（不落盘）> ").strip()
        if not password:
            password = getpass.getpass("Telnet 口令（不落盘）> ")
        if not user or not password:
            parser.error("缺少凭据；可设置 PT_TELNET_USER / PT_TELNET_PASSWORD，或改用 --no-device")

    console = Console(args, user, password)
    try:
        if args.once:
            console.panel()
            return 0
        return console.loop()
    finally:
        console.close()


if __name__ == "__main__":
    raise SystemExit(main())
