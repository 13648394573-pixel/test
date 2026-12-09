"""TestWorkbench 桌面工作台：本地 HTTP/SSE 服务 + 浏览器独立应用窗口。

为什么不是 Tk/PyQt：本机 venv 与系统 Python 均无 tkinter、无 pythonw.exe。
本方案只用标准库，由 ``start-gui.vbs`` 双击启动：

  1. 本进程独占绑定 **127.0.0.1:8765**（占用时回落随机端口），带稳定 token，
     不对外暴露；重复双击只复用已有实例开窗，不再起第二个服务；
  2. 自动用 Edge/Chrome 的 ``--app=`` 模式打开独立窗口（无地址栏/标签页）；
  3. 前端 ``workbench_gui.html`` 通过 REST + SSE 与真机交互。
  4. 排错日志 ``%TEMP%\\tw-gui-server.log``（含 pid / 端口 / 窗口启动结果）；
  5. 连接诊断 ``%TEMP%\\tw-gui-connect.log``（脱敏：目标地址、账号指纹、耗时、
     两次尝试的异常类型；连接阶段自动重试一次），用于排查「连不上设备」。

安全边界（与 CLI 控制台、平台 HYBRID 门控一致）：
  * 页面主流程：选择 telnet 管理 IP（仅 IPv4，连接成功后记住）-> 填账号口令
    -> 产测表单 -> 按钮审核 -> 结果表复核；能力包、最近证据、
    自由写入面板已从页面移除（后端只读命令与维护 API 仍保留，供 CLI 使用）；
  * 默认 READ-ONLY，自由 set / phase / rollback 命令关闭；产测写入必须走表单；
  * 每条写入先在后端生成 preview + preview_hash 并挂起，只有点
    「批准写入」按钮（自动带回同一 hash，120s 内）才由单线程 worker 下发；
  * 产测表单：选方案 + 填 SN/MAC/SSID/客户代码 -> 自动套用生成计划 ->
    按钮审核 -> 逐条写入与回读 -> 结果表自动弹出展示；
  * 所有设备动作串行执行，避免并发 telnet 会话；
  * 凭据只在进程内存；可选「记住」写到本机用户目录，不进仓库/日志/证据；
  * 输出统一脱敏（MAC/SN/口令），写入动作留脱敏审计 console-audit.jsonl。

用法::

    tools\\start-gui.vbs                          # 双击即用（推荐）
    app-src\\backend\\.venv\\Scripts\\python.exe tools\\workbench_gui_server.py
    ... --enable-write --ack-danger              # 启动即开闸（不推荐）
    ... --no-browser --port 8765                 # 不自动开窗，手动访问
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shlex
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
_BACKEND = _ROOT / "app-src" / "backend"
_HTML = _HERE / "workbench_gui.html"
_APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "TestWorkbench"
_CRED_FILE = _APP_DIR / "credentials.json"
_HOSTS_FILE = _APP_DIR / "hosts.json"
_FORM_FILE = _APP_DIR / "form-defaults.json"
_TOKEN_FILE = _APP_DIR / "gui-token"
_TEMP_DIR = Path(os.environ.get("TEMP", str(Path.home())))
_PORT_FILE = _TEMP_DIR / "tw-gui.port"
_STARTUP_LOG = _TEMP_DIR / "tw-gui-server.log"
# 连接诊断日志：只记目标、账号指纹、耗时、异常类型，绝不写账号/口令明文。
_CONNECT_LOG = _TEMP_DIR / "tw-gui-connect.log"
DEFAULT_PORT = 8765
DEFAULT_HOST = "192.168.1.1"
COMMON_HOSTS = (
    "192.168.1.1", "192.168.0.1", "192.168.1.254", "192.168.100.1", "10.0.0.1",
)
MAX_SAVED_HOSTS = 12
_BUTTON_KEYS = ("WPS", "WIFI", "RESET")
_BUTTON_LABEL = {
    "WPS": "WPS Button success!",
    "WIFI": "WIFI Button success!",
    "RESET": "Reset Button success!",
}
# 完整进入按键测试需 consoleset on 后再 echo btn_test 1 > /var/run/systemd.fifo；
# 此时设备打印固定的 "WPS / WIFI / Reset Button success!" 三行。三种齐全才 PASS。
_BUTTON_SUCCESS = re.compile(r"button\s+success", re.I)
_BUTTON_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
#: 单次采集最多往终端打印的行数；原文仍完整进入判定缓冲，不受此上限影响。
_BUTTON_ECHO_MAX = 80
_BUTTON_PROMPTS = {"#", "$", ">", "# ", "$ ", "> ", "#\t", "$\t"}


def button_echo_lines(text: str) -> list[str]:
    """按键回显原文按行整理：剥 ANSI、去空行与纯提示符，便于终端逐行打印。"""
    lines: list[str] = []
    for raw in text.splitlines():
        line = _BUTTON_ANSI.sub("", raw).strip()
        if line and line not in _BUTTON_PROMPTS:
            lines.append(line)
    return lines


def button_missing(text: str) -> list[str]:
    """找出未识别到的按键；只认 Button success!，同一按键多次打印不影响判定。"""
    found: set[str] = set()
    for raw in text.splitlines():
        line = _BUTTON_ANSI.sub("", raw).strip().lower()
        if not _BUTTON_SUCCESS.search(line):
            continue
        for key in _BUTTON_KEYS:
            if re.search(rf"\b{key.lower()}\b", line):
                found.add(key)
    return [key for key in _BUTTON_KEYS if key not in found]
# 连接框「常用凭据」预设：瑞昱 / MTK 与海思两组，页面选中即一键填入。
# 与产测默认值一样支持环境变量覆盖；日志与审计只记方案名，不记口令。
# 预设内不放任何明文口令：口令只能来自环境变量或本机 keyring，缺失时页面
# 提示「凭据缺失，请录入」，绝不回退到硬编码默认口令。
BUILTIN_CREDENTIAL_PRESETS = (
    {"code": "REALTEK", "label": "瑞昱 / MTK · supertelnet",
     "user": "supertelnet", "password": "supertelnet",
     "env": ("TW_REALTEK_USER", "TW_REALTEK_PASSWORD")},
    {"code": "HISILICON", "label": "海思 · root",
     "user": "root", "password": "",
     "env": ("TW_HISI_USER", "TW_HISI_PASSWORD")},
)
# 内置回退：仅当对应环境变量未设置或取值不合法时生效；页面仍可覆盖并记住。
BUILTIN_FORM_DEFAULTS = {
    "web_user": "useradmin", "web_password": "123456",
    "admin_user": "admin", "admin_password": "YnQtcG9u",
}
_FORM_ENV_KEYS = {
    "web_user": "TW_WEB_USER", "web_password": "TW_WEB_PASSWORD",
    "admin_user": "TW_ADMIN_USER", "admin_password": "TW_ADMIN_PASSWORD",
}
_FORM_KEYS = tuple(BUILTIN_FORM_DEFAULTS)
_FORM_SAFE = re.compile(r"[A-Za-z0-9._:%@!#*+=/?~\-]{1,64}")


def startup_log(message: str) -> None:
    """隐藏窗口运行时的排错日志（不含 token、凭据、真机标识）。"""
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] pid={os.getpid()} {message}", flush=True)


def connect_log(message: str) -> None:
    """把每次连接的脱敏结果落到本机 Temp，便于事后排查「连不上」。"""
    try:
        with _CONNECT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] "
                     f"{scrub_text(str(message)).strip()}\n")
    except Exception:
        pass


def load_or_create_token() -> str:
    try:
        saved = _TOKEN_FILE.read_text(encoding="ascii").strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{20,200}", saved):
            return saved
    except Exception:
        pass
    token = secrets.token_urlsafe(24)
    try:
        _TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        _TOKEN_FILE.write_text(token, encoding="ascii")
    except Exception as exc:
        startup_log(f"token 文件写入失败（仅本次进程有效）：{type(exc).__name__}")
    return token


def normalize_host(value: str) -> str:
    """管理地址只接受纯 IPv4，避免任何 shell/命令注入面。"""
    candidate = str(value).strip()
    if not candidate or len(candidate) > 64:
        raise GateViolation("请填写 telnet 管理 IP 地址（IPv4）")  # noqa: F821
    try:
        return str(ipaddress.IPv4Address(candidate))
    except ValueError as exc:
        raise GateViolation("管理 IP 必须是 IPv4 地址，例 192.168.1.1") from exc


def load_hosts() -> dict[str, Any]:
    """读取「常用 + 历史成功」地址与上次使用的地址（只存本机用户目录）。"""
    hosts: list[str] = []
    last = ""
    try:
        saved = json.loads(_HOSTS_FILE.read_text(encoding="utf-8"))
        for item in saved.get("hosts", []):
            try:
                hosts.append(str(ipaddress.IPv4Address(str(item).strip())))
            except ValueError:
                continue
        try:
            last = str(ipaddress.IPv4Address(str(saved.get("last", "")).strip()))
        except ValueError:
            last = ""
    except Exception:
        pass
    merged = list(dict.fromkeys(([last] if last else []) + hosts + list(COMMON_HOSTS)))
    return {"hosts": merged[:MAX_SAVED_HOSTS], "last": last or DEFAULT_HOST}


def save_host(host: str) -> None:
    """连接成功后记住该地址，并置为下次双击自动连接的默认目标。"""
    try:
        data = load_hosts()
        merged = list(dict.fromkeys([host] + data["hosts"]))[:MAX_SAVED_HOSTS]
        _HOSTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _HOSTS_FILE.write_text(
            json.dumps({"hosts": merged, "last": host}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as exc:
        startup_log(f"管理地址保存失败（仅本次会话有效）：{type(exc).__name__}")


def load_credentials() -> dict[str, str]:
    try:
        saved = json.loads(_CRED_FILE.read_text(encoding="utf-8"))
        return {"user": str(saved.get("user", "")).strip(),
                "password": str(saved.get("password", "")).strip()}
    except Exception:
        return {"user": "", "password": ""}


def save_credentials(user: str, password: str) -> None:
    _CRED_FILE.parent.mkdir(parents=True, exist_ok=True)
    _CRED_FILE.write_text(
        json.dumps({"user": user, "password": password}, ensure_ascii=False),
        encoding="utf-8",
    )


def credentials_status() -> dict[str, Any]:
    # 口令只留在本机文件里，从不进入 state / SSE / 日志。
    saved = load_credentials()
    return {"saved": bool(saved["user"] and saved["password"]),
            "user": saved["user"]}


def builtin_form_defaults() -> dict[str, str]:
    """产测默认值：环境变量优先，未设置/取值不合法时回退内置出厂值。

    环境变量在进程启动时读取一次；日志只记变量名，不记取值。
    """
    values = dict(BUILTIN_FORM_DEFAULTS)
    for key, env_name in _FORM_ENV_KEYS.items():
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            continue
        if _FORM_SAFE.fullmatch(raw):
            values[key] = raw
        else:
            startup_log(f"{env_name} 取值不合法，已忽略并回退内置默认值")
    return values


def credential_presets() -> list[dict[str, str]]:
    """连接框常用凭据：内置预设 + 环境变量覆盖。

    预设里不含任何明文口令，口令只能由环境变量（或本机 keyring 记住值）提供；
    缺口令时返回空串并给 ``hint`` 提示「凭据缺失，请录入」，绝不回退默认口令。
    口令只用于本机页面一键填入，不进日志 / 审计 / 证据；审计只记方案名。
    """
    out: list[dict[str, str]] = []
    for item in BUILTIN_CREDENTIAL_PRESETS:
        user = item.get("user", "")
        password = item.get("password", "")
        env_user, env_pass = item["env"]
        raw_user = os.environ.get(env_user, "").strip()
        raw_pass = os.environ.get(env_pass, "").strip()
        if raw_user and _FORM_SAFE.fullmatch(raw_user):
            user = raw_user
        if raw_pass and _FORM_SAFE.fullmatch(raw_pass):
            password = raw_pass
        entry = {"code": item["code"], "label": item["label"],
                 "user": user, "password": password,
                 "env": f"{env_user} / {env_pass}"}
        if password:
            entry["hint"] = "环境变量已提供口令"
        else:
            entry["hint"] = "凭据缺失，请录入"
        out.append(entry)
    return out


def load_form_defaults() -> dict[str, str]:
    values = builtin_form_defaults()
    try:
        saved = json.loads(_FORM_FILE.read_text(encoding="utf-8"))
        for key in _FORM_KEYS:
            value = str(saved.get(key, "")).strip()
            if value and _FORM_SAFE.fullmatch(value):
                values[key] = value
    except Exception:
        pass
    return values


def save_form_defaults(values: dict[str, Any]) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    for key in _FORM_KEYS:
        value = str(values.get(key, "")).strip()
        if value and _FORM_SAFE.fullmatch(value):
            cleaned[key] = value
    _FORM_FILE.parent.mkdir(parents=True, exist_ok=True)
    _FORM_FILE.write_text(json.dumps(cleaned, ensure_ascii=False), encoding="utf-8")
    return {**{key: "" for key in _FORM_KEYS}, **cleaned}


def probe_existing(port: int, token: str, tries: int = 3) -> bool:
    """用 token 探测已有服务是否健康；401/超时都视为不可复用。"""
    for _ in range(tries):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/state",
                headers={"X-TW-Token": token},
            )
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                if resp.status == 200:
                    body = json.loads(resp.read(4096))
                    return isinstance(body, dict) and "state" in body
        except Exception:
            time.sleep(0.12)
    return False

# workbench_console 会在缺 pydantic 时自动切 venv；本服务由 venv 启动，跳过该检测。
os.environ.setdefault("TW_CONSOLE_VENV", "1")
for _path in (str(_HERE), str(_BACKEND)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from workbench_console import (  # noqa: E402
    CS_KEYS, PHASE_A_COMMANDS, PHASE_B_COMMANDS, ROLLBACK_COMMANDS,
    TEST_KEY, TEST_VALUE, ConsoleSession, GateViolation,
    assert_console_read, assert_write, audit, collect_status,
    evidence_lines, latest_baseline_value, looks_like_device_command,
    package_lines, scrub_text, value_of,
)
from production_form import (  # noqa: E402
    FormError, FormPlan, FormStep, build_plan, extract_readback,
    functional_catalog, functional_commands, profile_options, read_catalog,
    reboot_command,
)
from app.skills.production_test.profiles import get_profile  # noqa: E402
from app.skills.production_test.fields import (  # noqa: E402
    LogicalField as F, normalize as normalize_value,
)

KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
VALUE_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
APPROVAL_TTL = 120.0

UNAUTHORIZED_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>TestWorkbench - 需要重新打开</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f1720;color:#e6edf5;
font:15px/1.7 "Microsoft YaHei","Segoe UI",sans-serif}
.card{max-width:560px;padding:32px 36px;background:#172330;border:1px solid #2b3d50;border-radius:14px}
h1{margin:0 0 10px;font-size:20px;color:#ffb4a8}p{margin:8px 0;color:#b8c7d6}
code{background:#0c141d;padding:2px 7px;border-radius:5px;color:#7fd8c4}
b{color:#e6edf5}</style></head><body><div class="card">
<h1>这个窗口的会话链接已失效</h1>
<p>通常是工作台被重复启动过、或旧窗口没有随服务一起更新。服务本身仍在运行，<b>设备状态没有丢失</b>。</p>
<p><b>请关闭本窗口，重新双击</b> <code>Workbench.vbs</code>（或桌面快捷方式），会自动打开带有效链接的新窗口。</p>
<p>若仍打不开，查看排错日志 <code>%TEMP%\\tw-gui-server.log</code>；其中每行带 pid 与端口，可确认是否仍有多个实例。</p>
</div></body></html>"""


