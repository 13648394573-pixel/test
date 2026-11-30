"""瑞昱产测写入实测：命令清单、基线、带审批的最小变更与无条件回滚。

HYBRID 门控（与平台一致）：
  * 默认 ``--mode plan`` 只打印命令清单并做只读基线校验，不下发任何写入；
  * ``--mode run --phase A --confirm`` 才允许下发 Phase A 的 ``flash set``；
  * ``--mode run --phase B --confirm --ack-default-cs`` 才允许下发
    ``flash default cs`` / ``reboot``（两者会重置 cs 区并造成失联窗口）；
  * 每条写入命令都来自本文件静态模板，下发前二次校验键名与取值字符集；
  * 凭据只从环境变量读取；基线文件含真机标识，禁止提交 git / 外发；
  * 任何异常都会尽力执行回滚，并输出脱敏证据 JSON。

完整命令清单与回滚方案见 ``app-src/docs/PRODUCTION_WRITE_TEST_PLAN.md``。

用法::

    set PT_TELNET_USER=<账号> & set PT_TELNET_PASSWORD=<口令>
    python tools/run_production_write_test.py --mode snapshot
    python tools/run_production_write_test.py --mode plan
    python tools/run_production_write_test.py --mode run --phase A --confirm
    python tools/run_production_write_test.py --mode run --phase B --confirm --ack-default-cs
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

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[0]
_BACKEND = _ROOT / "app-src" / "backend"
for _path in (str(_HERE), str(_BACKEND)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from probe_production_readback import TelnetSession  # noqa: E402
from app.skills.production_test.profiles import get_profile  # noqa: E402


# ---------------------------------------------------------------------------
# 静态命令清单（与 PRODUCTION_WRITE_TEST_PLAN.md 第 4 节逐条对应）
# ---------------------------------------------------------------------------
PHASE_A_COMMANDS: tuple[str, ...] = (
    "flash get HW_HWVER",
    "flash get_def HW_HWVER",
    "flash set HW_HWVER TWTEST1128",
    "flash get HW_HWVER",
    "flash all hs | grep HW_HWVER",
    "flash set HW_HWVER <V0>",
    "flash get HW_HWVER",
)
PHASE_B_COMMANDS: tuple[str, ...] = (
    "flash set HW_HWVER TWTEST1128",
    "flash get HW_HWVER",
    "flash default cs",
    "flash get HW_HWVER",
    'flash all cs | cut -d= -f1 | grep -E "LAN_IP_ADDR|LAN_DHCP|WAN_MODE"',
    "reboot",
    "<reconnect: 192.168.1.1 / 192.168.0.1 / 192.168.100.1 + su ->",
    "flash get HW_HWVER",
    "flash get_def HW_HWVER",
    "<R2 rollback: flash set per baseline + reboot + full recheck>",
)
ROLLBACK_COMMANDS: tuple[str, ...] = (
    "flash set HW_HWVER <V0>",
    "flash set <CS_KEY> <baseline-value>  (per LAN_IP_ADDR / LAN_SUBNET / LAN_DHCP / WAN_MODE / ...)",
    "reboot",
    "<reconnect + full baseline recheck>",
)

TEST_KEY = "HW_HWVER"
TEST_VALUE = "TWTEST1128"
CS_KEYS: tuple[str, ...] = (
    "LAN_IP_ADDR", "LAN_SUBNET", "LAN_DHCP", "WAN_MODE",
    "LAN_ENABLE_IP2", "LAN_IP_ADDR2", "LAN_SUBNET2", "LAN_DHCP_POOLUSE",
)
RECONNECT_HOSTS: tuple[str, ...] = ("192.168.1.1", "192.168.0.1", "192.168.100.1")
DEFAULT_OUT_DIR = _ROOT / "artifacts" / "production-write-test"

_READ_PREFIXES = (
    "flash get ", "flash get_def ", "flash all ", "flash list ",
    "cat ", "id", "ifconfig ", "uname -a",
)
_READ_BLOCK = re.compile(
    r"\b(?:set|default|reboot|rm|erase|clear|restore|add|del)\b|;|`|\$\(|>|<"
)
_WRITE_KEY_RE = re.compile(r"^flash set ([A-Z][A-Z0-9_]*) ([A-Za-z0-9._:-]{1,64})$")
_WRITABLE_KEYS = frozenset({TEST_KEY, *CS_KEYS})
_SENSITIVE_KEY = re.compile(r"PASSWORD|WPAKEY|SECRET|TOKEN|WEP|NORMAL_NAME|SUPER_NAME", re.I)


def classify_post_reboot(value: str, v0: str, vd: str) -> str:
    """按 reboot 后回读值判定 H1/H2/H3；抽成纯函数以便离线回归。"""
    if value == TEST_VALUE:
        return "H1: default cs 只动 cs 区，产测标识在 reboot 后保留"
    if value == vd:
        return "H2: default cs / reboot 连带重置 hs 区，资料流程错误"
    if value == v0:
        return "H3: flash set 未落盘，需查提交语义"
    return f"UNEXPECTED after reboot: {value!r}"


class GateViolation(RuntimeError):
    """写入命令未通过审批门控。"""


def assert_read(command: str) -> None:
    """只读命令必须来自脚本内静态构造，且不含任何写入语义。"""
    if not command.startswith(_READ_PREFIXES):
        raise GateViolation(f"read command outside allowlist: {command!r}")
    if _READ_BLOCK.search(command):
        raise GateViolation(f"read command contains write semantics: {command!r}")


def assert_write(command: str, *, allow_dangerous: bool = False) -> None:
    """写入命令白名单：仅允许单键 flash set；default cs / reboot 需第二道闸。"""
    match = _WRITE_KEY_RE.fullmatch(command)
    if match:
        if match.group(1) not in _WRITABLE_KEYS:
            raise GateViolation(f"key is not writable in this test: {match.group(1)!r}")
        return
    if command in ("flash default cs", "reboot"):
        if not allow_dangerous:
            raise GateViolation(
                f"{command!r} requires --ack-default-cs (resets cs region / reboots device)"
            )
        return
    raise GateViolation(f"write command outside allowlist: {command!r}")


def scrub(text: str) -> str:
    """证据输出脱敏：任何口令/账号类 KEY=VALUE 行一律打码。"""
    return re.sub(
        r"^([A-Za-z0-9_.]*(?:PASSWORD|WPAKEY|SECRET|TOKEN|WEP|NORMAL_NAME|SUPER_NAME)"
        r"[A-Za-z0-9_.]*)=.*$",
        r"\1=<REDACTED>", text, flags=re.M | re.I,
    )


def scrub_mapping(values: dict[str, str]) -> dict[str, str]:
    return {
        key: ("<REDACTED>" if _SENSITIVE_KEY.search(key) else value)
        for key, value in values.items()
    }


def parse_pairs(raw: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if "=" not in line or line.startswith("-") or line.startswith("MIB Table"):
            continue
        key, value = line.split("=", 1)
        if re.fullmatch(r"[A-Za-z0-9_.]+", key):
            pairs[key] = value.strip()
    return pairs


class Runner:
    """封装一次实测：会话、只读采集、写入、证据与回滚。"""

    def __init__(self, host: str, user: str, password: str, out_dir: Path) -> None:
        self.host = host
        self.user = user
        self.password = password
        self.out_dir = out_dir
        self.stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.steps: list[dict[str, Any]] = []
        self.session: TelnetSession | None = None
        self.current_host = host
        self.last_reconnect_value: str = ""

    # -- 连接 ---------------------------------------------------------------
    def connect(self, host: str | None = None) -> TelnetSession:
        target = host or self.host
        session = TelnetSession(target)
        privilege = session.login(self.user, self.password)
        self.session = session
        self.current_host = target
        self._note("connect", f"host={target}", privilege["after_su"])
        return session

    def reconnect(self, timeout: int) -> TelnetSession:
        """reboot 后重连：轮询候选地址，直到登录并成功执行 flash get。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            for host in RECONNECT_HOSTS:
                try:
                    probe = socket.create_connection((host, 23), timeout=1.5)
                    probe.close()
                except OSError:
                    continue
                try:
                    session = self.connect(host)
                    body = self.read(f"flash get {TEST_KEY}")
                    match = re.search(rf"^{re.escape(TEST_KEY)}=(.*)$", body, re.M)
                    self.last_reconnect_value = match.group(1).strip() if match else ""
                    self._note("reconnect-ready", f"host={host}", body)
                    return session
                except Exception as error:                 # noqa: BLE001
                    self._note("reconnect-retry", f"host={host}", type(error).__name__)
                    try:
                        session.close()
                    except Exception:                       # noqa: BLE001
                        pass
            time.sleep(4)
        raise RuntimeError(f"device did not come back within {timeout}s; go to R3 (physical reset)")

    # -- 记录 ---------------------------------------------------------------
    def _note(self, label: str, command: str, output: str) -> None:
        self.steps.append({
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "label": label,
            "command": scrub(command),
            "output": scrub(str(output))[:1200],
        })

    def read(self, command: str, seconds: float = 2.0) -> str:
        assert_read(command)
        assert self.session is not None
        raw = self.session.send(command, seconds)
        body = TelnetSession._body(raw, command)
        self._note("read", command, body)
        return body

    def write(self, command: str, *, allow_dangerous: bool = False,
              seconds: float = 1.6) -> str:
        assert_write(command, allow_dangerous=allow_dangerous)
        assert self.session is not None
        try:
            raw = self.session.send(command, seconds)
        except (OSError, ConnectionResetError) as error:
            raw = f"<connection lost after write: {type(error).__name__}>"
        body = TelnetSession._body(raw, command)
        self._note("WRITE", command, body)
        return body

    def value(self, key: str) -> str:
        body = self.read(f"flash get {key}")
        match = re.search(rf"^{re.escape(key)}=(.*)$", body, re.M)
        return match.group(1).strip() if match else ""

    # -- 基线 ---------------------------------------------------------------
    def capture_baseline(self) -> dict[str, Any]:
        assert self.session is not None
        profile = get_profile("REALTEK")
        keys = list(dict.fromkeys(
            re.search(r"flash get (\S+)", spec.command).group(1)
            for spec in profile.reads
        ))
        get_raw = self.read("flash get " + " ".join(keys), 3.0)
        def_raw = self.read("flash get_def " + " ".join(keys), 3.0)
        cs_raw = self.read("flash all cs", 7.0)
        hs_raw = self.read("flash all hs", 7.0)
        diagnostics = {cmd: self.read(cmd) for cmd in (
            "cat /etc/version", "uname -a", "id", "ifconfig br0")}
        return {
            "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "host": self.current_host,
            "profile": profile.code,
            "test_key": TEST_KEY,
            "test_value": TEST_VALUE,
            "get": parse_pairs(get_raw),
            "get_def": parse_pairs(def_raw),
            "cs_all": parse_pairs(cs_raw),
            "hs_all": parse_pairs(hs_raw),
            "diagnostics": diagnostics,
        }

    def save(self, baseline: dict[str, Any] | None, conclusion: dict[str, Any]) -> tuple[Path, Path]:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        raw_path = self.out_dir / f"baseline-{self.stamp}.json"
        ev_path = self.out_dir / f"evidence-{self.stamp}.json"
        if baseline is not None:
            payload = dict(baseline)
            payload["_warning"] = (
                "含真机标识与配置真实值，仅供本地回滚使用；禁止提交 git、禁止外发"
            )
            raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        evidence = {
            "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "host": self.current_host,
            "mode": conclusion.get("mode"),
            "baseline": (
                {
                    "get": scrub_mapping(baseline["get"]),
                    "get_def": scrub_mapping(baseline["get_def"]),
                    "cs_keys": sorted(baseline["cs_all"]),
                    "hs_keys": sorted(baseline["hs_all"]),
                    "diagnostics": baseline["diagnostics"],
                } if baseline else None
            ),
            "steps": self.steps,
            "conclusion": conclusion,
            "notes": [
                "凭据只来自环境变量，未写入任何文件",
                "口令/账号类值已打码；真实基线另存于 baseline-*.json",
            ],
        }
        ev_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        return raw_path, ev_path

    # -- 回滚 ---------------------------------------------------------------
    def rollback(self, baseline: dict[str, Any], timeout: int) -> dict[str, Any]:
        """R2：无条件逐键回写 + reboot + 全量复核；失败必须显式报告。"""
        result: dict[str, Any] = {"attempted": True, "writes": [], "diff": {}, "ok": False}
        try:
            session = self.session
            if session is None:
                session = self.reconnect(timeout)
                # 上层重连超时时，此刻读到的正是「reboot 之后、回滚写入之前」的值，
                # 用它补出被超时吞掉的 B8 判定，避免把 UNKNOWN 当成没有结论。
                result["post_reboot_value_before_rollback"] = self.last_reconnect_value
            original = baseline["get"].get(TEST_KEY, "")
            if not original:
                raise RuntimeError("baseline has no original value for test key")
            self.write(f"flash set {TEST_KEY} {original}")
            result["writes"].append(f"flash set {TEST_KEY} {original}")
            for key in CS_KEYS:
                value = baseline["cs_all"].get(key)
                if value is None or not _WRITE_KEY_RE.fullmatch(f"flash set {key} {value}"):
                    result["writes"].append(f"SKIP {key}: value missing or unsafe")
                    continue
                self.write(f"flash set {key} {value}")
                result["writes"].append(f"flash set {key} {value}")
            self.write("reboot", allow_dangerous=True)
            try:
                session.close()
            except Exception:                                # noqa: BLE001
                pass
            self.session = None
            self.reconnect(timeout)
            after = self.capture_baseline()
            diff = {
                key: {"before": value, "after": after["get"].get(key)}
                for key, value in baseline["get"].items()
                if after["get"].get(key) != value
            }
            cs_diff = {
                key: {"before": value, "after": after["cs_all"].get(key)}
                for key, value in baseline["cs_all"].items()
                if key in CS_KEYS and after["cs_all"].get(key) != value
            }
            result["diff"] = {"identity": diff, "cs": cs_diff}
            result["ok"] = not diff and not cs_diff
        except Exception as error:                           # noqa: BLE001
            result["error"] = f"{type(error).__name__}: {error}"
            result["needs_manual_R3"] = True
            self._note("ROLLBACK-FAILED", "rollback", result["error"])
        return result

    # -- 阶段 ---------------------------------------------------------------
    def phase_a(self) -> dict[str, Any]:
        baseline = self.capture_baseline()
        v0 = baseline["get"].get(TEST_KEY, "")
        vd = baseline["get_def"].get(TEST_KEY, "")
        if not v0 or v0 == TEST_VALUE:
            raise RuntimeError(f"baseline value unusable: {v0!r}")
        after_set = ""
        hs_hit = ""
        try:
            self.write(f"flash set {TEST_KEY} {TEST_VALUE}")
            after_set = self.value(TEST_KEY)
            hs_hit = self.read(f"flash all hs | grep {TEST_KEY}", 4.0)
        finally:
            self.write(f"flash set {TEST_KEY} {v0}")
        after_rollback = self.value(TEST_KEY)
        return {
            "mode": "phase-A", "v0": v0, "vd": vd,
            "after_set": after_set, "hs_region_hit": TEST_VALUE in hs_hit,
            "after_rollback": after_rollback,
            "set_immediate": after_set == TEST_VALUE,
            "rollback_ok": after_rollback == v0,
            "baseline": baseline,
        }

    def phase_b(self, timeout: int) -> dict[str, Any]:
        baseline = self.capture_baseline()
        v0 = baseline["get"].get(TEST_KEY, "")
        vd = baseline["get_def"].get(TEST_KEY, "")
        if not v0 or v0 == TEST_VALUE:
            raise RuntimeError(f"baseline value unusable: {v0!r}")
        observations: dict[str, Any] = {}
        verdict = "UNKNOWN"
        rollback_result: dict[str, Any] = {"attempted": False}
        try:
            self.write(f"flash set {TEST_KEY} {TEST_VALUE}")
            observations["after_set"] = self.value(TEST_KEY)
            self.write("flash default cs", allow_dangerous=True)
            observations["after_default_cs"] = self.value(TEST_KEY)
            observations["cs_keys_after_default"] = self.read(
                'flash all cs | cut -d= -f1 | grep -E "LAN_IP_ADDR|LAN_DHCP|WAN_MODE"', 4.0)
            self.write("reboot", allow_dangerous=True)
            try:
                assert self.session is not None
                self.session.close()
            except Exception:                                # noqa: BLE001
                pass
            self.session = None
            self.reconnect(timeout)
            final = self.value(TEST_KEY)
            observations["after_reboot"] = final
            observations["get_def_after"] = self.read(f"flash get_def {TEST_KEY}")
            verdict = classify_post_reboot(final, v0, vd)
        except Exception as error:                           # noqa: BLE001
            observations["error"] = f"{type(error).__name__}: {error}"
            self._note("PHASE-B-ABORTED", "phase_b", observations["error"])
        finally:
            rollback_result = self.rollback(baseline, timeout)
        judged_from = "B8 正式回读"
        if verdict == "UNKNOWN":
            post = rollback_result.get("post_reboot_value_before_rollback", "")
            if post:
                observations["after_reboot"] = post
                judged_from = "回滚重连时（reboot 后、回滚写入前）的回读"
                verdict = classify_post_reboot(post, v0, vd)
        return {
            "mode": "phase-B", "v0": v0, "vd": vd,
            "observations": observations, "verdict": verdict,
            "judged_from": judged_from, "incomplete": "error" in observations,
            "rollback": rollback_result, "baseline": baseline,
        }


