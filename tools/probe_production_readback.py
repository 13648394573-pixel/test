"""产测 ONU 只读现场探查工具（telnet；兼容 Python 3.13 已移除 telnetlib）。

用途：在真机上验证 ``VendorProfile.reads`` 声明的回读命令是否可用、回显格式
是否与 ``extract`` 规则一致。2026-11-28 首用于瑞昱方案，据此确认了
``flash get <KEY>`` 对所有 MIB 键通用、回显为 ``KEY=VALUE``、且必须先提权 root。

安全边界（刻意保守，对应 HYBRID 半自动门控）：
  * 只执行 Profile.reads 里声明的命令 + 少量内置只读诊断命令；
  * ``assert_read_only`` 二次拦截 set / default / reboot / rm / 重定向 / 擦除等写入语义；
  * 凭据只从环境变量读取，不写入源码、日志或输出文件；
  * 口令类字段的回显在输出中一律打码；
  * 本工具不注册为可执行 SkillPackage，不产生平台证据、报告或归档。

用法（PowerShell）::

    $env:PT_TELNET_USER = "<telnet 账号>"
    $env:PT_TELNET_PASSWORD = "<telnet 口令>"
    python tools/probe_production_readback.py --profile REALTEK --out D:/temp/probe.json

可选环境变量 ``PT_SU_PASSWORD``（某些设备上 su 需要口令；本机实测免密）。
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from typing import Any

_BACKEND = Path(__file__).resolve().parents[1] / "app-src" / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.skills.production_test.fields import SENSITIVE_FIELDS  # noqa: E402
from app.skills.production_test.profiles import get_profile  # noqa: E402


DIAGNOSTICS: tuple[str, ...] = (
    "id",
    "uname -a",
    "cat /etc/version",
    "ifconfig br0",
)

#: 只读命令允许的前缀（命令必须来自 Profile.reads 或上面的 DIAGNOSTICS）。
_ALLOWED_PREFIXES = (
    "flash get ", "flash get_def ", "hi_cfm get ", "prolinecmd ",
    "cat ", "grep ", "ls ", "id", "uname -a", "ifconfig br0",
)
#: 任何写入/破坏性语义，即使出现在白名单前缀里也一律拒绝。
_DANGEROUS = re.compile(
    r"(?:\bset\b|\bdefault\b|\breboot\b|\brm\b|erase|restore|power_on|"
    r"\becho\b|\badd\b|\bdel\b|\bclear\b|;|`|\$\(|\bsu\b)"
)


class ReadOnlyViolation(RuntimeError):
    pass


def assert_read_only(command: str) -> None:
    """纵深防御：命令虽然来自代码里的静态声明，仍逐条校验只读语义。"""
    candidate = command.strip()
    if not candidate.startswith(_ALLOWED_PREFIXES):
        raise ReadOnlyViolation(f"command is not in the read-only allowlist: {command!r}")
    scrubbed = re.sub(r"2>/dev/null", "", candidate)
    match = _DANGEROUS.search(scrubbed)
    if match:
        raise ReadOnlyViolation(
            f"command contains write/destructive token {match.group()!r}: {command!r}"
        )
    if ">" in scrubbed or "<" in scrubbed:
        raise ReadOnlyViolation(f"command contains redirection: {command!r}")


class TelnetSession:
    """极简 Telnet 客户端：处理 IAC 协商、登录、提权与逐命令回显采集。"""

    def __init__(self, host: str, port: int = 23, timeout: float = 5.0) -> None:
        self.sock = socket.create_connection((host, port), timeout=timeout)
        # 轮询 0.08s + 静默判定，取代原来 0.35s 粒度带来的固定等待。
        self.sock.settimeout(0.08)

    @staticmethod
    def _filter_iac(data: bytes) -> tuple[bytes, bytes]:
        out, replies = bytearray(), bytearray()
        i = 0
        while i < len(data):
            byte = data[i]
            if byte == 0xFF and i + 2 < len(data):
                cmd, opt = data[i + 1], data[i + 2]
                if cmd == 0xFB:            # WILL -> DONT
                    replies += bytes([0xFF, 0xFE, opt])
                elif cmd == 0xFD:          # DO -> WONT
                    replies += bytes([0xFF, 0xFC, opt])
                elif cmd == 0xFA:          # SB ... IAC SE
                    j = i + 2
                    while j + 1 < len(data) and not (data[j] == 0xFF and data[j + 1] == 0xF0):
                        j += 1
                    i = j + 2
                    continue
                i += 3
                continue
            if byte == 0xFF:
                i += 1
                continue
            out.append(byte)
            i += 1
        return bytes(out), bytes(replies)

    @staticmethod
    def _quiet_window(seconds: float) -> float:
        """短命令用短静默窗口；长输出（flash all hs 等）放宽，避免截断分包。"""
        return 0.12 if seconds <= 1.2 else 0.30

    def drain(self, seconds: float = 1.6, quiet: float | None = None) -> str:
        if quiet is None:
            quiet = self._quiet_window(seconds)
        buf = b""
        last = time.time()
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                text, replies = self._filter_iac(chunk)
                buf += text
                if replies:
                    self.sock.sendall(replies)
                last = time.time()
            except socket.timeout:
                if buf and time.time() - last > quiet:
                    break
        return buf.decode("utf-8", "replace").replace("\r", "")

    def send(self, line: str, seconds: float = 1.6) -> str:
        self.sock.sendall(line.encode() + b"\n")
        return self.drain(seconds)

    @staticmethod
    def _body(output: str, command: str) -> str:
        lines = [line.strip() for line in output.splitlines()]
        return "\n".join(
            line for line in lines
            if line and line not in {"#", "$"}
            and line != command                 # 只去掉命令回显行本身
            and not line.startswith(command + " ")
            and "assword" not in line
        ).strip()

    def run(self, command: str, seconds: float = 1.6) -> str:
        assert_read_only(command)
        return self._body(self.send(command, seconds), command)

    def login(self, user: str, password: str, elevate: bool = True) -> dict[str, str]:
        # telnet 刚就绪时响应可能晚 1~2 秒，补等一次避免把慢误判成口令错误。
        banner = self.drain(1.4)
        if "ogin" not in banner:
            banner += self.drain(1.6)
        if "ogin" not in banner:
            raise RuntimeError(
                "unexpected telnet banner; no login prompt (device telnet may not be ready)"
            )
        self.send(user, 0.9)
        prompt = self.send(password, 1.2)
        if not prompt.strip():
            prompt += self.drain(1.5)
        if not prompt.strip():
            raise RuntimeError(
                "login produced no shell prompt; check the telnet account/password "
                "(exact lowercase, no leading/trailing spaces) or device telnet readiness"
            )
        before = self.run("id", 0.9)
        after = before
        if elevate:
            result = self.send("su -", 1.0)
            if "assword" in result:
                su_password = os.environ.get("PT_SU_PASSWORD")
                if not su_password:
                    raise RuntimeError("su requires a password; set PT_SU_PASSWORD")
                self.send(su_password, 1.0)
            after = self.run("id", 0.9)
            if "uid=0" not in after:
                raise RuntimeError(f"failed to obtain root shell: {after!r}")
        return {"before_su": before, "after_su": after}

    def close(self) -> None:
        self.sock.close()


def redact(command: str, raw: str, sensitive: bool) -> str:
    if not sensitive:
        return raw
    return re.sub(r"(=\s*).*", r"\1<REDACTED>", raw) if "=" in raw else "<REDACTED>"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="192.168.1.1")
    parser.add_argument("--port", type=int, default=23)
    parser.add_argument("--profile", default="REALTEK")
    parser.add_argument("--no-su", action="store_true", help="设备本身就是 root 时不提权")
    parser.add_argument("--out", default="", help="可选：把脱敏结果写成 JSON 文件")
    args = parser.parse_args()

    user = os.environ.get("PT_TELNET_USER")
    password = os.environ.get("PT_TELNET_PASSWORD")
    if not user or not password:
        parser.error("set PT_TELNET_USER and PT_TELNET_PASSWORD in the environment")

    profile = get_profile(args.profile)
    specs: list[tuple[str, str, bool]] = []
    seen: set[str] = set()
    for spec in profile.reads:
        if spec.command in seen:
            continue
        seen.add(spec.command)
        specs.append((spec.field.value, spec.command, spec.field in SENSITIVE_FIELDS))

    session = TelnetSession(args.host, args.port)
    try:
        privilege = session.login(user, password, elevate=not args.no_su)
        diagnostics = {cmd: session.run(cmd) for cmd in DIAGNOSTICS}
        readback: list[dict[str, Any]] = []
        for field, command, sensitive in specs:
            raw = session.run(command)
            readback.append({
                "field": field,
                "command": command,
                "value": redact(command, raw, sensitive),
            })
    finally:
        session.close()

    payload = {
        "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "host": args.host,
        "profile": profile.code,
        "command_family": profile.command_family,
        "privilege": privilege,
        "diagnostics": diagnostics,
        "readback": readback,
        "notes": [
            "只读探查：未执行任何写入、恢复出厂或重启命令",
            "口令类回显已打码；凭据不写入本文件",
        ],
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"脱敏结果已写入 {args.out}")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
