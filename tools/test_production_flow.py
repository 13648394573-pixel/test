"""产测表单全链路离线回归：假会话，不连真机、不写任何设备。

覆盖：表单 -> 计划 -> 按钮审核 -> 基线 -> 逐条写入 -> 逐键回读 -> 回滚；
新增：型号 3 键、账号口令脱敏、恢复出厂按钮审核、终端原生只读命令。
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_HERE.parent / "app-src" / "backend"))

import workbench_console as _console  # noqa: E402
import workbench_gui_server as _gui  # noqa: E402
from production_form import functional_commands  # noqa: E402
from workbench_gui_server import Workbench, parse_factory_flag  # noqa: E402

# 离线回归不能污染真机审计证据。audit()/evidence_lines() 定义在 workbench_console
# 里、被 GUI server 直接 import，因此必须改它模块级的 _ARTIFACTS（只改 GUI 侧无效）。
_isolated = Path(tempfile.gettempdir()) / "tw-test-audit-isolated"
_console._ARTIFACTS = _isolated
_gui._ARTIFACTS = _isolated

FORM = {
    "profile": "REALTEK",
    "sn": "XPONDD91C1E6",
    "mac": "60:D2:DD:91:C1:E6",
    "ssid": "XPON-1234",
    "ssid_5g": "CUST-5G-8899",
    "vendor_id": "HWTC",
    "customer_code": "C11470-03",
    "model": "UN-G728AX",
}
CREDS = {
    "web_user": "useradmin", "web_password": "P@ssw0rd!",
    "admin_user": "superadmin", "admin_password": "Sup3r#Pass",
}
BASE = {
    "HW_SERIAL_NO": "OLD000000001",
    "HW_CWMP_MANUFACTURER": "OLDP",
    "ELAN_MAC_ADDR": "001122334455",
    "GPON_SN": "OLD000000001",
    "PON_VENDOR_ID": "OLDP",
    "DEFAULT_WLAN_SSID": "OLD-SSID",
    "DEFAULT_WLAN_SSID_5G": "OLD-SSID-5G",
    "CONFIG_NAME": "factory",
    "HW_HWVER": "V1.0",
    "HW_CWMP_PRODUCTCLASS": "OLD-MODEL",
    "GPON_ONU_MODEL": "OLD-MODEL",
    "EPON_EXTONU_MODEL": "OLD-MODEL",
    "NORMAL_NAME": "olduser", "NORMAL_PASSWORD": "OldPass1",
    "SUPER_NAME": "oldsuper", "SUPER_PASSWORD": "OldSuper1",
}


#: 完整进入瑞昱按键测试（consoleset on 后再 echo btn_test 1 > ...）后，
#: 设备打印固定的三行 "XXX Button success!"，夹在 wlan 重配置日志之间、可重复。
REALTEK_BUTTON_LOG = "\n".join([
    "# consoleset on",
    "tty_name: /dev/ttyp0",
    "ioctl TIOCCONS: Success",
    "WPS Button success!",
    "WIFI Button success!",
    "<subr_wlan_wifi6.c 7495 config_WLAN> config_WLAN WLAN restart 2G+5G all",
    "wlan0     flash_set:xcap=63",
    "[set_hapd_cfg][4696] config get fail or NO need to config this item",
    "wlan1     flash_set:thermalA=255",
    "4 cpu",
    "Reset Button success!",
    "===> system reboot now",
    "WPS Button success!",
])


class FakeSession:
    """模拟瑞昱 flash get/set；记录所有下发命令。"""

    def __init__(self, values: dict[str, str]) -> None:
        self.values = dict(values)
        self.writes: list[str] = []
        self.closed = False
        self.pending_output: list[str] = []
        # 海思产测模式标志位：hi_cfm get sysinfo.factory 的返回值（默认 1 = 已进入）。
        # factory_reply 非 None 时原样返回，用来模拟固件不支持该读取命令（无法识别）。
        self.factory = 1
        self.factory_reply: str | None = None

    def drain(self, seconds: float = 1.6, quiet: float | None = None) -> str:
        """模拟按键期间积压在会话缓冲区的异步打印。"""
        return self.pending_output.pop(0) if self.pending_output else ""

    def _reply(self, command: str) -> str:
        parts = command.split()
        if len(parts) >= 3 and parts[0] == "hi_cfm" and parts[1] == "get" \
                and parts[2] == "sysinfo.factory":
            if self.factory_reply is not None:
                return self.factory_reply
            return f"sysinfo.factory = {self.factory}\n"
        if len(parts) >= 3 and parts[0] == "flash" and parts[1] in ("get", "get_def"):
            key = parts[2]
            return f"{key}={self.values.get(key, '')}\n"
        if command.strip() == "id":
            return "uid=0(root) gid=0(root)\n"
        return "\n"

    def console_run(self, command: str, seconds: float = 0.9) -> str:
        return self._reply(command)

    def console_readback(self, command: str, seconds: float = 0.9) -> str:
        return self._reply(command)

    def console_write(self, command: str, seconds: float = 1.0) -> str:
        self.writes.append(command)
        parts = command.split()
        if command.strip() == "hi_cfm set sysinfo.factory 1":
            self.factory = 1
        if len(parts) >= 4 and parts[0] == "flash" and parts[1] == "set":
            self.values[parts[2]] = parts[3].strip('"')
        return ""

    def close(self) -> None:
        self.closed = True


def make_app() -> Workbench:
    args = argparse.Namespace(
        host="192.168.1.1", device_port=23, port=0, profile="REALTEK",
        no_su=False, no_browser=True, enable_write=False, ack_danger=False,
    )
    app = Workbench(args)
    threading.Thread(target=app.worker_loop, daemon=True).start()
    return app


def wait(predicate, timeout: float = 4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return None


class ProductionFlowTests(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        self.fake = FakeSession(BASE)
        self.app.session = self.fake

    def _write(self, form):
        self.app.prepare_production(form)
        pending = self.app.snapshot()["pending"]
        self.assertIsNotNone(pending)
        self.assertEqual(pending["kind"], "production")
        self.assertEqual(self.fake.writes, [], "审核前不得有任何设备写入")
        self.assertTrue(self.app.approve(pending["hash"]))
        result = wait(lambda: self.app.snapshot()["production"]["result"])
        self.assertIsNotNone(result)
        return pending, result

    def test_full_write(self):
        fake = self.fake
        pending, result = self._write(FORM)
        self.assertEqual(len(pending["commands"]), 11)
        self.assertEqual(result["verdict"], "PASS", result)
        self.assertEqual(result["passed"], 11)
        self.assertEqual(len(fake.writes), 11)
        self.assertEqual(fake.values["HW_SERIAL_NO"], "XPONDD91C1E6")
        self.assertEqual(fake.values["ELAN_MAC_ADDR"], "60D2DD91C1E6")
        self.assertEqual(fake.values["DEFAULT_WLAN_SSID"], "XPON-1234")
        self.assertEqual(fake.values["DEFAULT_WLAN_SSID_5G"], "CUST-5G-8899")
        self.assertEqual(fake.values["HW_CWMP_MANUFACTURER"], "HWTC")
        self.assertEqual(fake.values["CONFIG_NAME"], "C11470-03")
        for key in ("HW_CWMP_PRODUCTCLASS", "GPON_ONU_MODEL", "EPON_EXTONU_MODEL"):
            self.assertEqual(fake.values[key], "UN-G728AX")
        joined = "\n".join(fake.writes)
        for forbidden in ("default cs", "reboot", "WPAKEY", "PASSWORD"):
            self.assertNotIn(forbidden, joined)

    # -- 海思：只记录回读 / 固定前置命令 / 产测模式按钮 --------------------
    def test_hisilicon_write_only_records_readback(self):
        """固件回读缺陷：海思结果表只记录，不出 PASS / FAIL 总判定。"""
        # factory 默认 1：写入前探测到已在产测模式，不下发 set / reboot 直接继续。
        pending, result = self._write({**FORM, "profile": "HISILICON"})
        self.assertEqual(result["verdict"], "MANUAL")
        self.assertEqual(result["passed"], 0)
        self.assertEqual(len(result["rows"]), 11)
        self.assertTrue(all(row["status"] == "RECORD" for row in result["rows"]))
        self.assertIn("固件回读缺陷", result["note"])
        self.assertTrue(any(c["field"] == "前置命令" for c in pending["commands"]))

    def test_hisilicon_pre_steps_delivered_before_customer_code(self):
        # factory 默认 1：无需进入产测模式，固定前置命令顺序保持不变。
        self.app.prepare_production({**FORM, "profile": "HISILICON"})
        pending = self.app.snapshot()["pending"]
        self.assertTrue(self.app.approve(pending["hash"]))
        self.assertIsNotNone(wait(lambda: self.app.snapshot()["production"]["result"]))
        writes = self.fake.writes
        customer = writes.index("hi_cfm set sysinfo.customer_code C11470-03")
        backup = writes.index(
            "cp -p /usr/local/factory/sysinfo.xml /usr/local/factory/sysinfo.xml.bak")
        self.assertLess(backup, customer)
        self.assertIn("hi_cfm get sysinfo.customer_code", writes[:customer])

    def test_factory_mode_button_creates_approval_then_delivers(self):
        # 空凭据让后台自动重连立即跳过，离线测试绝不连真机。
        self.app.credentials = {"user": "", "password": ""}
        self.app.prepare_factory_mode()
        pending = self.app.snapshot()["pending"]
        self.assertIsNotNone(pending)
        self.assertEqual(pending["kind"], "factory_mode")
        self.assertEqual(self.fake.writes, [], "审核前零下发")
        self.assertTrue(self.app.approve(pending["hash"]))
        self.assertIsNotNone(wait(lambda: "hi_cfm set sysinfo.factory 1" in self.fake.writes))
        self.assertIsNotNone(wait(lambda: "reboot" in self.fake.writes))

    def test_factory_flag_parser_variants(self):
        """回显解析：海思各种返回形态都要能取出 0 / 1，取不到返回空串。"""
        self.assertEqual(parse_factory_flag("sysinfo.factory = 1\n"), "1")
        self.assertEqual(parse_factory_flag("factory=0\n"), "0")
        self.assertEqual(parse_factory_flag("0\n"), "0")
        self.assertEqual(parse_factory_flag("hi_cfm get sysinfo.factory\r\n"), "")
        self.assertEqual(parse_factory_flag(""), "")

    def test_hisilicon_write_auto_enters_factory_mode_when_flag_zero(self):
        """返回 0：先自动生成「进入产测模式」审核，批准后只下发 set + reboot。"""
        # 空凭据让后台自动重连立即跳过，离线测试绝不连真机。
        self.app.credentials = {"user": "", "password": ""}
        self.app.factory_mode_ready = False
        self.fake.factory = 0
        self.app.prepare_production({**FORM, "profile": "HISILICON"})
        state = self.app.snapshot()
        self.assertIsNone(state["production"]["plan"], "未进入产测模式前不生成写入计划")
        result = state["production"]["result"]
        self.assertEqual(result["verdict"], "FACTORY_MODE")
        self.assertIn("自动", result["note"])
        pending = state["pending"]
        self.assertIsNotNone(pending, "返回 0 应自动挂起进入产测模式审核")
        self.assertEqual(pending["kind"], "factory_mode")
        self.assertEqual(self.fake.writes, [], "审核前零下发")
        self.assertTrue(self.app.approve(pending["hash"]))
        self.assertIsNotNone(wait(lambda: "hi_cfm set sysinfo.factory 1" in self.fake.writes))
        self.assertIsNotNone(wait(lambda: "reboot" in self.fake.writes))

    def test_hisilicon_write_resumes_after_reboot_reconnect(self):
        """返回 0 -> 自动进入 -> reboot -> 自动重连成功 -> 自动续跑原写入流程。"""
        self.app.factory_mode_ready = False
        self.fake.factory = 0
        # 口令只从环境变量取，缺省用假值；源码内不得出现真实口令。
        self.app.credentials = {"user": "root",
                                "password": os.environ.get("TW_HISI_PASSWORD",
                                                         "test-password")}
        revived = FakeSession({**BASE})
        revived.factory = 1
        self.app._open_session = lambda user, password: revived
        self.app.prepare_production({**FORM, "profile": "HISILICON"})
        pending = self.app.snapshot()["pending"]
        self.assertEqual(pending["kind"], "factory_mode")
        self.assertTrue(self.app.approve(pending["hash"]))
        self.assertIsNotNone(wait(lambda: "hi_cfm set sysinfo.factory 1" in self.fake.writes))
        self.assertTrue(wait(
            lambda: (self.app.snapshot()["pending"] or {}).get("kind") == "production"),
            "重连成功后应自动续跑并重新生成写入计划")
        resumed = self.app.snapshot()["pending"]
        self.assertTrue(any(c["command"] == "hi_cfm set sysinfo.customer_code C11470-03"
                            for c in resumed["commands"]), "续跑的计划应含原写入命令")
        self.assertTrue(self.app.factory_mode_ready)

    def test_hisilicon_write_continues_when_flag_one(self):
        """返回 1：不下发任何 set / reboot，直接生成写入计划并走原有审核。"""
        self.app.factory_mode_ready = False
        self.fake.factory = 1
        pending, result = self._write({**FORM, "profile": "HISILICON"})
        self.assertEqual(pending["kind"], "production")
        self.assertEqual(result["verdict"], "MANUAL")
        joined = "\n".join(self.fake.writes)
        self.assertNotIn("hi_cfm set sysinfo.factory", joined, "返回 1 时不得再下发进入命令")
        self.assertNotIn("reboot", joined)

    def test_hisilicon_write_aborts_when_flag_unreadable(self):
        """读不到返回值：为免误写，既不下发进入命令也不生成写入计划。"""
        self.app.factory_mode_ready = False
        self.fake.factory_reply = "\n"
        self.app.prepare_production({**FORM, "profile": "HISILICON"})
        state = self.app.snapshot()
        self.assertIsNone(state["pending"])
        self.assertIsNone(state["production"]["plan"])
        self.assertEqual(state["production"]["result"]["verdict"], "BLOCKED")
        self.assertEqual(self.fake.writes, [])

    def test_factory_mode_continuation_resumes_original_action(self):
        """reboot + 自动重连成功后，被中断的原操作由续跑回调继续。"""
        called = []
        self.app.factory_mode_continuation = lambda: called.append("write")
        self.app._resume_after_factory_mode()
        self.assertIsNotNone(wait(lambda: called))
        self.assertIsNone(self.app.factory_mode_continuation)

    def test_hisilicon_functional_start_auto_enters_factory_mode(self):
        """功能测试 start：返回 0 时自动进入产测模式，先不下发测试命令。"""
        self.app.credentials = {"user": "", "password": ""}
        self.app.factory_mode_ready = False
        self.fake.factory = 0
        self.app.prepare_functional("HISILICON", "LED", "start")
        pending = self.app.snapshot()["pending"]
        self.assertIsNotNone(pending)
        self.assertEqual(pending["kind"], "factory_mode")
        self.assertNotIn("hi_cfm test led on", self.fake.writes)
        self.assertNotIn("HISILICON:LED", self.app.snapshot()["functional"]["last"])

    def test_hisilicon_functional_start_runs_when_flag_one(self):
        """功能测试 start：返回 1 时直接下发测试命令，无任何 set / reboot。"""
        self.app.factory_mode_ready = False
        self.fake.factory = 1
        self.app.prepare_functional("HISILICON", "LED", "start")
        self.assertIsNone(self.app.snapshot()["pending"])
        self.assertIn("hi_cfm test led on", self.fake.writes)
        joined = "\n".join(self.fake.writes)
        self.assertNotIn("hi_cfm set sysinfo.factory", joined)
        self.assertNotIn("reboot", joined)

    def test_hisilicon_led_restore_runs_without_approval(self):
        self.app.prepare_functional("HISILICON", "LED", "restore")
        self.assertIsNone(self.app.snapshot()["pending"])
        self.assertIn("hi_cfm test led auto", self.fake.writes)

    def test_credential_presets_and_read_catalog_in_state(self):
        state = self.app.snapshot()
        presets = {p["code"]: p for p in state["credential_presets"]}
        self.assertEqual(set(presets), {"REALTEK", "HISILICON"})
        # 预设只保留账号，口令改由环境变量 / 本机 keyring 提供，源码内无明文
        hisi = presets["HISILICON"]
        self.assertEqual(hisi["user"], "root")
        self.assertEqual(hisi["env"], "TW_HISI_USER / TW_HISI_PASSWORD")
        env_pass = os.environ.get("TW_HISI_PASSWORD", "").strip()
        if env_pass:
            self.assertEqual(hisi["password"], env_pass)
            self.assertEqual(hisi["hint"], "环境变量已提供口令")
        else:
            self.assertEqual(hisi["password"], "",
                             "预设不得回退到硬编码口令")
            self.assertEqual(hisi["hint"], "凭据缺失，请录入")
        self.assertIn("hi_cfm get sysinfo.llid0_mac",
                      [r["command"] for r in
                       state["read_catalog"]["HISILICON"]["reads"]])

    def test_credentials_write_stays_masked_everywhere(self):
        app, fake = self.app, self.fake
        pending, result = self._write({**FORM, **CREDS})
        self.assertEqual(len(pending["commands"]), 15)
        self.assertEqual(result["verdict"], "PASS", result)
        # 设备确实收到明文，但审核弹窗 / 状态快照 / 结果表一律脱敏
        self.assertIn("flash set NORMAL_PASSWORD P@ssw0rd!", fake.writes)
        self.assertIn("flash set SUPER_PASSWORD Sup3r#Pass", fake.writes)
        for blob in (json.dumps(pending["commands"], ensure_ascii=False),
                     json.dumps(result["rows"], ensure_ascii=False)):
            for secret in ("P@ssw0rd!", "Sup3r#Pass"):
                self.assertNotIn(secret, blob)
            self.assertIn("<REDACTED>", blob)

    def test_no_device_is_blocked(self):
        self.app.session = None
        self.app.prepare_production(FORM)
        pending = self.app.snapshot()["pending"]
        self.assertTrue(self.app.approve(pending["hash"]))
        result = wait(lambda: self.app.snapshot()["production"]["result"])
        self.assertEqual(result["verdict"], "BLOCKED")

    def test_invalid_form_creates_no_pending(self):
        self.app.prepare_production({**FORM, "mac": "BAD"})
        self.assertIsNone(self.app.snapshot()["pending"])
        self.assertIsNone(self.app.snapshot()["production"]["plan"])

    def test_cancel_keeps_device_untouched(self):
        self.app.prepare_production(FORM)
        self.app.cancel()
        self.assertIsNone(self.app.snapshot()["pending"])
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.fake.values, BASE)

    # -- 恢复出厂按钮 -----------------------------------------------------
    def test_factory_reset_available_without_completed_write(self):
        """恢复出厂随时可按：没有产测计划也能按当前方案生成审核。"""
        self.app.prepare_factory_reset({"profile": "MTK"})
        pending = self.app.snapshot()["pending"]
        self.assertIsNotNone(pending)
        self.assertEqual(pending["kind"], "factory_reset")
        self.assertIn("MTK", pending["preview"]["方案"])
        self.assertEqual(self.fake.writes, [], "审核前零下发")
        self.assertTrue(self.app.snapshot()["production"]["factory_reset_available"])
        self.app.cancel()

    def test_factory_reset_without_session_stops_cleanly(self):
        """未连接时按钮仍可审核，但批准后会中止，不会误报成功。"""
        self.app.session = None
        self.app.prepare_factory_reset({})
        pending = self.app.snapshot()["pending"]
        self.assertIsNotNone(pending)
        self.assertIn("未连接", pending["preview"]["设备连接"])
        self.assertTrue(self.app.approve(pending["hash"]))
        time.sleep(0.2)
        self.assertEqual(self.fake.writes, [], "未连接时不得下发任何命令")
        self.assertEqual(self.app.factory_reset_note, "")

    # -- 功能测试框（三套方案 × 四项） ------------------------------------
    def test_functional_catalog_covers_three_profiles_four_boxes(self):
        catalog = self.app.snapshot()["functional"]["catalog"]
        self.assertEqual(set(catalog), {"REALTEK", "HISILICON", "MTK"})
        for code, info in catalog.items():
            self.assertEqual([t["key"] for t in info["tests"]],
                             ["VOICE", "BUTTON", "LED", "USB"], code)
            for test in info["tests"]:
                self.assertTrue(test["start"], (code, test["key"]))
                self.assertTrue(test["source"], (code, test["key"]))
        self.assertEqual(functional_commands("REALTEK", "VOICE", "start"),
                         ("mpring 0 1",))
        self.assertEqual(functional_commands("REALTEK", "VOICE", "stop"),
                         ("mpring 0 0",))
        self.assertEqual(functional_commands("MTK", "VOICE", "stop"),
                         ("/usr/script/voip_ring.sh stop",))
        self.assertEqual(functional_commands("REALTEK", "BUTTON", "start"),
                         ("consoleset on", "echo btn_test 1 > /var/run/systemd.fifo"))
        self.assertEqual(functional_commands("REALTEK", "BUTTON", "stop"),
                         ("consoleset off",))
        self.assertEqual(functional_commands("REALTEK", "LED", "stop"),
                         ("mpctl led off",))
        self.assertEqual(functional_commands("REALTEK", "LED", "restore"),
                         ("mpctl led restore",))
        self.assertEqual(functional_commands("HISILICON", "LED", "restore"),
                         ("hi_cfm test led auto",))
        self.assertEqual(functional_commands("HISILICON", "LED", "stop"),
                         ("hi_cfm test led off",))
        led = {t["key"]: t for t in catalog["REALTEK"]["tests"]}["LED"]
        self.assertEqual(led["restore"], ["mpctl led restore"])
        self.assertEqual({t["key"]: t for t in catalog["HISILICON"]["tests"]}["LED"]["restore"],
                         ["hi_cfm test led auto"])
        self.assertEqual({t["key"]: t for t in catalog["MTK"]["tests"]}["LED"]["restore"], [])

    def test_functional_run_is_immediate_and_uses_only_profile_commands(self):
        app, fake = self.app, self.fake
        app.prepare_functional("REALTEK", "VOICE", "start")
        self.assertIsNone(app.snapshot()["pending"], "功能测试不应再生成审核挂起")
        self.assertIsNotNone(wait(lambda: "mpring 0 1" in fake.writes))
        self.assertIn("REALTEK:VOICE", app.snapshot()["functional"]["last"])
        app.prepare_functional("REALTEK", "VOICE", "stop")
        self.assertIsNone(app.snapshot()["pending"])
        self.assertIsNotNone(wait(lambda: "mpring 0 0" in fake.writes))
        self.assertIn("mpring 0 0", fake.writes)

    def test_functional_rejects_unknown_and_records_operator_verdict(self):
        app = self.app
        app.prepare_functional("REALTEK", "NOPE", "start")
        self.assertIsNone(app.snapshot()["pending"])
        app.prepare_functional("REALTEK", "VOICE", "hack")
        self.assertIsNone(app.snapshot()["pending"])
        self.assertEqual(self.fake.writes, [], "未知方案 / 阶段不得下发任何命令")
        app.set_functional_verdict("REALTEK", "LED", "PASS")
        verdict = app.snapshot()["functional"]["verdicts"]["REALTEK:LED"]
        self.assertEqual(verdict["verdict"], "PASS")
        self.assertEqual(verdict["by"], "OPERATOR")
        app.set_functional_verdict("REALTEK", "LED", "")
        self.assertNotIn("REALTEK:LED", app.snapshot()["functional"]["verdicts"])

    def test_usb_machine_verdict_without_approval(self):
        original = self.fake.console_write

        def reply(command, seconds=1.0):
            original(command, seconds)
            return "/tmp/mnt/usb1_1" if "usb" in command else ""

        self.fake.console_write = reply
        self.app.prepare_functional("MTK", "USB", "start")
        self.assertIsNone(self.app.snapshot()["pending"])
        found = wait(lambda: self.app.snapshot()["functional"]["verdicts"].get("MTK:USB"))
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "PASS")
        self.assertEqual(found["by"], "MACHINE")

    def _button_round(self, reply_text, *, drained=False):
        original = self.fake.console_write

        def reply(command, seconds=1.0):
            original(command, seconds)
            return reply_text if command == "consoleset off" and not drained else ""

        self.fake.console_write = reply
        if drained:
            self.fake.pending_output = [reply_text]
        app = self.app
        app.prepare_functional("REALTEK", "BUTTON", "start")
        self.assertIsNone(app.snapshot()["pending"])
        self.assertIsNotNone(wait(lambda: "consoleset on" in self.fake.writes))
        self.assertEqual(app.button_capture, "REALTEK:BUTTON")
        app.prepare_functional("REALTEK", "BUTTON", "stop")
        self.assertIsNone(app.snapshot()["pending"])
        found = wait(lambda: app.snapshot()["functional"]["verdicts"].get("REALTEK:BUTTON"))
        self.assertIsNone(app.button_capture, "结束后应释放按键采集保护")
        return found

    def test_realtek_button_all_signals_auto_pass(self):
        found = self._button_round(
            "WPS Button success!\nWIFI Button success!\nReset Button success!")
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "PASS")
        self.assertEqual(found["by"], "MACHINE")
        self.assertIn("echo btn_test 1 > /var/run/systemd.fifo",
                      " ; ".join(self.fake.writes))

    def test_realtek_button_duplicate_signals_still_pass(self):
        found = self._button_round(
            "WPS Button success!\nWPS Button success!\n"
            "WIFI Button success!\nWIFI Button success!\n"
            "Reset Button success!\nReset Button success!")
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "PASS")

    def test_realtek_button_tolerates_prompt_case_and_ansi(self):
        found = self._button_round(
            "# WPS button SUCCESS!\n[BTN] \x1b[32mWIFI Button success!\x1b[0m\n"
            "Reset BUTTON success!")
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "PASS")

    def test_realtek_button_reads_backlog_before_stop_command(self):
        found = self._button_round(
            "WPS Button success!\nWIFI Button success!\nReset Button success!",
            drained=True)
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "PASS")
        self.assertIn("采集", self.app.snapshot()["functional"]["last"]["REALTEK:BUTTON"])

    def test_realtek_button_real_device_log_auto_pass(self):
        found = self._button_round(REALTEK_BUTTON_LOG, drained=True)
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "PASS")
        self.assertIn("三种按键打印齐全", found["note"])
        last = self.app.snapshot()["functional"]["last"]["REALTEK:BUTTON"]
        self.assertIn("命中 3/3", last)
        self.assertIn("WIFI Button success!", last)

    def test_realtek_button_real_device_missing_wifi_lists_real_line(self):
        log = "\n".join(line for line in REALTEK_BUTTON_LOG.splitlines()
                        if "WIFI Button success" not in line)
        found = self._button_round(log, drained=True)
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "FAIL")
        self.assertIn("WIFI Button success!", found["note"])

    def test_realtek_button_missing_signal_auto_fail(self):
        found = self._button_round(
            "WPS Button success!\nReset Button success!", drained=True)
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "FAIL")
        self.assertEqual(found["by"], "MACHINE")
        self.assertIn("WIFI Button success!", found["note"])

    def test_realtek_button_do_something_log_no_longer_passes(self):
        """没完整进入按键测试时的 do something 打印不能被误判为成功。"""
        found = self._button_round(
            "# WPS button do something for wlan0\n"
            "WIFI On/Off button do something\n"
            "1.Reset button reboot the system", drained=True)
        self.assertIsNotNone(found)
        self.assertEqual(found["verdict"], "FAIL")

    def test_realtek_button_survives_reset_reboot_during_capture(self):
        """Reset 触发 reboot 掐断会话：之前定时采集到的打印仍能判定 PASS。"""
        app = self.app
        self.fake.pending_output = [REALTEK_BUTTON_LOG]
        app.prepare_functional("REALTEK", "BUTTON", "start")
        app._capture_button_output()
        self.assertEqual(app.functional_outputs["REALTEK:BUTTON"],
                         [REALTEK_BUTTON_LOG])
        # 设备已重启：结束时既无积压回显，consoleset off 也没有回显。
        app.prepare_functional("REALTEK", "BUTTON", "stop")
        found = app.snapshot()["functional"]["verdicts"]["REALTEK:BUTTON"]
        self.assertEqual(found["verdict"], "PASS")
        self.assertIn("命中 3/3",
                      app.snapshot()["functional"]["last"]["REALTEK:BUTTON"])
        self.assertIsNone(app.button_capture)

    # -- 按键回显直通终端操控 ----------------------------------------------
    @staticmethod
    def _log_texts(mailbox):
        texts = []
        while not mailbox.empty():
            event = mailbox.get_nowait()
            if event.get("type") == "log":
                texts.append(event["text"])
        return "\n".join(texts)

    def test_button_echo_lines_strip_ansi_prompt_and_blank(self):
        self.assertEqual(
            _gui.button_echo_lines(
                "\x1b[32m# WPS button do something for wlan0\x1b[0m\n#\n\n$  \n"
                "WIFI On/Off button do something\n"),
            ["# WPS button do something for wlan0",
             "WIFI On/Off button do something"])

    def test_button_capture_prints_raw_echo_to_terminal(self):
        """按键打印不再只静默进判定缓冲：终端操控应逐行看到原文。"""
        app = self.app
        mailbox: queue.Queue = queue.Queue()
        app.subscribers.append(mailbox)
        app.prepare_functional("REALTEK", "BUTTON", "start")
        self.assertIn("按键回显直通已开启", self._log_texts(mailbox))
        self.fake.pending_output = [REALTEK_BUTTON_LOG]
        app._capture_button_output()
        logs = self._log_texts(mailbox)
        self.assertIn("[按键回显]", logs)
        self.assertIn("[按键回显] WIFI Button success!", logs)
        self.assertIn("[按键回显] Reset Button success!", logs)
        self.assertIn("[按键回显] ===> system reboot now", logs)
        self.assertIn(REALTEK_BUTTON_LOG,
                      app.functional_outputs["REALTEK:BUTTON"],
                      "终端打印不能吞掉判定用的原文")

    def test_terminal_btn_command_prints_pending_echo(self):
        app = self.app
        mailbox: queue.Queue = queue.Queue()
        app.subscribers.append(mailbox)
        self.fake.pending_output = [
            "WIFI Button success!\nWPS Button success!\n"]
        app.run_command("btn", "btn-echo-1")
        logs = self._log_texts(mailbox)
        self.assertIn("[按键回显] WIFI Button success!", logs)
        self.assertIn("[按键回显] WPS Button success!", logs)
        self.assertNotIn("未读到", logs)
        self.assertEqual(self.fake.writes, [], "读取回显不得下发任何设备命令")

    def test_terminal_btn_command_explains_empty_read(self):
        app = self.app
        mailbox: queue.Queue = queue.Queue()
        app.subscribers.append(mailbox)
        app.run_command("btn", "btn-echo-2")
        self.assertIn("本次未读到设备打印", self._log_texts(mailbox))

    def test_button_capture_stops_after_session_loss(self):
        """Reset 触发 reboot 掐断会话：停止高频轮询并给出可操作提示。"""
        app = self.app
        mailbox: queue.Queue = queue.Queue()
        app.subscribers.append(mailbox)
        app.prepare_functional("REALTEK", "BUTTON", "start")
        self._log_texts(mailbox)

        def broken(*_args, **_kwargs):
            raise OSError("telnet closed by reboot")

        self.fake.drain = broken
        app._capture_button_output()
        self.assertIsNone(app.button_capture)
        self.assertFalse(app.button_capture_pending)
        self.assertIn("设备会话已断开", self._log_texts(mailbox))

    def test_realtek_led_restore_runs_without_approval(self):
        app = self.app
        app.prepare_functional("REALTEK", "LED", "restore")
        self.assertIsNone(app.snapshot()["pending"])
        self.assertIn("mpctl led restore", self.fake.writes)

    # -- 原始回显通道（开关可控） ------------------------------------------
    def test_terminal_reveal_switch_controls_plaintext(self):
        mailbox: queue.Queue = queue.Queue()
        self.app.subscribers.append(mailbox)

        def raw_read(command, seconds=0.9):
            return "SUPER_PASSWORD=PlainTextValue"

        self.fake.console_reveal = raw_read
        self.app.run_command("flash get SUPER_PASSWORD", "rid-reveal", True)
        logs = [e["text"] for e in (
            [mailbox.get_nowait() for _ in range(mailbox.qsize())])
            if e.get("type") == "log"]
        self.assertTrue(any("PlainTextValue" in text for text in logs), logs)

        mailbox2: queue.Queue = queue.Queue()
        self.app.subscribers.append(mailbox2)
        self.app.run_command("flash get SUPER_PASSWORD", "rid-masked", False)
        masked = [e["text"] for e in (
            [mailbox2.get_nowait() for _ in range(mailbox2.qsize())])
            if e.get("type") == "log"]
        self.assertTrue(any("<REDACTED>" in text for text in masked), masked)
        self.assertFalse(any("PlainTextValue" in text for text in masked), masked)

    # -- 提速：状态采集合并 flash get 多键 --------------------------------
    def test_status_collection_uses_one_multiget(self):
        from workbench_console import collect_status

        class Counting:
            def __init__(self):
                self.calls: list[str] = []

            def console_run(self, command, seconds=0.9):
                self.calls.append(command)
                if command.startswith("flash get "):
                    return "\n".join(f"{k}=V" for k in command.split()[2:]) + "\n"
                if command == "id":
                    return "uid=0(root)"
                if command.startswith("cat /proc/uptime"):
                    return "123.4 99.0"
                return "HW_HWVER=V1.0"

        session = Counting()
        state = collect_status(session, "192.168.1.1", "REALTEK")
        self.assertTrue(state["online"])
        self.assertEqual(len(session.calls), 4, session.calls)
        self.assertTrue(any(c.startswith("flash get HW_HWVER LAN_IP_ADDR")
                           for c in session.calls), session.calls)
        self.assertEqual(state["values"]["LAN_DHCP"], "V")

    def _factory_reset(self):
        app, fake = self.app, self.fake
        self._write(FORM)
        self.assertTrue(app.snapshot()["production"]["factory_reset_available"])
        count_before = len(fake.writes)
        app.prepare_factory_reset({})
        pending = app.snapshot()["pending"]
        self.assertIsNotNone(pending)
        self.assertEqual(pending["kind"], "factory_reset")
        self.assertEqual(len(pending["commands"]), 2)
        self.assertEqual(len(fake.writes), count_before,
                         "审核前不得下发任何生效命令")
        self.assertTrue(app.approve(pending["hash"]))
        note = wait(lambda: app.factory_reset_note and app.session is None)
        self.assertIsNotNone(note)
        return pending

    def test_factory_reset_with_reboot_breaks_loop(self):
        self._factory_reset()
        self.assertIn("flash default cs", self.fake.writes)
        self.assertIn("reboot", self.fake.writes)
        self.assertEqual(self.fake.writes[-1], "reboot", "reboot 之后不得再下发命令")
        self.assertTrue(self.fake.closed)
        self.assertIn("请手动重连", self.app.factory_reset_note)

    # -- 设备重启（reboot） ------------------------------------------------
    def _reboot(self, profile: str = "REALTEK"):
        app = self.app
        count_before = len(self.fake.writes)
        app.prepare_reboot({"profile": profile})
        pending = app.snapshot()["pending"]
        self.assertIsNotNone(pending, f"{profile} 未生成重启审核")
        self.assertEqual(pending["kind"], "reboot")
        self.assertEqual(len(self.fake.writes), count_before,
                         "审核前不得下发 reboot")
        return pending

    def test_reboot_pending_per_profile(self):
        for code in ("REALTEK", "HISILICON", "MTK"):
            pending = self._reboot(code)
            row = pending["commands"][0]
            self.assertEqual(row["command"], "reboot", code)
            self.assertIn("命令来源", pending["preview"])
            self.app.cancel()
            wait(lambda: self.app.snapshot()["pending"] is None)

    def test_reboot_hisilicon_uses_factory_mode_command(self):
        pending = self._reboot("HISILICON")
        self.assertIn("factory_mode", pending["preview"]["命令来源"])

    def test_reboot_mtk_falls_back_to_generic_reboot(self):
        pending = self._reboot("MTK")
        self.assertIn("回退", pending["preview"]["命令来源"])
        self.assertEqual(pending["commands"][0]["command"], "reboot")

    def test_reboot_without_session_stops_cleanly(self):
        self.app.session = None
        pending = self._reboot("REALTEK")
        self.assertTrue(self.app.approve(pending["hash"]))
        self.assertIsNone(wait(lambda: self.app.reboot_note, timeout=1.0))
        self.assertIsNone(self.app.session)
        self.assertEqual(self.fake.writes, [])

    def test_reboot_reconnects_and_records_result(self):
        app, fake = self.app, self.fake
        app.production_result = {"profile": "REALTEK", "verdict": "PASS",
                                 "passed": 1, "total": 1, "rows": [],
                                 "at": "2026-12-08T10:00:00", "note": ""}
        app.credentials = {"user": "root", "password": "pw"}
        fresh = FakeSession(BASE)
        app._open_session = lambda user, password: fresh
        pending = self._reboot("REALTEK")
        self.assertTrue(app.approve(pending["hash"]))
        self.assertTrue(wait(lambda: fake.closed), "reboot 后必须主动关闭旧会话")
        note = wait(lambda: app.reboot_note and "自动重连成功" in app.reboot_note)
        self.assertIsNotNone(note, app.reboot_note)
        self.assertIs(app.session, fresh)
        rows = [r for r in app.production_result["rows"] if r["field"] == "设备重启"]
        self.assertEqual(len(rows), 1, app.production_result["rows"])
        self.assertEqual(rows[0]["status"], "RECORD")
        self.assertEqual(rows[0]["command"], "reboot")

    def test_reboot_without_write_creates_record_only_result(self):
        app = self.app
        app.production_result = None
        app.credentials = {"user": "root", "password": "pw"}
        app._open_session = lambda user, password: FakeSession(BASE)
        pending = self._reboot("MTK")
        self.assertTrue(app.approve(pending["hash"]))
        result = wait(lambda: app.production_result)
        self.assertEqual(result["verdict"], "RECORD")
        self.assertEqual(result["profile"], "MTK")
        rows = [r for r in result["rows"] if r["field"] == "设备重启"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "RECORD")
        wait(lambda: app.reboot_note and "自动重连成功" in app.reboot_note)

    def test_reboot_reconnect_skipped_without_credentials(self):
        app = self.app
        app._open_session = lambda user, password: FakeSession(BASE)
        import workbench_gui_server as srv

        original = srv.load_credentials
        srv.load_credentials = lambda: {"user": "", "password": ""}
        try:
            pending = self._reboot("REALTEK")
            self.assertTrue(app.approve(pending["hash"]))
            note = wait(lambda: app.reboot_note and "没有可用凭据" in app.reboot_note)
            self.assertIsNotNone(note, app.reboot_note)
            self.assertIsNone(app.session)
        finally:
            srv.load_credentials = original


    def test_terminal_accepts_native_read_command(self):
        mailbox: queue.Queue = queue.Queue()
        self.app.subscribers.append(mailbox)
        self.app.run_command("flash get HW_HWVER", "rid-1")
        events = []
        while not mailbox.empty():
            events.append(mailbox.get_nowait())
        logs = [e["text"] for e in events if e.get("type") == "log"]
        self.assertTrue(any("$ flash get HW_HWVER" in text for text in logs), logs)
        self.assertTrue(any("HW_HWVER=V1.0" in text for text in logs), logs)
        self.assertTrue(any("执行完成" in text for text in logs), logs)
        states = [e for e in events if e.get("type") == "command_state"]
        self.assertEqual([s["status"] for s in states], ["running", "done"])
        self.assertEqual(states[-1]["output_lines"] > 0, True)

    def test_terminal_rejects_native_write_command(self):
        mailbox: queue.Queue = queue.Queue()
        self.app.subscribers.append(mailbox)
        self.app.run_command("flash set HW_HWVER HACKED", "rid-2")
        events = []
        while not mailbox.empty():
            events.append(mailbox.get_nowait())
        logs = [e["text"] for e in events if e.get("type") == "log"]
        self.assertTrue(any("门控拒绝" in text and "只读命令" in text
                            for text in logs), logs)
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.fake.values["HW_HWVER"], "V1.0")

    def test_terminal_unknown_command_has_actionable_hint(self):
        mailbox: queue.Queue = queue.Queue()
        self.app.subscribers.append(mailbox)
        self.app.run_command("foobar", "rid-3")
        events = []
        while not mailbox.empty():
            events.append(mailbox.get_nowait())
        logs = [e["text"] for e in events if e.get("type") == "log"]
        self.assertTrue(any("可直接粘贴设备只读命令" in text for text in logs), logs)


class TestLocalPersistence(unittest.TestCase):
    """本机凭据 / 常用值持久化：全程隔离到 Temp，不写真机用户目录、不连设备。"""

    def setUp(self):
        self.tmp = Path(tempfile.gettempdir()) / "tw-test-persistence"
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.orig = (_gui._CRED_FILE, _gui._FORM_FILE,
                     _gui.save_host, _gui.connect_log)
        self.env_names = tuple(_gui._FORM_ENV_KEYS.values())
        self.orig_env = {name: os.environ.get(name) for name in self.env_names}
        for name in self.env_names:
            os.environ.pop(name, None)
        _gui._CRED_FILE = self.tmp / "credentials.json"
        _gui._FORM_FILE = self.tmp / "form-defaults.json"
        _gui.save_host = lambda host: None
        _gui.connect_log = lambda message: None
        for f in (_gui._CRED_FILE, _gui._FORM_FILE):
            f.unlink(missing_ok=True)

    def tearDown(self):
        for name, value in self.orig_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        (_gui._CRED_FILE, _gui._FORM_FILE,
         _gui.save_host, _gui.connect_log) = self.orig
        for f in (self.tmp / "credentials.json", self.tmp / "form-defaults.json"):
            f.unlink(missing_ok=True)

    def _app(self) -> Workbench:
        app = make_app()
        app.refresh_state = lambda emit=True: None
        return app

    def test_credentials_status_never_exposes_password(self):
        _gui.save_credentials("supertelnet", "Secret!123")
        status = _gui.credentials_status()
        self.assertEqual(status, {"saved": True, "user": "supertelnet"})
        self.assertNotIn("password", json.dumps(status))
        self.assertEqual(_gui.load_credentials()["password"], "Secret!123")

    def test_connect_falls_back_to_saved_credentials(self):
        _gui.save_credentials("supertelnet", "Secret!123")
        app = self._app()
        fake = object()
        app._open_session = lambda user, password: fake
        app.connect("", "")
        self.assertIs(app.session, fake)
        self.assertEqual(app.credentials,
                         {"user": "supertelnet", "password": "Secret!123"})
        self.assertFalse(app.connecting)

    def test_connect_rejects_mismatched_user_without_password(self):
        _gui.save_credentials("supertelnet", "Secret!123")
        app = self._app()
        app._open_session = lambda user, password: object()
        app.connect("otheruser", "")
        self.assertIsNone(app.session)

    def test_form_defaults_builtin_save_and_reset(self):
        app = self._app()
        self.assertEqual(app.form_defaults, _gui.BUILTIN_FORM_DEFAULTS)
        app.set_form_defaults({"web_user": "myuser", "web_password": "P@ss!1",
                               "admin_user": "root", "admin_password": "YnQtcG9u"})
        self.assertEqual(app.form_defaults["web_user"], "myuser")
        self.assertEqual(_gui.load_form_defaults()["web_password"], "P@ss!1")
        app.set_form_defaults({"reset": True})
        self.assertEqual(app.form_defaults, _gui.BUILTIN_FORM_DEFAULTS)

    def test_form_defaults_reject_shell_metachars(self):
        app = self._app()
        app.set_form_defaults({"web_user": "a; reboot", "web_password": "ok123"})
        self.assertEqual(app.form_defaults["web_user"], "")
        self.assertEqual(app.form_defaults["web_password"], "ok123")

    def test_form_defaults_env_overrides_builtin(self):
        os.environ.update({
            "TW_WEB_USER": "envuser", "TW_WEB_PASSWORD": "Env!123",
            "TW_ADMIN_USER": "envadmin", "TW_ADMIN_PASSWORD": "Env!456",
        })
        expected = {"web_user": "envuser", "web_password": "Env!123",
                    "admin_user": "envadmin", "admin_password": "Env!456"}
        self.assertEqual(_gui.builtin_form_defaults(), expected)
        app = self._app()
        self.assertEqual(app.form_defaults, expected)
        app.set_form_defaults({"reset": True})
        self.assertEqual(app.form_defaults, expected)

    def test_form_defaults_env_invalid_or_blank_falls_back(self):
        os.environ["TW_WEB_USER"] = "a; reboot"
        os.environ["TW_ADMIN_PASSWORD"] = "   "
        defaults = _gui.builtin_form_defaults()
        self.assertEqual(defaults["web_user"], _gui.BUILTIN_FORM_DEFAULTS["web_user"])
        self.assertEqual(defaults["admin_password"],
                         _gui.BUILTIN_FORM_DEFAULTS["admin_password"])
        self.assertEqual(defaults["web_password"],
                         _gui.BUILTIN_FORM_DEFAULTS["web_password"])

    def test_form_defaults_saved_file_wins_over_env(self):
        os.environ["TW_WEB_USER"] = "envuser"
        app = self._app()
        app.set_form_defaults({"web_user": "myuser", "web_password": "P@ss!1",
                               "admin_user": "root", "admin_password": "ok123"})
        loaded = _gui.load_form_defaults()
        self.assertEqual(loaded["web_user"], "myuser")
        self.assertNotEqual(loaded["web_user"],
                            _gui.BUILTIN_FORM_DEFAULTS["web_user"])

    def test_snapshot_exposes_form_defaults_but_not_telnet_password(self):
        _gui.save_credentials("supertelnet", "Secret!123")
        snap = json.dumps(self._app().snapshot(), ensure_ascii=False)
        self.assertIn("useradmin", snap)
        self.assertIn("supertelnet", snap)
        self.assertNotIn("Secret!123", snap)


if __name__ == "__main__":
    unittest.main(verbosity=2)