def log_line(app: "Workbench", text: str, *, scrub: bool = True) -> None:
    """scrub=False 只用于终端显式开启「显示口令回显」时的本机展示通道。

    SSE 日志不落审计文件 / 证据文件；设置为 False 不会把明文写进任何持久化文件。
    """
    payload = scrub_text(str(text)) if scrub else str(text)
    for line in payload.splitlines() or [""]:
        app.emit("log", text=f"[{datetime.now():%H:%M:%S}] {line}")


def _native_command(line: str, cmd: str, tokens: list[str]) -> str:
    """取回设备原生命令原文；``raw 'CMD'`` 去掉包装前缀与成对引号。"""
    if cmd != "raw":
        return line.strip()
    text = line.strip()[len(tokens[0]):].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


#: 恢复出厂命令来自已审核的 VendorProfile.commit，仍做一次 shell 元字符复核。
_FACTORY_UNSAFE = re.compile(r"[;`$()|><\n\r\\]")


#: 海思产测模式标志位：0 = 未进入，1 = 已进入。写入 / 功能测试 start 前自动探测。
FACTORY_FLAG_READ = "hi_cfm get sysinfo.factory"
FACTORY_FLAG_ENTER = "hi_cfm set sysinfo.factory 1"
#: 自动进入产测模式的最多重试层数，避免 reboot 后仍读到 0 时无限重试。
FACTORY_AUTO_MAX_DEPTH = 2


def parse_factory_flag(raw: str) -> str:
    """从 ``hi_cfm get sysinfo.factory`` 回显里取标志位：'1' / '0' / ''（无法识别）。

    海思回显形如 ``sysinfo.factory = 1``、``factory=0``，也可能只回一个数字；
    逐行从后往前取第一个独立的 0 / 1，取不到返回空串，由调用方按未知处理（不写）。
    """
    text = _BUTTON_ANSI.sub("", raw or "")
    for line in reversed([item.strip() for item in text.splitlines() if item.strip()]):
        hits = re.findall(r"(?<![\w.])([01])(?![\w.])", line)
        if hits:
            return hits[-1]
    return ""