def print_plan() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    print("Phase A（零失联风险：无 default cs / 无 reboot）")
    for i, cmd in enumerate(PHASE_A_COMMANDS, 1):
        print(f"  A{i}  {cmd}")
    print("\nPhase B（高危：default cs 重置 cs 区 + reboot 失联窗口）")
    for i, cmd in enumerate(PHASE_B_COMMANDS, 1):
        print(f"  B{i}  {cmd}")
    print("\n回滚 R2（无条件执行）")
    for i, cmd in enumerate(ROLLBACK_COMMANDS, 1):
        print(f"  R{i}  {cmd}")
    print("\n判定：B7==测试值→H1（资料成立）；==编译默认→H2（流程错误）；==原值→H3（未落盘）")
    print("完整方案：app-src/docs/PRODUCTION_WRITE_TEST_PLAN.md")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("plan", "snapshot", "run"), default="plan")
    parser.add_argument("--phase", choices=("A", "B"), default="A")
    parser.add_argument("--confirm", action="store_true", help="允许下发 flash set")
    parser.add_argument("--ack-default-cs", action="store_true",
                        help="允许下发 flash default cs / reboot（Phase B 第二道闸）")
    parser.add_argument("--host", default="192.168.1.1")
    parser.add_argument("--reconnect-timeout", type=int, default=300)
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--offline", action="store_true", help="plan 模式不连设备")
    args = parser.parse_args()

    if args.mode == "run" and not args.confirm:
        parser.error("--mode run requires --confirm (default is dry-run)")
    if args.mode == "run" and args.phase == "B" and not args.ack_default_cs:
        parser.error("Phase B requires --ack-default-cs for flash default cs / reboot")
    if args.mode != "run" and (args.confirm or args.ack_default_cs):
        parser.error("approval flags are only valid with --mode run")

    user = os.environ.get("PT_TELNET_USER")
    password = os.environ.get("PT_TELNET_PASSWORD")
    if not args.offline and (not user or not password):
        parser.error("set PT_TELNET_USER and PT_TELNET_PASSWORD in the environment")

    if args.offline:
        print_plan()
        return 0

    runner = Runner(args.host, user, password, Path(args.out_dir))
    conclusion: dict[str, Any] = {"mode": args.mode}
    baseline: dict[str, Any] | None = None
    try:
        runner.connect()
        if args.mode == "plan":
            baseline = runner.capture_baseline()
            print_plan()
            v0 = baseline["get"].get(TEST_KEY, "")
            print(f"\n只读校验：{TEST_KEY} 当前值 = {v0!r}；编译默认 = "
                  f"{baseline['get_def'].get(TEST_KEY, '')!r}")
            print(f"cs 区键数 = {len(baseline['cs_all'])}，hs 区键数 = {len(baseline['hs_all'])}")
            print("dry-run：未下发任何写入、恢复出厂或重启命令")
            conclusion["dry_run"] = True
        elif args.mode == "snapshot":
            baseline = runner.capture_baseline()
            conclusion["baseline_only"] = True
            print(f"基线采集完成：{len(baseline['get'])} 个产测键、"
                  f"{len(baseline['cs_all'])} 个 cs 键、{len(baseline['hs_all'])} 个 hs 键")
        else:
            result = runner.phase_a() if args.phase == "A" else runner.phase_b(
                args.reconnect_timeout)
            baseline = result.pop("baseline")
            conclusion.update(result)
    except Exception as error:                               # noqa: BLE001
        conclusion["error"] = f"{type(error).__name__}: {error}"
        runner._note("FATAL", "main", conclusion["error"])
    finally:
        try:
            if runner.session is not None:
                runner.session.close()
        except Exception:                                    # noqa: BLE001
            pass
        raw_path, ev_path = runner.save(baseline, conclusion)
        sys.stdout.reconfigure(encoding="utf-8")
        print(f"\n基线(含真机标识，勿提交/外发)：{raw_path}")
        print(f"脱敏证据：{ev_path}")
        print(json.dumps(conclusion, ensure_ascii=False, indent=2)[:3000])

    failed = (conclusion.get("error")
              or conclusion.get("rollback", {}).get("ok") is False
              or str(conclusion.get("verdict", "")).startswith("UNKNOWN"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
