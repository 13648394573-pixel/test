"""产测表单计划离线回归：不连真机、不写任何设备。

表单 7 项必填：SN / MAC / SSID 2.4G / SSID 5G / 厂商 ID / 客户代码 / 型号；
可选两组账号口令（普通 WEB、超级），必须成对填写、对外一律脱敏。
2.4G 与 5G SSID 分离、厂商 ID 与型号手填，均为客户定制场景。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_HERE.parent / "app-src" / "backend"))

from production_form import (  # noqa: E402
    FormError, build_plan, clean_form, extract_readback, profile_options,
)

FORM = {
    "sn": "XPONDD91C1E6",
    "mac": "60:D2:DD:91:C1:E6",
    "ssid": "XPON-1234",
    "ssid_5g": "CUST-5G-8899",   # 客户定制：故意不等于 2.4G + "-5G"
    "vendor_id": "HWTC",         # 故意与 SN 前 4 位 XPON 不同
    "customer_code": "C11470-03",
    "model": "UN-G728AX",        # 型号：瑞昱方案对应 3 个物理键
}
CREDS = {
    "web_user": "useradmin", "web_password": "P@ssw0rd!",
    "admin_user": "superadmin", "admin_password": "Sup3r#Pass",
}


class FormPlanTests(unittest.TestCase):
    def test_profile_options(self):
        self.assertEqual({p["code"] for p in profile_options()},
                         {"REALTEK", "HISILICON", "MTK"})

    def test_clean_form_normalizes(self):
        form = clean_form(FORM)
        self.assertEqual(form["mac"], "60D2DD91C1E6")
        self.assertEqual(form["sn"], "XPONDD91C1E6")
        self.assertEqual(form["ssid"], "XPON-1234")
        self.assertEqual(form["ssid_5g"], "CUST-5G-8899")
        self.assertEqual(form["vendor_id"], "HWTC")
        self.assertEqual(form["model"], "UN-G728AX")

    def test_realtek_plan(self):
        plan = build_plan("REALTEK", FORM)
        self.assertTrue(all(c.startswith("flash set ") for c in plan.commands))
        self.assertIn("flash set HW_SERIAL_NO XPONDD91C1E6", plan.commands)
        self.assertIn("flash set ELAN_MAC_ADDR 60D2DD91C1E6", plan.commands)
        self.assertIn("flash set GPON_SN XPONDD91C1E6", plan.commands)
        self.assertIn("flash set DEFAULT_WLAN_SSID XPON-1234", plan.commands)
        self.assertIn("flash set DEFAULT_WLAN_SSID_5G CUST-5G-8899", plan.commands)
        self.assertIn("flash set CONFIG_NAME C11470-03", plan.commands)
        self.assertIn("flash set HW_CWMP_MANUFACTURER HWTC", plan.commands)
        self.assertEqual(len(plan.commands), 11)
        joined = "\n".join(plan.commands)
        self.assertNotIn("XPON-1234-5G", joined)
        self.assertNotIn("flash set HW_CWMP_MANUFACTURER XPON", joined)
        for forbidden in ("PASSWORD", "WPAKEY", "HW_HWVER",
                          "default cs", "reboot", "rm "):
            self.assertNotIn(forbidden, joined)
        self.assertTrue(all(s.read_command.startswith("flash get ") for s in plan.steps))
        self.assertIn("reboot", " ".join(plan.commit_hint))
        self.assertEqual(plan.preview()["产测方案"].split(" / ")[0], "REALTEK")

    def test_hisilicon_plan(self):
        plan = build_plan("HISILICON", FORM)
        self.assertTrue(all(c.startswith("hi_cfm set ") for c in plan.commands))
        self.assertIn("hi_cfm set sysinfo.equipment_id UN-G728AX", plan.commands)
        self.assertIn("hi_cfm set sysinfo.gateway_mac 60:D2:DD:91:C1:E6", plan.commands)
        self.assertIn("hi_cfm set default.ssidname XPON-1234", plan.commands)
        self.assertIn("hi_cfm set sysinfo.customer_code C11470-03", plan.commands)
        self.assertEqual(len(plan.commands), 10)
        joined = "\n".join(plan.commands)
        for forbidden in ("ssidpwd", "userpwd", "adminuserpwd", "restore"):
            self.assertNotIn(forbidden, joined)
        self.assertIn("hi_cfm test restore", " ".join(plan.commit_hint))

    def test_mtk_plan(self):
        plan = build_plan("MTK", FORM)
        self.assertIn("sys mac 60D2DD91C1E6 -n", plan.commands)
        self.assertIn("prolinecmd serialnum set XPONDD91C1E6", plan.commands)
        self.assertIn("prolinecmd ssid set XPON-1234", plan.commands)
        self.assertIn("prolinecmd productclass set UN-G728AX", plan.commands)
        self.assertIn("prolinecmd romfileselect set C11470-03", plan.commands)
        self.assertEqual(len(plan.commands), 8)
        joined = "\n".join(plan.commands)
        for forbidden in ("wpakey", "webpwd", "restore default", "clear 1"):
            self.assertNotIn(forbidden, joined)

    def test_model_written_to_three_realtek_keys(self):
        plan = build_plan("REALTEK", FORM)
        for command in ('flash set HW_CWMP_PRODUCTCLASS "UN-G728AX"',
                        'flash set GPON_ONU_MODEL "UN-G728AX"',
                        'flash set EPON_EXTONU_MODEL "UN-G728AX"'):
            self.assertIn(command, plan.commands)
        steps = [s for s in plan.steps if s.field == "PRODUCT_CLASS"]
        self.assertEqual(len(steps), 3)
        self.assertEqual({s.read_command for s in steps},
                         {"flash get HW_CWMP_PRODUCTCLASS",
                          "flash get GPON_ONU_MODEL",
                          "flash get EPON_EXTONU_MODEL"})
        self.assertEqual(plan.preview()["型号"], "UN-G728AX")

    def test_credentials_written_but_never_exposed(self):
        plan = build_plan("REALTEK", {**FORM, **CREDS})
        self.assertTrue(plan.credentials_included)
        self.assertEqual(len(plan.commands), 15)
        for command in ("flash set NORMAL_NAME useradmin",
                        "flash set NORMAL_PASSWORD P@ssw0rd!",
                        "flash set SUPER_NAME superadmin",
                        "flash set SUPER_PASSWORD Sup3r#Pass"):
            self.assertIn(command, plan.commands)   # 真实命令可下发
        sensitive = [s for s in plan.steps if s.sensitive]
        self.assertEqual({s.field for s in sensitive},
                         {"WEB_PASSWORD", "ADMIN_PASSWORD"})
        # 审核弹窗 / 结果表 / 状态快照能拿到的一切内容都不得含口令明文
        blob = json.dumps([s.as_dict() for s in plan.steps] + [plan.preview()],
                          ensure_ascii=False)
        for secret in ("P@ssw0rd!", "Sup3r#Pass"):
            self.assertNotIn(secret, blob)
        self.assertIn("<REDACTED>", blob)
        for step in sensitive:
            self.assertEqual(step.display_value("anything"), "<REDACTED>")
            self.assertIn("<REDACTED>", step.masked_command())
            self.assertIn("<REDACTED>", step.masked_rollback_command())

    def test_credential_groups_must_pair(self):
        pairs = [
            {"web_user": "useradmin"},
            {"web_password": "P@ssw0rd!"},
            {"admin_user": "superadmin"},
            {"admin_password": "Sup3r#Pass"},
        ]
        for extra in pairs:
            with self.subTest(extra=extra), self.assertRaises(FormError):
                build_plan("REALTEK", {**FORM, **extra})

    def test_credential_chars_allowed_but_injection_rejected(self):
        allowed = build_plan("REALTEK", {**FORM, "web_user": "useradmin",
                                         "web_password": "P@ss/w0rd!#X="})
        self.assertIn("flash set NORMAL_PASSWORD P@ss/w0rd!#X=", allowed.commands)
        for bad in ("p;reboot", "p$(id)", "p with space", 'p"quoted', "p|cat"):
            with self.subTest(bad=bad), self.assertRaises(FormError):
                build_plan("REALTEK", {**FORM, "web_user": "useradmin",
                                       "web_password": bad})

    def test_derived_values(self):
        plan = build_plan("REALTEK", FORM)
        self.assertEqual(plan.derived["OUI"], "60D2DD")
        self.assertEqual(plan.derived["GPON_SN"], "XPONDD91C1E6")
        self.assertEqual(plan.derived["MAC_COLON"], "60:D2:DD:91:C1:E6")
        # 5G SSID、厂商 ID、型号都是输入，不再出现在「自动派生」里。
        self.assertNotIn("SSID_5G", plan.derived)
        self.assertNotIn("VENDOR_ID", plan.derived)
        self.assertNotIn("PRODUCT_CLASS", plan.derived)
        self.assertEqual(plan.inputs["ssid_5g"], "CUST-5G-8899")
        self.assertEqual(plan.inputs["vendor_id"], "HWTC")

    def test_ssid_2g_5g_are_independent(self):
        plan = build_plan("REALTEK", FORM)
        joined = "\n".join(plan.commands)
        self.assertIn("flash set DEFAULT_WLAN_SSID XPON-1234", joined)
        self.assertIn("flash set DEFAULT_WLAN_SSID_5G CUST-5G-8899", joined)
        self.assertNotIn("flash set DEFAULT_WLAN_SSID_5G XPON-1234-5G", joined)
        preview = plan.preview()
        self.assertEqual(preview["SSID 2.4G"], "XPON-1234")
        self.assertEqual(preview["SSID 5G"], "CUST-5G-8899")
        self.assertEqual(preview["厂商 ID"], "HWTC")

    def test_vendor_id_independent_from_sn(self):
        # SN 没有字母厂商前缀时，仍按操作者填写的厂商 ID 写入，不跳过。
        plan = build_plan("REALTEK", {**FORM, "sn": "1234DD91C1E6"})
        joined = "\n".join(plan.commands)
        self.assertIn("flash set HW_CWMP_MANUFACTURER HWTC", joined)
        self.assertFalse(any("VENDOR_ID" in item for item in plan.skipped))

    def test_unsafe_inputs_rejected(self):
        cases = [
            ({**FORM, "mac": "60D2DD91C1"}, "mac"),
            ({**FORM, "ssid": "XPON 1234"}, "ssid"),
            ({**FORM, "sn": "XPON$(id)"}, "sn"),
            ({**FORM, "customer_code": ""}, "customer_code"),
            ({**FORM, "sn": "XPON;reboot"}, "sn"),
            ({**FORM, "ssid_5g": "5G SSID"}, "ssid_5g"),
            ({**FORM, "ssid_5g": "A$(id)"}, "ssid_5g"),
            ({**FORM, "vendor_id": "HW;reboot"}, "vendor_id"),
            ({**FORM, "vendor_id": "$(id)"}, "vendor_id"),
            ({**FORM, "model": "UN G728AX"}, "model"),
            ({**FORM, "model": "UN$(id)"}, "model"),
        ]
        for form, _label in cases:
            with self.subTest(form=form), self.assertRaises(FormError):
                build_plan("REALTEK", form)

    def test_missing_new_fields_rejected(self):
        for key in ("ssid_5g", "vendor_id", "model"):
            form = dict(FORM)
            form.pop(key)
            with self.subTest(key=key), self.assertRaises(FormError):
                build_plan("REALTEK", form)

    def test_unknown_profile(self):
        with self.assertRaises(LookupError):
            build_plan("NO_SUCH", FORM)

    def test_rollback_command(self):
        plan = build_plan("REALTEK", FORM)
        step = next(s for s in plan.steps if s.field == "MAC")
        self.assertEqual(
            step.rollback_command("00:11:22:33:44:55"),
            "flash set ELAN_MAC_ADDR 00:11:22:33:44:55",
        )
        for bad in ("", "x;reboot", "$(id)", "a|b", "a'b"):
            with self.subTest(bad=bad), self.assertRaises(FormError):
                step.rollback_command(bad)

    def test_extract_readback(self):
        self.assertEqual(extract_readback("ELAN_MAC_ADDR=60d2dd91c1e6", "equals"),
                         "60d2dd91c1e6")
        self.assertEqual(extract_readback("  ok\nnoise", "raw"), "ok")
        self.assertEqual(extract_readback("a=b=c", "equals"), "b=c")
        self.assertEqual(extract_readback("sysinfo.gateway_mac=60:D2:DD:91:C1:E6", "raw"),
                         "60:D2:DD:91:C1:E6")
        self.assertEqual(extract_readback("gateway_mac: 60:D2:DD:91:C1:E6", "raw"),
                         "60:D2:DD:91:C1:E6")
        self.assertEqual(extract_readback("60:d2:dd:91:c1:e6", "raw"),
                         "60:d2:dd:91:c1:e6")


if __name__ == "__main__":
    unittest.main(verbosity=2)