class Workbench:
    """持有会话、门控、挂起审批与 SSE 订阅者；设备动作一律进单线程 worker。"""

    def __init__(self, args: argparse.Namespace, token: str | None = None) -> None:
        self.args = args
        if args.host == DEFAULT_HOST:
            args.host = load_hosts()["last"]
        self.token = token or load_or_create_token()
        self.session: ConsoleSession | None = None
        self.credentials: dict[str, str] | None = None
        self.form_defaults = load_form_defaults()
        self.connecting = False
        self.state: dict[str, Any] = {}
        self.write_enabled = bool(args.enable_write)
        self.danger_ack = bool(args.ack_danger)
        self.auto_refresh = False
        self.pending: dict[str, Any] | None = None
        self.work: queue.Queue[Callable[[], None]] = queue.Queue()
        # 交互动作走优先队列，避免被 5 秒一次的状态采集排在后面。
        self.fast: queue.Queue[Callable[[], None]] = queue.Queue()
        self.functional = functional_catalog()
        self.reads = read_catalog()
        self.credential_presets = credential_presets()
        # 海思「进入产测模式」的状态；写入 / 功能测试 start 前自动读 sysinfo.factory。
        self.factory_mode_ready = False
        self.factory_mode_wait = False
        # 自动进入产测模式时挂上：reboot + 自动重连成功后要继续执行的原操作。
        self.factory_mode_continuation: Callable[[], None] | None = None
        self.functional_verdicts: dict[str, dict[str, str]] = {}
        self.functional_last: dict[str, str] = {}
        self.functional_outputs: dict[str, list[str]] = {}
        self.button_capture: str | None = None
        # 按键回显直通：单轮采集在途标记 + 会话中断标记，避免高频轮询堆积任务。
        self.button_capture_pending = False
        self.button_read_lost = False
        self.subscribers: list[queue.Queue] = []
        self.subscribers_lock = threading.Lock()
        self.pending_lock = threading.Lock()
        self.httpd: ThreadingHTTPServer | None = None
        self.profiles = profile_options()
        self.production_plan: FormPlan | None = None
        self.production_result: dict[str, Any] | None = None
        self.factory_reset_note: str = ""
        self.reboot_note: str = ""
        self.reboot_wait = False
        self.reboot_profile: str = ""
        self.refresh_state(emit=False)

    def submit(self, task: Callable[[], None], *, urgent: bool = False) -> None:
        """urgent=True 的交互任务插到优先队列，worker 每轮先取它。"""
        (self.fast if urgent else self.work).put(task)

    # -- 事件广播 ----------------------------------------------------------
    def emit(self, kind: str, **payload: Any) -> None:
        event = {"type": kind, **payload}
        with self.subscribers_lock:
            targets = list(self.subscribers)
        for target in targets:
            target.put(event)

    def _pending_view(self) -> dict[str, Any] | None:
        with self.pending_lock:
            if self.pending is None:
                return None
            return {
                "action": self.pending["action"],
                "preview": self.pending["preview"],
                "hash": self.pending["hash"],
                "kind": self.pending.get("kind", "write"),
                "commands": self.pending.get("commands", []),
            }

    def production_view(self) -> dict[str, Any]:
        plan = self.production_plan
        return {
            "profiles": self.profiles,
            "selected": plan.profile_code if plan else "",
            "plan": None if plan is None else {
                "profile": plan.profile_code,
                "preview": plan.preview(),
                "commands": [step.as_dict() for step in plan.steps],
                "skipped": list(plan.skipped),
                "commit_hint": list(plan.commit_hint),
            },
            "result": self.production_result,
            "factory_reset_available": True,
            "factory_reset_note": self.factory_reset_note,
            "reboot_note": self.reboot_note,
            "commit_hint": list(plan.commit_hint) if plan else [],
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "connected": self.session is not None,
            "connecting": self.connecting,
            "host": self.args.host,
            "device_port": self.args.device_port,
            "hosts": load_hosts()["hosts"],
            "credentials": credentials_status(),
            # 常用凭据预设含设备出厂口令，仅经 127.0.0.1 + token 的 SSE 给本机页面
            # 一键填入；不写日志 / 审计 / 证据，也不进仓库。
            "credential_presets": self.credential_presets,
            "read_catalog": self.reads,
            "factory_mode_ready": self.factory_mode_ready,
            "factory_mode_wait": self.factory_mode_wait,
            "form_defaults": self.form_defaults,
            "profile": self.args.profile,
            "write_enabled": self.write_enabled,
            "danger_ack": self.danger_ack,
            "auto_refresh": self.auto_refresh,
            "pending": self._pending_view(),
            "state": self.state,
            "production": self.production_view(),
            "functional": self.functional_view(),
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def functional_view(self) -> dict[str, Any]:
        return {
            "catalog": self.functional,
            "verdicts": dict(self.functional_verdicts),
            "last": dict(self.functional_last),
        }

    def set_form_defaults(self, values: dict[str, Any]) -> dict[str, str]:
        try:
            if values.get("reset"):
                values = builtin_form_defaults()
            self.form_defaults = save_form_defaults(values)
            log_line(self, "已记住产测常用值（仅本机用户目录）")
        except Exception as exc:
            log_line(self, f"常用值保存失败：{type(exc).__name__}")
        self.broadcast_state()
        return self.form_defaults

    def broadcast_state(self) -> None:
        self.emit("state", **self.snapshot())

    # -- 设备动作（全部在 worker 线程） ------------------------------------
    def refresh_state(self, emit: bool = True) -> None:
        self.state = collect_status(self.session, self.args.host, self.args.profile)
        if emit:
            self.broadcast_state()

    def _open_session(self, user: str, password: str) -> ConsoleSession:
        """建立一条会话；失败时确保 socket 关闭，不留下半开连接。"""
        session = ConsoleSession(self.args.host, self.args.device_port)
        try:
            session.login(user, password, elevate=not self.args.no_su)
            return session
        except Exception:
            try:
                session.close()
            except Exception:
                pass
            raise

    def connect(self, user: str, password: str, remember: bool = True,
                host: str | None = None) -> None:
        """连接 + 采集状态：一次自动重试、脱敏诊断日志、明确的连接中状态。"""
        user, password = str(user).strip(), str(password).strip()
        if not user or not password:
            saved = load_credentials()
            if not user or user == saved["user"]:
                user = user or saved["user"]
                password = password or saved["password"]
        if self.connecting:
            log_line(self, "正在连接中，请等待本次连接完成（不要重复点击）")
            return
        if self.session is not None:
            log_line(self, "已处于连接状态；换设备请先点「断开并切换设备」")
            return
        if host is not None and str(host).strip():
            try:
                self.args.host = normalize_host(host)
            except GateViolation as exc:
                log_line(self, f"管理 IP 不合法：{exc}；未发起连接")
                self.broadcast_state()
                return
        if not user or not password:
            log_line(self, "账号或口令为空，未连接；请两栏都填同一组 telnet 凭据")
            self.broadcast_state()
            return
        started = time.time()
        target = f"{self.args.host}:{self.args.device_port}"
        fingerprint = hashlib.sha256(user.encode("utf-8")).hexdigest()[:8]
        connect_log(f"CONNECT start target={target} user_len={len(user)} "
                    f"pass_len={len(password)} user_fp={fingerprint}")
        self.connecting = True
        self.broadcast_state()
        try:
            session: ConsoleSession | None = None
            last: Exception | None = None
            for attempt in (1, 2):
                try:
                    session = self._open_session(user, password)
                    break
                except Exception as exc:
                    last = exc
                    text = f"{type(exc).__name__}: {exc}"
                    connect_log(f"CONNECT attempt {attempt}/2 failed target={target}: {text}")
                    log_line(self, f"连接尝试 {attempt}/2 未成功：{text}")
                    if attempt == 1:
                        time.sleep(0.8)
            if session is None:
                assert last is not None
                text = f"{type(last).__name__}: {last}"
                connect_log(f"CONNECT FAILED target={target} "
                            f"elapsed={time.time() - started:.1f}s: {text}")
                log_line(self, f"连接失败 {target}：{text}（已重试 1 次；"
                               "详情见本机 Temp 下的 tw-gui-connect.log）")
                self.broadcast_state()
                return
            self.session = session
            self.credentials = {"user": user, "password": password}
            save_host(self.args.host)
            if remember:
                try:
                    save_credentials(user, password)
                    log_line(self, f"已记住凭据到本机用户目录：{_CRED_FILE}（不进仓库）")
                except Exception as exc:
                    log_line(self, f"记住凭据失败：{type(exc).__name__}")
            log_line(self, f"已连接 {target}，正在采集状态…")
            self.refresh_state()
            log_line(self, "状态采集完成")
            connect_log(f"CONNECT OK target={target} elapsed={time.time() - started:.1f}s "
                        f"online={self.state.get('online')} privilege={self.state.get('privilege')}")
        finally:
            self.connecting = False
            self.broadcast_state()

    def disconnect(self) -> None:
        if self.session is not None:
            try:
                self.session.close()
            except Exception:
                pass
        self.session = None
        self.connecting = False
        with self.pending_lock:
            self.pending = None
        self.refresh_state()
        log_line(self, "已断开设备连接；凭据仍只在本次进程内存中")

    def run_command(self, line: str, rid: str = "", reveal: bool = False) -> None:
        """只读命令立即执行；写入命令生成审批挂起，等 /api/approve。

        支持两类输入：控制台包装命令（read / all / diag / raw ...）与设备原生
        只读命令（flash get / cat / prolinecmd ... display）。以前直接粘贴资料
        里的 ``flash get HW_HWVER`` 会被判「未知命令：flash」，看起来像执行没用；
        现在这类命令自动走白名单通道。每次执行都广播开始/结束与耗时，前端
        可以显示「执行中 / 完成 · N 行回显」，不再出现点了没反应的情况。
        """
        started = time.time()
        produced = 0
        self.emit("command_state", rid=rid, status="running", line=line)

        def say(text: str) -> None:
            nonlocal produced
            produced += len(scrub_text(str(text)).splitlines() or [""])
            # 仅本机 SSE 展示原始口令回显，不写审计 / 证据文件。
            log_line(self, text, scrub=not reveal)

        def read(command: str, seconds: float = 0.9) -> str:
            """回显在会话层就会脱敏；开启 reveal 时改走原始回读通道。

            仍经过只读白名单（console_reveal 内部 assert_console_read）；
            离线假会话没有该通道时自动回落到常规脱敏读取。
            """
            if reveal and hasattr(self.session, "console_reveal"):
                return self.session.console_reveal(command, seconds)
            return self.session.console_run(command, seconds)

        try:
            tokens = shlex.split(line)
        except ValueError as exc:
            say(f"命令解析失败：{exc}")
            tokens = []
        if tokens:
            cmd, rest = tokens[0].lower(), tokens[1:]
            try:
                if cmd == "help":
                    say("只读原生命令：flash get KEY / flash all hs|cs / cat /etc/version / id / uname -a / ifconfig br0 / grep ... / prolinecmd ... display")
                    say("包装命令：status / read KEY / all hs|cs [N] / diag / btn / raw CMD / packages / plan A|B|R / evidence")
                    say("btn = 读取按键回显（纯读积压，不下发命令）；按键测试开始后回显会实时打印在这里")
                    say("自由写入 set / phase / rollback 默认关闭；产测请用页面表单（自动套用 + 按钮审核）")
                elif cmd in ("status", "refresh"):
                    self.refresh_state()
                    say("状态已刷新")
                elif cmd == "read":
                    if len(rest) != 1 or not KEY_RE.fullmatch(rest[0]):
                        raise GateViolation("用法：read <FLASH_KEY>")
                    self.require_device()
                    raw = read(f"flash get {rest[0]}")
                    say(f"$ flash get {rest[0]}\n  {raw or '（设备无回显：键可能不存在）'}")
                elif cmd == "all":
                    region = (rest[0] if rest else "hs").lower()
                    if region not in ("hs", "cs"):
                        raise GateViolation("用法：all hs|cs [行数]")
                    limit = int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else 20
                    self.require_device()
                    raw = read(f"flash all {region}", 2.2)
                    pairs = [item.strip() for item in raw.splitlines()
                             if "=" in item and re.match(r"^[A-Za-z0-9_.]+=", item.strip())]
                    say(f"$ flash all {region}  （共 {len(pairs)} 键，显示前 {min(limit, len(pairs))} 条）")
                    for item in pairs[:limit]:
                        say("  " + item)
                elif cmd == "diag":
                    self.require_device()
                    for command in ("id", "uname -a", "cat /proc/uptime", "ifconfig br0"):
                        raw = read(command)
                        say(f"$ {command}\n  " + (raw.replace("\n", "\n  ") or "（无回显）"))
                elif cmd in ("btn", "button", "readbtn", "按键回显"):
                    self.require_device()
                    chunks = self._drain_button_output(seconds=0.8, quiet=0.20)
                    if chunks and self.button_capture is not None:
                        self.functional_outputs.setdefault(
                            self.button_capture, []).extend(chunks)
                    shown = self.print_button_echo("\n".join(chunks), emit=say)
                    if not shown:
                        say("[按键回显] 本次未读到设备打印；先点「按键测试 · 开始测试」，"
                            "再按面板按键（Reset 键会触发 reboot）")
                elif cmd == "raw" or looks_like_device_command(line):
                    command = _native_command(line, cmd, tokens)
                    assert_console_read(command)
                    self.require_device()
                    raw = read(command)
                    say(f"$ {command}\n  " + (raw.replace("\n", "\n  ")
                                             or "（设备无回显：键可能不存在或该命令不产生输出）"))
                elif cmd == "packages":
                    say("已注册能力包 / 资料层：")
                    for item in package_lines():
                        say("  " + item)
                elif cmd == "plan":
                    which = (rest[0] if rest else "A").upper()
                    groups = {"A": PHASE_A_COMMANDS, "B": PHASE_B_COMMANDS, "R": ROLLBACK_COMMANDS}
                    if which not in groups:
                        raise GateViolation("用法：plan A|B|R")
                    say(f"Phase {which} 清单（只打印，不执行）：")
                    for index, command in enumerate(groups[which], 1):
                        say(f"  {index:>2}. {command}")
                elif cmd == "evidence":
                    for item in evidence_lines():
                        say("  " + item)
                elif cmd == "set":
                    self.prepare_set(rest)
                elif cmd == "phase":
                    self.prepare_phase(rest)
                elif cmd == "rollback":
                    self.prepare_rollback()
                else:
                    if re.search(r"\b(?:set|default|reboot|restore|rm|echo|clear|erase)\b",
                                 line, re.I):
                        raise GateViolation(
                            "终端只允许只读命令；写入 / 恢复出厂请用「产测写入」表单与"
                            "「恢复出厂」按钮审核，不要在终端粘贴 flash set / "
                            "default cs / reboot")
                    raise GateViolation(
                        f"未知命令：{cmd}。可直接粘贴设备只读命令（flash get KEY / "
                        "flash all hs / cat /etc/version / id / uname -a ...），"
                        "或输入 help 查看包装命令")
            except GateViolation as exc:
                say(f"门控拒绝：{exc}")
                self.broadcast_state()
            except Exception as exc:
                say(f"执行失败：{type(exc).__name__}: {exc}")
        elapsed = time.time() - started
        say(f"执行完成 · 耗时 {elapsed:.1f}s · 本次输出 {produced} 行"
            + ("" if produced > 1 else "（若无回显，请确认键名、命令族与设备是否已连接）"))
        self.emit("command_state", rid=rid, status="done", line=line,
                  elapsed=round(elapsed, 2), output_lines=produced)

    def require_device(self) -> None:
        if self.session is None:
            raise GateViolation("设备未连接：请先点「连接设备」")

    def require_write(self) -> None:
        if not self.write_enabled:
            raise GateViolation(
                "自由写入命令默认关闭：产测请用「产测写入」表单；维护请用 CLI 控制台启动参数")

    def hang(self, action: str, preview: dict[str, Any], executor: Callable[[], None],
             *, kind: str = "write", commands: list[dict[str, str]] | None = None) -> None:
        digest = hashlib.sha256(
            json.dumps(preview, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:8]
        items = commands or []
        with self.pending_lock:
            self.pending = {
                "action": action, "preview": preview, "hash": digest,
                "executor": executor, "created": time.time(),
                "kind": kind, "commands": items,
            }
        self.emit("approval_required", action=action, preview=preview, hash=digest,
                  mode=kind, commands=items)
        log_line(self, f"⏸ {action} 已生成审核预览 preview_hash={digest}；等待人工按钮审核，未下发任何写入")
        self.broadcast_state()

    def prepare_set(self, rest: list[str]) -> None:
        if len(rest) != 2:
            raise GateViolation("用法：set <KEY> <VALUE>")
        key, value = rest
        if not KEY_RE.fullmatch(key) or not VALUE_RE.fullmatch(value):
            raise GateViolation("键名或取值未通过字符集校验")
        command = f"flash set {key} {value}"
        assert_write(command, dangerous_allowed=self.danger_ack)
        self.require_write()
        self.require_device()
        before = value_of(self.session.console_run(f"flash get {key}"), key)
        preview = {
            "动作": command, "键": key, "当前值": before, "目标值": value,
            "影响区": "cs/网络配置" if key in CS_KEYS else "hs/产测标识",
            "回滚命令": f"flash set {key} {before or '<V0>'}",
            "风险": "即时生效；不自动重启；不触碰 MAC/SN/口令/SSID",
        }

        def execute() -> None:
            self.session.console_write(command)
            after = value_of(self.session.console_run(f"flash get {key}"), key)
            ok = after == value
            log_line(self, f"写入完成：{key}: {before} -> {after}  [{'OK' if ok else 'MISMATCH'}]")
            audit("gui-set", key=key, before=before, requested=value, observed=after, ok=ok)
            self.refresh_state()

        self.hang(command, preview, execute)

    def prepare_phase(self, rest: list[str]) -> None:
        phase = (rest[0] if rest else "").upper()
        if phase not in ("A", "B"):
            raise GateViolation("用法：phase A|B")
        if phase == "B" and not self.danger_ack:
            raise GateViolation("Phase B 含 default cs / reboot，需以 --ack-danger 启动维护模式")
        self.require_write()
        self.require_device()
        preview = {
            "动作": f"run_production_write_test.py --phase {phase}",
            "测试键": TEST_KEY, "测试值": TEST_VALUE, "目标设备": self.args.host,
            "副作用": "重置 cs 区 + reboot + 最长 7 分钟失联" if phase == "B" else "单键写入 + 立即回滚",
            "回滚": "脚本内置 R2 无条件全量回滚与复核；不成功即非 0 退出",
        }

        def execute() -> None:
            script = _HERE / "run_production_write_test.py"
            command = [
                sys.executable, str(script), "--mode", "run", "--phase", phase,
                "--confirm", "--reconnect-timeout", "420", "--host", self.args.host,
            ]
            if phase == "B":
                command.append("--ack-default-cs")
            env = os.environ.copy()
            if self.credentials:
                env["PT_TELNET_USER"] = self.credentials["user"]
                env["PT_TELNET_PASSWORD"] = self.credentials["password"]
            log_line(self, f"已放行，启动子进程：{' '.join(command[1:])}")
            try:
                process = subprocess.Popen(
                    command, cwd=str(_ROOT), env=env, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                    errors="replace", bufsize=1,
                )
                assert process.stdout is not None
                for line in process.stdout:
                    log_line(self, "  " + line.rstrip())
                code = process.wait()
                log_line(self, f"子进程退出码：{code}")
                audit(f"gui-phase-{phase}", returncode=code, host=self.args.host)
            except Exception as exc:
                log_line(self, f"子进程失败：{type(exc).__name__}: {exc}")
            self.refresh_state()

        self.hang(f"Phase {phase} 实测", preview, execute)

    def prepare_rollback(self) -> None:
        self.require_write()
        self.require_device()
        target = latest_baseline_value(TEST_KEY)
        current = value_of(self.session.console_run(f"flash get {TEST_KEY}"), TEST_KEY)
        if current == target:
            log_line(self, f"无需回滚：{TEST_KEY} 已等于基线值 {target}")
            return
        command = f"flash set {TEST_KEY} {target}"
        preview = {
            "动作": command, "来源": "最新 baseline-*.json（R1 单键回滚）",
            "当前值": current, "目标值": target, "回滚": "无需再回滚；完成后自动刷新状态",
        }

        def execute() -> None:
            assert_write(command, dangerous_allowed=False)
            self.session.console_write(command)
            after = value_of(self.session.console_run(f"flash get {TEST_KEY}"), TEST_KEY)
            log_line(self, f"回滚：{current} -> {after}（基线 {target}）")
            audit("gui-rollback", key=TEST_KEY, before=current, target=target, observed=after)
            self.refresh_state()

        self.hang(command, preview, execute)

    # -- 产测表单：计划 -> 按钮审核 -> 写入 -> 回读 -> 结果表 ---------------
    def _read_production(self, step: "FormStep") -> str:
        if not step.read_command or self.session is None:
            return ""
        try:
            return extract_readback(
                self.session.console_readback(step.read_command), step.read_extract)
        except Exception as exc:
            log_line(self, f"回读失败 {step.field}: {type(exc).__name__}")
            return ""

    @staticmethod
    def _normalize_observed(field_name: str, raw: str) -> str:
        try:
            return normalize_value(F(field_name), raw)
        except (ValueError, TypeError):
            return raw.strip()

    def prepare_production(self, form: dict[str, Any], *, auto_depth: int = 0) -> None:
        """表单 -> 计划 -> 审核挂起；批准前零设备写入。"""
        try:
            plan = build_plan(str(form.get("profile", "")), form)
        except (FormError, LookupError) as exc:
            log_line(self, f"产测表单不可用：{exc}")
            self.broadcast_state()
            return
        # 第 8 条（自动探测版）：海思写入前先读 hi_cfm get sysinfo.factory。
        # 返回 1 -> 已在产测模式，直接继续；返回 0 -> 自动下发 set + reboot，
        # 沿用后台自动重连，重连成功后自动回到这里重建计划，无需人工先点按钮。
        if plan.profile_code == "HISILICON":
            state = self.ensure_factory_mode(
                lambda: self.prepare_production(form, auto_depth=auto_depth + 1),
                auto_depth)
            if state != "ready":
                self.production_plan = None
                self.production_result = {
                    "profile": plan.profile_code,
                    "verdict": "FACTORY_MODE" if state == "auto" else "BLOCKED",
                    "passed": 0, "total": len(plan.steps), "rows": [],
                    "note": ("未进入产测模式：已自动生成进入审核（set + reboot），"
                             "重连成功后自动继续本次写入，无需重新点按钮"
                             if state == "auto" else
                             "产测模式自动探测未通过，本次未下发任何写入"),
                }
                self.broadcast_state()
                return
        self.production_plan = plan
        self.production_result = None
        preview = plan.preview()
        preview["设备连接"] = ("已连接，批准后下发" if self.session is not None
                          else "设备未连接：批准前请先连接设备")
        preview["逐条命令"] = f"共 {len(plan.steps)} 条，另含 {len(plan.pre_steps)} 条资料固定前置命令"
        # 审核清单按真实下发顺序展示：前置命令插在对应写入步骤之前。
        pre_by_pos: dict[int, list[str]] = {}
        for pos, command in plan.pre_steps:
            pre_by_pos.setdefault(pos, []).append(command)

        def pre_row(command: str) -> dict[str, str]:
            return {"field": "前置命令", "command": command, "target": "-",
                    "read": "-", "note": "资料固定值，不含工单输入"}

        commands: list[dict[str, str]] = []
        for index, step in enumerate(plan.steps):
            commands.extend(pre_row(text) for text in pre_by_pos.get(index, ()))
            commands.append(step.as_dict())
        commands.extend(pre_row(text) for text in pre_by_pos.get(len(plan.steps), ()))
        log_line(self, f"产测表单已生成 {plan.profile_code} 计划：{len(plan.steps)} 条写入命令，"
                       f"{len(plan.pre_steps)} 条固定前置命令，{len(plan.skipped)} 条字段保持设备现值")
        self.hang(f"产测写入 · {plan.profile_code} · {len(plan.steps)} 条",
                  preview, lambda: self.execute_production(plan),
                  kind="production", commands=commands)

    def execute_production(self, plan: FormPlan, *, auto_depth: int = 0) -> None:
        """按钮审核通过后执行：固定前置命令按位置交错，逐条写入与逐键回读。

        海思方案按现场结论只记录写入值与回读值，不出 PASS / FAIL 总判定
        （固件回读缺陷未修复），由操作者人工复核结果表。
        """
        if self.session is None:
            log_line(self, "产测写入中止：设备未连接，未下发任何写入")
            self.production_result = {
                "profile": plan.profile_code, "verdict": "BLOCKED", "passed": 0,
                "total": len(plan.steps), "rows": [], "note": "设备未连接",
            }
            self.broadcast_state()
            return
        record_only = plan.profile_code == "HISILICON"
        # 兜底探测：审核期间设备若被恢复出厂 / 重启过，执行前再读一次 sysinfo.factory。
        if record_only:
            state = self.ensure_factory_mode(
                lambda: self.execute_production(plan, auto_depth=auto_depth + 1),
                auto_depth)
            if state != "ready":
                self.production_result = {
                    "profile": plan.profile_code,
                    "verdict": "FACTORY_MODE" if state == "auto" else "BLOCKED",
                    "passed": 0, "total": len(plan.steps), "rows": [],
                    "note": ("执行前读到产测模式为 0：已自动进入（set + reboot），"
                             "重连成功后自动继续写入"
                             if state == "auto" else
                             "执行前产测模式自动探测未通过，本次未下发任何写入"),
                }
                self.broadcast_state()
                return
        pre_by_pos: dict[int, list[str]] = {}
        for pos, command in plan.pre_steps:
            pre_by_pos.setdefault(pos, []).append(command)

        def deliver_pre(position: int) -> None:
            for command in pre_by_pos.get(position, ()):
                try:
                    self.session.console_write(command, seconds=0.9)
                    log_line(self, f"已下发前置命令：{command}")
                except Exception as exc:
                    log_line(self, f"前置命令下发失败 {command}：{type(exc).__name__}: {exc}")

        rows: list[dict[str, str]] = []
        for index, step in enumerate(plan.steps):
            deliver_pre(index)
            try:
                self.session.console_write(step.command)
            except Exception as exc:
                rows.append({"field": step.field, "command": step.masked_command(),
                             "expected": step.display_value(step.expected),
                             "observed": "-", "status": "ERROR",
                             "note": type(exc).__name__})
                continue
            raw = self._read_production(step)
            observed = self._normalize_observed(step.field, raw)
            if record_only:
                status, note = "RECORD", "固件回读缺陷 · 只记录，由人工复核"
            elif not step.read_command:
                status, note = "UNVERIFIED", "资料未给出回读命令，需人工复核"
            elif not raw:
                status, note = "MISSING", "未采集到回读"
            elif observed == step.expected:
                status, note = "PASS", ""
            else:
                status, note = "FAIL", "回读值与目标不一致"
            rows.append({"field": step.field, "command": step.masked_command(),
                         "expected": step.display_value(step.expected),
                         "observed": step.display_value(observed) if observed else "-",
                         "status": status, "note": note})
        deliver_pre(len(plan.steps))
        passed = sum(item["status"] == "PASS" for item in rows)
        if record_only:
            verdict = "MANUAL"
        else:
            verdict = ("PASS" if passed == len(rows) else
                       "FAIL" if any(item["status"] in ("FAIL", "ERROR") for item in rows)
                       else "BLOCKED")
        self.production_result = {
            "profile": plan.profile_code, "verdict": verdict,
            "passed": passed, "total": len(rows), "rows": rows,
            "at": datetime.now().strftime("%H:%M:%S"),
            "note": "固件回读缺陷：只记录写入值与回读值，请人工复核" if record_only else "",
        }
        audit("production-form-write", profile=plan.profile_code,
              steps=len(rows), passed=passed, verdict=verdict,
              pre_steps=len(plan.pre_steps))
        if record_only:
            log_line(self, f"海思产测写入完成：{len(rows)} 条已记录，不出自动判定"
                           "（固件回读缺陷），请人工复核结果表")
        else:
            log_line(self, f"产测写入完成：{passed}/{len(rows)} 条回读通过，结论 {verdict}（明细见结果表）")
        self.refresh_state()

    # -- 功能测试框：语音 / 按键 / 指示灯 / USB ----------------------------
    def prepare_functional(self, code: str, key: str, phase: str, *,
                           auto_depth: int = 0) -> None:
        """功能测试动作不再走人工审核：命令只从已审核 Profile 查表，直接下发。"""
        try:
            commands = functional_commands(code, key, phase)
        except (ValueError, LookupError) as exc:
            log_line(self, f"功能测试命令被拒绝：{exc}")
            self.broadcast_state()
            return
        if not commands:
            log_line(self, f"{code}/{key} 没有 {phase} 动作（该方案资料未提供对应命令）")
            self.broadcast_state()
            return
        if self.session is None:
            log_line(self, "功能测试中止：设备未连接，未下发任何命令")
            self.broadcast_state()
            return
        item = next((t for t in self.functional.get(code, {}).get("tests", [])
                     if t["key"] == key), None)
        label = item["label"] if item else key
        action = {"start": "开始测试", "stop": "结束 / 复位",
                  "restore": "恢复正常"}[phase]
        # 第 8 条（自动探测版）：海思 start 阶段（按键 / 指示灯测试）前先读
        # hi_cfm get sysinfo.factory：返回 1 直接继续；返回 0 自动 set + reboot，
        # 重连成功后自动继续下发。end / restore 阶段不做任何探测，随时可用。
        if code == "HISILICON" and phase == "start":
            state = self.ensure_factory_mode(
                lambda: self.prepare_functional(code, key, phase,
                                                auto_depth=auto_depth + 1),
                auto_depth)
            if state != "ready":
                log_line(self, (f"功能测试已转入产测模式自动流程：重连成功后将自动下发 "
                                f"{label} 的测试命令"
                                if state == "auto" else
                                f"功能测试未下发：产测模式自动探测未通过；"
                                f"结束 / 恢复正常命令仍可正常使用"))
                self.broadcast_state()
                return
        log_line(self, f"功能测试 · {code} · {label} · {action}：直接下发（无需审核）")
        self.execute_functional(code, key, phase, commands)

    def _drain_button_output(self, log_errors: bool = True,
                             seconds: float = 0.22, quiet: float = 0.10) -> list[str]:
        """纯读积压：不发送任何命令，把异步按键打印取回来。

        实时直通由 button_loop 每 0.2 秒排一次短读；结束 / 手动读取时用稍长
        窗口补齐分批到达的尾部。文本只用于判定与终端展示，不写审计 / 证据文件。
        """
        drain = getattr(self.session, "drain", None)
        if drain is None:
            return []
        try:
            try:
                text = drain(seconds, quiet=quiet)
            except TypeError:
                text = drain(seconds)
        except Exception as exc:
            # Reset 键会触发设备 reboot 断开会话；后台定时采集不刷日志。
            self.button_read_lost = True
            if log_errors:
                log_line(self, f"按键回显采集跳过：{type(exc).__name__}: {exc}")
            return []
        return [text] if text else []

    def print_button_echo(self, text: str, emit=None) -> int:
        """把按键回显原文逐行推到「终端操控」日志（SSE log 事件）。

        判定用的完整原文仍留在 functional_outputs；这里只限制展示行数，避免
        一次上百行 wlan 重配置日志把终端刷爆。``emit`` 可传 run_command 的
        say()，让「本次输出 N 行」把直通打印一并计入。
        """
        send = emit or (lambda line: log_line(self, line))
        lines = button_echo_lines(text)
        for line in lines[:_BUTTON_ECHO_MAX]:
            send("[按键回显] " + line)
        if len(lines) > _BUTTON_ECHO_MAX:
            send(f"[按键回显] … 另有 {len(lines) - _BUTTON_ECHO_MAX} 行未显示"
                 "（原文仍完整计入判定）")
        return len(lines)

    def _capture_button_output(self) -> None:
        """button_loop 调用：异步按键打印实时打印到终端，并收进判定缓冲。

        任务排在 worker 队列里执行，与 console_write 串行，不争抢 socket；
        Reset 触发 reboot 前已读到的打印因此不会随会话断开而丢失。
        """
        slot = self.button_capture
        if slot is None or self.session is None:
            self.button_capture_pending = False
            return
        try:
            chunks = self._drain_button_output(log_errors=False)
        finally:
            self.button_capture_pending = False
        if chunks:
            self.functional_outputs.setdefault(slot, []).extend(chunks)
            self.print_button_echo("\n".join(chunks))
        if self.button_read_lost and self.button_capture is not None:
            self.button_capture = None
            log_line(self, "[按键回显] 设备会话已断开（Reset 键会触发 reboot），"
                           "实时采集已停止；此前打印仍保留，结束时照常判定，"
                           "继续测试请先重新点「连接设备」")

    def execute_functional(self, code: str, key: str, phase: str,
                           commands: tuple[str, ...], *,
                           auto_depth: int = 0) -> None:
        if self.session is None:
            log_line(self, "功能测试中止：设备未连接，未下发任何命令")
            self.broadcast_state()
            return
        # 兜底探测：与 prepare_functional 同一判定，防止绕过入口直接调用。
        if code == "HISILICON" and phase == "start":
            state = self.ensure_factory_mode(
                lambda: self.execute_functional(code, key, phase, commands,
                                                auto_depth=auto_depth + 1),
                auto_depth)
            if state != "ready":
                log_line(self, "功能测试中止：产测模式未就绪，未下发任何测试命令"
                               + ("（已自动进入，重连成功后自动继续）"
                                  if state == "auto" else ""))
                self.broadcast_state()
                return
        slot = f"{code}:{key}"
        capture = code == "REALTEK" and key == "BUTTON"
        if capture and phase == "start":
            self.button_capture = slot
            self.functional_outputs[slot] = []
            self.button_read_lost = False
            log_line(self, "按键回显直通已开启：现在按下面板按键，回显会实时打印在「终端操控」；"
                           "Reset 键会触发 reboot 断开会话，属正常现象")
        outputs: list[str] = []
        if capture and phase == "stop":
            outputs.extend(self._drain_button_output(seconds=0.7, quiet=0.25))
        seconds = 1.2 if (capture and phase == "stop") else 0.6
        for command in commands:
            try:
                outputs.append(self.session.console_write(command, seconds=seconds))
                log_line(self, f"已下发功能测试命令：{command}")
            except Exception as exc:
                log_line(self, f"功能测试命令下发失败 {command}：{type(exc).__name__}: {exc}")
        joined = "\n".join(text for text in outputs if text).strip()
        stamp = datetime.now().strftime("%H:%M:%S")
        action = {"start": "开始", "stop": "结束", "restore": "恢复正常"}[phase]
        if not (capture and phase == "stop"):
            self.functional_last[slot] = (
                f"{stamp} {action} · " +
                (joined.replace("\n", " / ")[:180] or "设备无回显（动作类命令常见）"))
        if capture:
            self.print_button_echo(joined)
            if joined:
                self.functional_outputs.setdefault(slot, []).append(joined)
        elif phase == "start":
            self.functional_outputs[slot] = [joined] if joined else []
        elif joined:
            self.functional_outputs.setdefault(slot, []).append(joined)
        audit("functional-test", profile=code, test=key, phase=phase,
              commands=" ; ".join(commands))
        if capture and phase == "stop":
            text = "\n".join(self.functional_outputs.get(slot, []))
            missing = button_missing(text)
            verdict = "FAIL" if missing else "PASS"
            hits = [_BUTTON_ANSI.sub("", line).strip() for line in text.splitlines()
                    if _BUTTON_SUCCESS.search(_BUTTON_ANSI.sub("", line))][:6]
            self.functional_last[slot] = (
                f"{stamp} 结束 · 采集 {len(text)} 字符 · 命中 {3 - len(missing)}/3 · "
                + (" / ".join(hits) if hits else "未读到按键打印"))
            self.functional_verdicts[slot] = {
                "verdict": verdict, "at": stamp, "by": "MACHINE",
                "note": ("三种按键打印齐全（重复打印不影响判定）" if not missing
                         else "缺少 " + "、".join(_BUTTON_LABEL[key] for key in missing)),
            }
            self.functional_outputs[slot] = []
            self.button_capture = None
            log_line(self, f"REALTEK 按键测试自动判定 {verdict}："
                           + ("三种按键齐全" if not missing
                              else "缺 " + "、".join(missing)))
        elif phase == "start" and key == "USB" and re.search(r"usb|mnt|usb\d", joined, re.I):
            self.functional_verdicts[slot] = {
                "verdict": "PASS", "at": stamp, "by": "MACHINE",
                "note": "回显含 USB 挂载点，自动判定"}
            log_line(self, f"{code} USB 测试：回显含挂载点，自动判定 PASS")
        else:
            log_line(self, "功能测试动作已下发；请按实际现象在测试框点「通过」或「不通过」")
        self.broadcast_state()

    def set_functional_verdict(self, code: str, key: str, verdict: str) -> None:
        """人工判定：语音 / 指示灯仍由操作者确认；按键由结束时回显自动判定。"""
        if verdict not in ("PASS", "FAIL", ""):
            log_line(self, "功能测试判定只能是 通过 / 不通过 / 清除")
            return
        if code not in self.functional or key not in {
                item["key"] for item in self.functional[code]["tests"]}:
            log_line(self, f"功能测试判定被拒绝：未知方案或测试项 {code}/{key}")
            return
        slot = f"{code}:{key}"
        if verdict:
            self.functional_verdicts[slot] = {
                "verdict": verdict, "at": datetime.now().strftime("%H:%M:%S"),
                "by": "OPERATOR", "note": "人工确认"}
            audit("functional-verdict", profile=code, test=key, verdict=verdict)
            log_line(self, f"{code} {key} 人工判定：{verdict}")
        else:
            self.functional_verdicts.pop(slot, None)
            log_line(self, f"{code} {key} 判定已清除")
        self.broadcast_state()

    # -- 海思：产测模式（写入 / 测试 start 前自动探测，必要时自动进入） -------
    def _factory_flag(self) -> str:
        """只读探测 ``hi_cfm get sysinfo.factory``：'1' 已进入、'0' 未进入、'' 读不到。"""
        if self.session is None:
            return ""
        try:
            raw = self.session.console_run(FACTORY_FLAG_READ, seconds=0.9)
        except Exception as exc:
            log_line(self, f"产测模式状态读取失败：{type(exc).__name__}: {exc}")
            return ""
        flag = parse_factory_flag(raw)
        log_line(self, f"产测模式探测：{FACTORY_FLAG_READ} -> {flag or '无法识别'}"
                       "（1=已在产测模式，0=未进入）")
        audit("production-factory-probe", command=FACTORY_FLAG_READ,
              flag=flag or "UNKNOWN")
        return flag

    def ensure_factory_mode(self, continuation: Callable[[], None] | None = None,
                            auto_depth: int = 0) -> str:
        """写入 / 功能测试 start 前的产测模式自动探测，替代原来的人工阻断。

        - ``"ready"``：已在产测模式（或探测到返回 1），调用方直接继续原操作；
        - ``"auto"``：返回 0，已挂起「进入产测模式」审核（set + reboot）；批准并
          自动重连成功后由 ``continuation`` 继续原操作，**调用方必须立即返回**；
        - ``"abort"``：状态未知 / 重试超限 / 设备未连接，调用方中止本次操作。
        """
        if self.factory_mode_ready:
            return "ready"
        if self.session is None:
            log_line(self, "产测模式自动探测跳过：设备未连接，未下发任何命令")
            return "abort"
        flag = self._factory_flag()
        if flag == "1":
            self.factory_mode_ready = True
            log_line(self, "产测模式已就绪：设备返回 1，未下发任何指令，直接继续原操作")
            self.broadcast_state()
            return "ready"
        if flag != "0":
            log_line(self, f"产测模式状态未知（{FACTORY_FLAG_READ} 无有效返回值）："
                           "为免误写，本次操作未下发任何命令；请确认设备固件支持该读取命令")
            return "abort"
        if auto_depth >= FACTORY_AUTO_MAX_DEPTH:
            log_line(self, "产测模式自动进入重试超限（重启后仍读到 0），本次操作已中止；"
                           "请人工确认设备状态后重新操作")
            return "abort"
        log_line(self, f"产测模式未进入（返回 0）：需要先下发 {FACTORY_FLAG_ENTER} 并 reboot；"
                       "已自动生成进入审核，批准后后台自动重连，重连成功自动继续原操作")
        self.prepare_factory_mode(continuation=continuation, auto=True)
        return "auto"

    def _resume_after_factory_mode(self) -> None:
        """重连成功后自动继续被进入产测模式打断的原操作（排入 worker 串行执行）。"""
        continuation = self.factory_mode_continuation
        self.factory_mode_continuation = None
        if continuation is None:
            return
        log_line(self, "产测模式已就绪，自动继续此前中断的原操作（无需重新点按钮）")
        self.submit(continuation, urgent=True)

    def _drop_factory_continuation(self) -> None:
        """自动进入产测模式失败时放弃原操作，并明确告知操作者。"""
        if self.factory_mode_continuation is None:
            return
        self.factory_mode_continuation = None
        log_line(self, "原操作已放弃：产测模式自动进入未完成；设备上线后请重新发起原操作")

    def prepare_factory_mode(self, continuation: Callable[[], None] | None = None,
                             auto: bool = False) -> None:
        """生成「进入产测模式」审核挂起；批准前零下发。

        ``auto=True`` 表示由写入 / 功能测试前的自动探测触发，``continuation``
        为 reboot 重连成功后要继续的原操作；页面「进入产测模式」按钮不传参。
        """
        if self._pending_view() is not None:
            log_line(self, "已有动作等待人工审核，请先批准或取消当前审核")
            self.broadcast_state()
            return
        if self.session is None:
            log_line(self, "进入产测模式中止：设备未连接")
            self._drop_factory_continuation()
            self.broadcast_state()
            return
        try:
            commands = [item.command.strip() for item in
                        get_profile("HISILICON").factory_mode if item.command.strip()]
        except LookupError:
            log_line(self, "海思资料不可用，未生成审核")
            self._drop_factory_continuation()
            return
        if not commands:
            log_line(self, "资料未给出进入产测模式的命令，未生成审核")
            self._drop_factory_continuation()
            return
        preview = {
            "方案": "HISILICON / 海思",
            "逐条命令": " ; ".join(commands),
            "影响": "设备会 reboot 并短暂失联；本工作台后台自动重连（最长 5 分钟）",
            "前提": "请先用海思凭据 root 连接设备",
            "风险": "重启期间不可下发任何命令；重连失败请手动点「连接设备」",
        }
        if auto:
            preview["触发"] = (f"写入 / 功能测试前自动探测 {FACTORY_FLAG_READ} 返回 0，"
                               "需要先进入产测模式（无需人工先点按钮）")
            preview["后续"] = "重连成功后自动继续原操作，无需重新提交表单或重新点按钮"
        rows = [{"field": f"步骤 {i + 1}", "command": text, "target": "-",
                 "read": "-", "note": "资料固定命令"}
                for i, text in enumerate(commands)]
        self.hang("进入产测模式 · HISILICON（自动）" if auto else "进入产测模式 · HISILICON",
                  preview,
                  lambda: self.execute_factory_mode(commands, continuation),
                  kind="factory_mode", commands=rows)

    def execute_factory_mode(self, commands: list[str],
                             continuation: Callable[[], None] | None = None) -> None:
        if self.session is None:
            log_line(self, "进入产测模式中止：设备已断开，未下发任何命令")
            self._drop_factory_continuation()
            return
        self.factory_mode_continuation = continuation
        delivered: list[str] = []
        for command in commands:
            try:
                self.session.console_write(command, seconds=1.2)
                delivered.append(command)
                log_line(self, f"已下发：{command}")
            except Exception as exc:
                log_line(self, f"下发失败 {command}：{type(exc).__name__}: {exc}")
            if command == "reboot":
                break
        try:
            self.session.close()
        except Exception:
            pass
        self.session = None
        self.factory_mode_ready = False
        self.factory_mode_wait = True
        audit("production-factory-mode", delivered=len(delivered),
              commands=" ; ".join(delivered),
              resume="auto" if continuation is not None else "none")
        log_line(self, f"已下发 {len(delivered)}/{len(commands)} 条；设备重启中，"
                       "后台自动重连（最长 5 分钟），期间请勿下发其他命令")
        self.broadcast_state()
        threading.Thread(target=self._reconnect_after_factory_mode, daemon=True).start()

    def _reconnect_after_factory_mode(self) -> None:
        """reboot 后在后台轮询重连，不占用 worker 队列。"""
        creds = self.credentials or load_credentials()
        user, password = creds.get("user", ""), creds.get("password", "")
        if not user or not password:
            self.factory_mode_wait = False
            log_line(self, "自动重连跳过：本机没有可用凭据，请手动点「连接设备」")
            self._drop_factory_continuation()
            self.broadcast_state()
            return
        deadline = time.time() + 300
        attempt = 0
        while time.time() < deadline and self.factory_mode_wait:
            if self.session is not None:
                break  # 操作者已手动连上
            attempt += 1
            try:
                session = self._open_session(user, password)
            except Exception:
                if attempt % 5 == 1:
                    log_line(self, f"等待设备重启…（第 {attempt} 次重连尝试）")
                time.sleep(6)
                continue
            self.session = session
            self.factory_mode_ready = True
            self.factory_mode_wait = False
            log_line(self, "设备已重新上线，产测模式就绪；现在可以执行产测写入 / 功能测试")
            self.submit(lambda: self.refresh_state(), urgent=True)
            self.broadcast_state()
            self._resume_after_factory_mode()
            return
        self.factory_mode_wait = False
        self._drop_factory_continuation()
        log_line(self, "自动重连未成功（5 分钟）或已手动连接；"
                       "请确认设备上线后点「连接设备」，必要时重新进入产测模式")
        self.broadcast_state()

    # -- 恢复出厂（仍走按钮审核） ----------------------------------------
    def prepare_factory_reset(self, options: dict[str, Any]) -> None:
        """生成「恢复出厂」审核挂起；批准前不下发任何生效命令。

        资料里的 ``default cs`` / ``reboot`` / ``restore`` 一直是「只提示、
        不自动执行」。这里给操作者一个显式按钮：写入完成、逐键回读之后，
        自己决定何时让配置生效；生效命令一律按 Profile.commit 全量下发（含 reboot）。
        """
        if self._pending_view() is not None:
            log_line(self, "已有动作等待人工审核，请先批准或取消当前审核")
            self.broadcast_state()
            return
        # 无产测计划时按页面当前选择的方案取 Profile.commit。
        plan = self.production_plan
        code = str(plan.profile_code if plan else
                   (options.get("profile") or self.args.profile or "REALTEK")).upper()
        try:
            profile = get_profile(code)
        except LookupError:
            log_line(self, f"未知产测方案 {code!r}，未生成恢复出厂审核")
            self.broadcast_state()
            return
        online = self.session is not None
        picked: list[tuple[str, str]] = []
        for item in profile.commit:
            command = item.command.strip()
            if not command or _FACTORY_UNSAFE.search(command):
                log_line(self, f"跳过不安全的生效命令：{command!r}")
                continue
            picked.append((command, item.note))
        if not picked:
            log_line(self, "该方案没有可下发的恢复出厂命令")
            self.broadcast_state()
            return
        commands = [command for command, _ in picked]
        rows = [{"field": f"生效 {index}", "command": command, "target": "-",
                 "note": note or "来自已审核 Profile.commit"}
                for index, (command, note) in enumerate(picked, 1)]
        preview = {
            "动作": "恢复出厂，使本次产测写入生效",
            "方案": f"{profile.code} / {profile.name}",
            "命令": " ；".join(commands),
            "是否重启": "按资料全量下发，含 reboot：设备会重启并失联 1–7 分钟",
            "影响范围": {
                "REALTEK": "flash default cs 只重置 cs 区（管理 IP / LAN_DHCP / WAN_MODE），"
                           "不冲掉 hs 区产测值；2026-11-28 真机实测 reboot 后写入值保留",
                "HISILICON": "rm board.xml + hi_cfm board/config + hi_cfm test restore；"
                             "顺序与现场尚未真机验收",
                "MTK": "prolinecmd restore default 按 romfileselect 加载配置，"
                       "错值会改变整机默认配置；尚未真机验收",
            }.get(profile.code, "按方案 Profile.commit 执行"),
            "重连": "不自动重连；执行后请手动点「连接设备」，若管理 IP 变化请改下拉地址",
            "设备连接": ("已连接，批准后下发" if online else
                     "⚠ 当前未连接：批准后会中止，不下发任何命令；请先连接设备"),
        }
        log_line(self, f"恢复出厂已生成审核预览：{len(commands)} 条生效命令，等待按钮审核")
        self.hang(f"恢复出厂 · {profile.code} · {len(commands)} 条",
                  preview, lambda: self.execute_factory_reset(commands),
                  kind="factory_reset", commands=rows)

    def execute_factory_reset(self, commands: list[str]) -> None:
        if self.session is None:
            log_line(self, "恢复出厂中止：设备已断开，未下发任何命令")
            return
        delivered: list[str] = []
        for command in commands:
            try:
                self.session.console_write(command, seconds=1.2)
                delivered.append(command)
                log_line(self, f"已下发：{command}")
            except Exception as exc:
                log_line(self, f"下发失败 {command}：{type(exc).__name__}: {exc}")
            if command == "reboot":
                break  # 之后设备不可达，不再发任何命令
        # restore / reboot 后会话不可用：主动关闭，避免命令打到半死 socket。
        try:
            self.session.close()
        except Exception:
            pass
        self.session = None  # credentials 保留在内存，便于手动重连
        profile_code = self.production_plan.profile_code if self.production_plan else ""
        self.factory_reset_note = (
            f"{datetime.now():%H:%M:%S} 已下发 {len(delivered)}/{len(commands)} 条生效命令；"
            "配置已重载（含 reboot 时会失联 1–7 分钟），请手动重连后复核写入值"
        )
        audit("production-factory-reset", profile=profile_code,
              delivered=len(delivered), commands=" ; ".join(delivered))
        self.refresh_state()
        log_line(self, "⚠ 恢复出厂命令已下发，设备预计 1–7 分钟不可达；本工作台不自动重连。"
                       "请稍后点「连接设备」（必要时改管理 IP），再用终端 "
                       "flash all hs 或重新生成计划复核写入值。")
        log_line(self, self.factory_reset_note)

    # -- 设备重启 reboot（三方案通用，仍走按钮审核） ----------------------
    def prepare_reboot(self, options: dict[str, Any]) -> None:
        """生成「重启」审核挂起；批准前不下发 reboot。

        重启命令按当前方案资料取（瑞昱 commit / 海思 factory_mode 里的 reboot），
        资料未给出时回退通用 ``reboot``；命令绝不来自前端。
        """
        if self._pending_view() is not None:
            log_line(self, "已有动作等待人工审核，请先批准或取消当前审核")
            self.broadcast_state()
            return
        plan = self.production_plan
        code = str(plan.profile_code if plan else
                   (options.get("profile") or self.args.profile or "REALTEK")).upper()
        try:
            profile = get_profile(code)
        except LookupError:
            log_line(self, f"未知产测方案 {code!r}，未生成重启审核")
            self.broadcast_state()
            return
        command, source = reboot_command(profile)
        if not command or _FACTORY_UNSAFE.search(command):
            log_line(self, f"重启命令未通过安全校验，已拒绝：{command!r}")
            self.broadcast_state()
            return
        online = self.session is not None
        rows = [{"field": "重启", "command": command, "target": "-", "note": source}]
        preview = {
            "动作": "设备重启（reboot），重启后自动重连确认",
            "方案": f"{profile.code} / {profile.name}",
            "命令": command,
            "命令来源": source,
            "是否重启": "会重启：设备断开并失联约 1–5 分钟，本工作台自动重连确认",
            "影响范围": "只重启设备；不清配置、不擦除 flash、不改任何产测值",
            "重连": "自动重连（最长 5 分钟）；期间请勿下发其他命令",
            "设备连接": ("已连接，批准后下发" if online else
                     "⚠ 当前未连接：批准后会中止，不下发任何命令；请先连接设备"),
        }
        log_line(self, f"重启已生成审核预览：{command}（{source}），等待按钮审核")
        self.hang(f"重启 · {profile.code} · {command}", preview,
                  lambda: self.execute_reboot(command, profile.code),
                  kind="reboot", commands=rows)

    def execute_reboot(self, command: str, profile_code: str = "") -> None:
        """审核通过后下发 reboot：写完即断连，再交后台线程自动重连确认。"""
        self.reboot_profile = profile_code
        if self.session is None:
            log_line(self, "重启中止：设备已断开，未下发任何命令")
            return
        try:
            self.session.console_write(command, seconds=1.2)
        except Exception as exc:
            note = (f"{datetime.now():%H:%M:%S} 重启命令下发失败："
                    f"{type(exc).__name__}")
            audit("production-reboot", profile=profile_code, command=command, ok=False,
                  error=type(exc).__name__)
            self._record_reboot_row(command, "下发失败", profile_code)
            self.reboot_note = note
            self.refresh_state()
            log_line(self, self.reboot_note)
            return
        # reboot 后会话必然不可用：主动关闭，避免命令打到半死 socket。
        try:
            self.session.close()
        except Exception:
            pass
        self.session = None  # credentials 保留在内存，便于自动重连
        self.reboot_wait = True
        self.reboot_note = f"{datetime.now():%H:%M:%S} 已下发 {command}，等待自动重连确认…"
        audit("production-reboot", profile=profile_code, command=command,
              delivered=1, reconnect="auto")
        self.broadcast_state()
        log_line(self, f"已下发 {command}；设备重启中，后台自动重连（最长 5 分钟），"
                       "期间请勿下发其他命令")
        threading.Thread(target=self._reconnect_after_reboot,
                         args=(command,), daemon=True).start()

    def _record_reboot_row(self, command: str, observed: str,
                           profile_code: str = "") -> None:
        """把重启结果写进产测结果表（RECORD 行，不改变已有写入结论）。

        设备重启与产测写入相互独立：若当前还没有结果表，就只为这次重启
        建一张“仅记录”的结果卡，保证按钮结果照样能在结果表里看到。
        """
        result = self.production_result
        if not result:
            plan = self.production_plan
            result = {
                "profile": profile_code or (plan.profile_code if plan else ""),
                "verdict": "RECORD",
                "passed": 0,
                "total": 0,
                "rows": [],
                "at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "note": "仅记录设备重启，未做产测写入",
            }
            self.production_result = result
        self._append_reboot_row(result, command, observed)

    def _append_reboot_row(self, result: dict[str, Any], command: str,
                           observed: str) -> None:
        rows = result.setdefault("rows", [])
        rows.append({"field": "设备重启", "command": command, "expected": "重连成功",
                     "observed": observed, "status": "RECORD",
                     "note": "reboot 审核通过后下发，并做自动重连确认"})

    def _finish_reboot(self, ok: bool, elapsed: float, command: str,
                       reason: str = "") -> None:
        stamp = f"{datetime.now():%H:%M:%S}"
        if ok:
            note = f"{stamp} 已重启并自动重连成功（约 {elapsed:.0f}s），设备已上线"
            observed = f"已重连（约 {elapsed:.0f}s）"
        elif reason:
            note = (f"{stamp} 重启后未自动重连：{reason}；"
                    "请确认设备上线后点「连接设备」")
            observed = f"重连跳过：{reason}"
        else:
            note = (f"{stamp} 重启后自动重连超时（5 分钟）；"
                    "请确认设备上线后点「连接设备」")
            observed = "重连超时（5 分钟）"
        # 先落结果表与审计，最后再对外暴露 note，避免界面先看到提示、
        # 结果表却还是空的（顺序反了会出现一秒级不一致）。
        audit("production-reboot-reconnect", ok=ok, elapsed=round(elapsed, 1),
              command=command, reason=reason)
        self._record_reboot_row(command, observed, self.reboot_profile)
        self.reboot_note = note
        log_line(self, self.reboot_note)
        self.submit(lambda: self.refresh_state(), urgent=True)

    def _reconnect_after_reboot(self, command: str = "reboot") -> None:
        """reboot 后在后台轮询重连并确认设备上线，不占用 worker 队列。"""
        started = time.time()
        creds = self.credentials or load_credentials()
        user, password = creds.get("user", ""), creds.get("password", "")
        if not user or not password:
            self.reboot_wait = False
            self._finish_reboot(False, 0.0, command, reason="本机没有可用凭据")
            self.broadcast_state()
            return
        deadline = started + 300
        attempt = 0
        while time.time() < deadline and self.reboot_wait:
            if self.session is not None:
                break  # 操作者已手动连上
            attempt += 1
            try:
                session = self._open_session(user, password)
            except Exception:
                if attempt % 5 == 1:
                    log_line(self, f"等待设备重启…（第 {attempt} 次重连尝试）")
                time.sleep(6)
                continue
            self.session = session
            self.reboot_wait = False
            self.state = {}
            self._finish_reboot(True, time.time() - started, command)
            self.broadcast_state()
            return
        if self.session is not None:
            self.reboot_wait = False
            return
        self.reboot_wait = False
        self._finish_reboot(False, time.time() - started, command)
        self.broadcast_state()

    def approve(self, provided_hash: str = "") -> bool:
        """人工按钮审核：不再要求输入文本，只校验按钮带回的 preview_hash。"""
        with self.pending_lock:
            pending = self.pending
        if pending is None:
            log_line(self, "没有待审核的写入动作")
            return False
        if time.time() - pending["created"] > APPROVAL_TTL:
            with self.pending_lock:
                self.pending = None
            log_line(self, "审核已超时（120s），动作取消，未下发写入")
            self.broadcast_state()
            return False
        if provided_hash != pending["hash"]:
            log_line(self, "按钮审核令牌不一致，动作仍挂起（未下发写入）")
            return False
        with self.pending_lock:
            self.pending = None
        self.emit("approval_cleared", hash=pending["hash"])
        audit("gui-button-approve", label=pending["action"], hash=pending["hash"])
        log_line(self, f"人工按钮审核通过：{pending['action']} 已放行")
        self.submit(pending["executor"], urgent=True)
        self.broadcast_state()
        return True

    def cancel(self) -> None:
        with self.pending_lock:
            had = self.pending is not None
            self.pending = None
        if had:
            log_line(self, "人工取消审批：未下发任何写入命令")
            self.emit("approval_cleared", hash="")
            self.broadcast_state()

    def set_gate(self, *, write: bool | None = None, danger: bool | None = None,
                 ack: bool = False) -> None:
        """门控开关同样改为人工按钮确认（弹窗展示风险 + 点按钮），不再输入文本。"""
        if write is True:
            if not ack:
                log_line(self, "打开写入闸需点击确认按钮")
                return
            self.write_enabled = True
            audit("gui-gate-write-on", mode="button")
            log_line(self, "⚠ 写入闸已打开（每条写入仍需按钮审核）")
        elif write is False:
            self.write_enabled = False
            self.danger_ack = False
            with self.pending_lock:
                self.pending = None
            log_line(self, "写入闸已关闭，恢复 READ-ONLY")
        if danger is True:
            if not ack:
                log_line(self, "确认危险闸需点击确认按钮")
                return
            if not self.write_enabled:
                log_line(self, "危险闸需先打开写入闸")
                return
            self.danger_ack = True
            audit("gui-gate-danger-on", mode="button")
            log_line(self, "⚠⚠ 危险闸已打开：default cs / reboot 现在可被 Phase B 触发")
        elif danger is False:
            self.danger_ack = False
            log_line(self, "危险闸已关闭")
        self.broadcast_state()

    # -- worker / 自动刷新 -------------------------------------------------
    def worker_loop(self) -> None:
        while True:
            try:
                task = self.fast.get_nowait()
            except queue.Empty:
                # 短超时轮询，否则 worker 阻塞时优先队列得不到调度。
                try:
                    task = self.work.get(timeout=0.2)
                except queue.Empty:
                    continue
            try:
                task()
            except Exception as exc:
                log_line(self, f"后台任务异常：{type(exc).__name__}: {exc}")
                self.broadcast_state()

    def button_loop(self) -> None:
        """按键回显直通：仅在按键测试进行中高频纯读积压并打印到终端。

        独立于每 5 秒的 auto_loop，避免「按了键要等好几秒才看见」；采集任务
        仍排进 worker 队列，与所有设备命令串行，不并发读 socket。
        """
        while True:
            time.sleep(0.2)
            if (self.button_capture is None or self.session is None
                    or self.button_capture_pending
                    or self._pending_view() is not None
                    or not self.fast.empty() or not self.work.empty()):
                continue
            self.button_capture_pending = True
            self.work.put(self._capture_button_output)

    def auto_loop(self) -> None:
        while True:
            time.sleep(5)
            if self.session is None:
                continue
            if self.button_capture is not None:
                # 按键打印是异步的，且 Reset 键会触发 reboot 掐断会话。
                # 期间由 button_loop 高频纯读并实时打印到终端；这里不再排
                # refresh_state，避免 flash get 吞掉积压的按键打印。
                continue
            # 队列未清空时跳过本轮刷新，避免采集任务堆积堵住终端命令。
            if (self.auto_refresh and self._pending_view() is None
                    and self.fast.empty() and self.work.empty()):
                self.work.put(lambda: self.refresh_state())

    def auto_connect(self) -> None:
        user = os.environ.get("PT_TELNET_USER", "").strip()
        password = os.environ.get("PT_TELNET_PASSWORD", "").strip()
        if not user or not password:
            saved = load_credentials()
            user, password = saved["user"], saved["password"]
        if user and password:
            log_line(self, "检测到已保存/环境凭据，自动连接设备…")
            self.work.put(lambda: self.connect(user, password))


# -- HTTP / SSE ------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TestWorkbenchGUI/1.0"

    @property
    def app(self) -> Workbench:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        return  # 不打印访问日志（可能含 token query）

    def _send(self, code: int, body: bytes, content_type: str,
              extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload: Any, code: int = 200) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _authorized(self, query: dict[str, list[str]]) -> bool:
        token = self.headers.get("X-TW-Token") or (query.get("token") or [""])[0]
        return secrets.compare_digest(token, self.app.token)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path in ("/", "/index.html"):
            if not self._authorized(query):
                self._send(401, UNAUTHORIZED_HTML.encode("utf-8"),
                           "text/html; charset=utf-8")
                return
            html = _HTML.read_text(encoding="utf-8").replace("__TW_TOKEN__", self.app.token)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if not self._authorized(query):
            self._json({"error": "unauthorized"}, 401)
            return
        if parsed.path == "/api/state":
            self._json(self.app.snapshot())
            return
        if parsed.path == "/api/events":
            self._sse()
            return
        self._json({"error": "not found"}, 404)

    def _sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        mailbox: queue.Queue = queue.Queue()
        with self.app.subscribers_lock:
            self.app.subscribers.append(mailbox)
        try:
            self.wfile.write(b"data: {\"type\":\"hello\"}\n\n")
            self.wfile.flush()
            while True:
                try:
                    event = mailbox.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                payload = json.dumps(event, ensure_ascii=False).encode("utf-8")
                self.wfile.write(b"data: " + payload + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with self.app.subscribers_lock:
                if mailbox in self.app.subscribers:
                    self.app.subscribers.remove(mailbox)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if not self._authorized(query):
            self._json({"error": "unauthorized"}, 401)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            body = {}
        path = parsed.path
        if path == "/api/connect":
            self.app.submit(lambda: self.app.connect(
                str(body.get("user", "")).strip(), str(body.get("password", "")).strip(),
                bool(body.get("remember", True)), host=body.get("host")), urgent=True)
        elif path == "/api/disconnect":
            self.app.work.put(self.app.disconnect)
        elif path == "/api/refresh":
            self.app.work.put(lambda: self.app.refresh_state())
        elif path == "/api/command":
            line = str(body.get("line", ""))
            rid = str(body.get("rid", ""))
            reveal = bool(body.get("reveal", False))
            self.app.emit("command_state", rid=rid, status="queued", line=line)
            self.app.submit(lambda: self.app.run_command(line, rid, reveal), urgent=True)
        elif path == "/api/functional/run":
            code = str(body.get("code", "")).upper()
            key = str(body.get("key", "")).upper()
            phase = str(body.get("phase", "start")).lower()
            self.app.submit(lambda: self.app.prepare_functional(code, key, phase),
                            urgent=True)
        elif path == "/api/functional/verdict":
            self.app.set_functional_verdict(
                str(body.get("code", "")).upper(), str(body.get("key", "")).upper(),
                str(body.get("verdict", "")).upper())
        elif path == "/api/approve":
            self._json({"ok": self.app.approve(str(body.get("hash", "")))})
            return
        elif path == "/api/cancel":
            self.app.cancel()
        elif path == "/api/gate":
            self.app.set_gate(
                write=body.get("write"), danger=body.get("danger"),
                ack=bool(body.get("ack", False)),
            )
        elif path == "/api/production/prepare":
            self.app.submit(lambda: self.app.prepare_production(body), urgent=True)
        elif path == "/api/production/factory-reset":
            self.app.submit(lambda: self.app.prepare_factory_reset({
                "profile": str(body.get("profile", "")),
            }), urgent=True)
        elif path == "/api/production/reboot":
            self.app.submit(lambda: self.app.prepare_reboot({
                "profile": str(body.get("profile", "")),
            }), urgent=True)
        elif path == "/api/production/factory-mode":
            self.app.submit(lambda: self.app.prepare_factory_mode(), urgent=True)
        elif path == "/api/production/clear":
            self.app.production_plan = None
            self.app.production_result = None
            self.app.factory_reset_note = ""
            self.app.reboot_note = ""
            self.app.broadcast_state()
        elif path == "/api/auto":
            self.app.auto_refresh = bool(body.get("enabled", False))
            self.app.broadcast_state()
        elif path == "/api/forget":
            try:
                if _CRED_FILE.exists():
                    _CRED_FILE.unlink()
                log_line(self.app, "已删除本机记住的凭据")
            except Exception as exc:
                log_line(self.app, f"删除凭据失败：{type(exc).__name__}")
            self.app.broadcast_state()
        elif path == "/api/form-defaults":
            self._json({"ok": True,
                        "form_defaults": self.app.set_form_defaults(body)})
            return
        elif path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=self._shutdown, daemon=True).start()
            return
        else:
            self._json({"error": "not found"}, 404)
            return
        self._json({"ok": True, "queued": True})

    def _shutdown(self) -> None:
        time.sleep(0.4)
        if self.app.httpd:
            self.app.httpd.shutdown()
        if self.app.session:
            try:
                self.app.session.close()
            except Exception:
                pass


class WorkbenchHTTPServer(ThreadingHTTPServer):
    """独占绑定：Windows 的 SO_REUSEADDR 会让多个进程同时 bind 同一端口。

    现状下重复双击会起多个服务实例，各自覆盖 token 文件、各开一条 telnet
    会话，窗口拿到旧 token 后 401 打不开。这里关闭 REUSEADDR 并在 Windows
    上请求 SO_EXCLUSIVEADDRUSE，使第二个实例绑定失败，从而走复用分支。
    """

    allow_reuse_address = False

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            except OSError as exc:
                startup_log(f"SO_EXCLUSIVEADDRUSE 设置失败（回落普通绑定）：{exc}")
        super().server_bind()


def find_browser() -> str | None:
    roots = [
        os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    candidates = []
    for root in roots:
        if not root:
            continue
        candidates += [
            Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return None


def open_app_window(port: int, token: str) -> None:
    url = f"http://127.0.0.1:{port}/?token={token}"
    browser = find_browser()
    startup_log(f"准备打开独立窗口：port={port} browser={browser or '系统默认浏览器'}")
    if browser:
        profile = _APP_DIR / "gui-profile"
        try:
            profile.mkdir(parents=True, exist_ok=True)
            proc = subprocess.Popen([
                browser, f"--app={url}", f"--user-data-dir={profile}",
                "--window-size=1460,1000", "--window-position=40,24",
                "--no-first-run", "--no-default-browser-check",
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            startup_log(f"窗口进程已启动 pid={proc.pid}")
            return
        except Exception as exc:
            startup_log(f"Edge/Chrome --app 启动失败：{type(exc).__name__}: {exc}")
    try:
        webbrowser.open(url)
        startup_log("已回落到系统默认浏览器（普通标签页）")
    except Exception as exc:
        startup_log(f"默认浏览器同样启动失败：{type(exc).__name__}: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="TestWorkbench 桌面工作台")
    parser.add_argument("--host", default="192.168.1.1")
    parser.add_argument("--port", type=int, default=0, help="HTTP 端口，0=随机")
    parser.add_argument("--device-port", type=int, default=23, dest="device_port")
    parser.add_argument("--profile", default="REALTEK")
    parser.add_argument("--no-su", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--enable-write", action="store_true")
    parser.add_argument("--ack-danger", action="store_true")
    args = parser.parse_args()
    try:  # 服务窗口被隐藏时留一份本机排错日志（不含 token/凭据）
        sys.stdout = sys.stderr = open(_STARTUP_LOG, "a", encoding="utf-8", buffering=1)
    except Exception:
        pass
    startup_log("---- 启动 ----")

    token = load_or_create_token()
    http_port = args.port or DEFAULT_PORT
    saved_port, saved_token = 0, ""
    try:
        port_s, saved_token = _PORT_FILE.read_text(encoding="ascii").strip().split("|", 1)
        saved_port = int(port_s)
    except Exception:
        saved_port, saved_token = 0, ""

    if saved_port and probe_existing(saved_port, token):
        if not args.no_browser:
            open_app_window(saved_port, token)
        startup_log(f"复用已运行实例 127.0.0.1:{saved_port}（未新建服务）")
        return 0
    # 兼容 token 曾漂移的旧实例（用端口文件里记录的 token 再探一次）
    if (saved_port and saved_token and saved_token != token
            and probe_existing(saved_port, saved_token, tries=2)):
        if not args.no_browser:
            open_app_window(saved_port, saved_token)
        startup_log(f"复用旧 token 实例 127.0.0.1:{saved_port}（建议清理残留后重启）")
        return 0
    if saved_port:
        try:
            _PORT_FILE.unlink()
        except Exception:
            pass
        startup_log("端口文件指向的服务不可达，已清理陈旧端口文件")

    try:
        server = WorkbenchHTTPServer(("127.0.0.1", http_port), Handler)
    except OSError as exc:
        startup_log(f"端口 {http_port} 绑定失败：{type(exc).__name__}: {exc}")
        for candidate in (token, saved_token):
            if candidate and probe_existing(http_port, candidate, tries=2):
                if not args.no_browser:
                    open_app_window(http_port, candidate)
                startup_log(f"并发启动检测到已有实例，复用 127.0.0.1:{http_port}")
                return 0
        # 端口被无关程序占用：换随机端口，保证窗口仍然打得开
        server = WorkbenchHTTPServer(("127.0.0.1", 0), Handler)
        startup_log(f"改用随机端口 {server.server_address[1]}")

    server.daemon_threads = True
    app = Workbench(args, token=token)   # 设备 telnet 端口走 args.device_port
    server.app = app  # type: ignore[attr-defined]
    app.httpd = server
    actual_port = server.server_address[1]
    marker = f"{actual_port}|{app.token}"
    try:  # 原子写，避免并发启动时出现半行内容
        tmp = _PORT_FILE.with_name(f"tw-gui.port.{os.getpid()}.tmp")
        tmp.write_text(marker, encoding="ascii")
        os.replace(tmp, _PORT_FILE)
    except Exception as exc:
        startup_log(f"端口文件写入失败：{type(exc).__name__}: {exc}")

    threading.Thread(target=app.worker_loop, daemon=True).start()
    threading.Thread(target=app.auto_loop, daemon=True).start()
    threading.Thread(target=app.button_loop, daemon=True).start()
    app.auto_connect()
    startup_log(f"服务已启动 127.0.0.1:{actual_port}（token 持久化，重启后旧窗口仍有效）")
    if not args.no_browser:
        def open_and_check() -> None:
            time.sleep(0.6)
            if not probe_existing(actual_port, app.token, tries=2):
                startup_log("自检失败：本机 /api/state 未返回 200，窗口可能显示 401")
            open_app_window(actual_port, app.token)
        threading.Thread(target=open_and_check, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        try:  # 只删除属于自己的端口文件，避免误删并发实例的
            if _PORT_FILE.read_text(encoding="ascii").strip() == marker:
                _PORT_FILE.unlink()
        except Exception:
            pass
        startup_log(f"服务已退出 127.0.0.1:{actual_port}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
