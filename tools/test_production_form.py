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
    FormError, REBOOT_FALLBACK, build_plan, clean_form, extract_readback,
    profile_options, read_catalog, reboot_command,
)
from app.skills.production_test.profiles import get_profile  # noqa: E402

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
        self.assertIn("hi_cfm set sysinfo.manufacturer HWTC", plan.commands)
        self.assertEqual(len(plan.commands), 11)
        joined = "\n".join(plan.commands)
        for forbidden in ("ssidpwd", "userpwd", "adminuserpwd", "restore"):
            self.assertNotIn(forbidden, joined)
        self.assertIn("hi_cfm test restore", " ".join(plan.commit_hint))
        # 现场确认的 EPON_MAC 回读命令
        self.assertEqual([s.read_command for s in plan.steps
                          if s.field == "EPON_MAC"],
                         ["hi_cfm get sysinfo.llid0_mac"])
        # 没填超级账号口令时，只有「写客户代码前」的 5 条固定前置命令
        self.assertEqual(len(plan.pre_steps), 5)
        self.assertTrue(all(pos == len(plan.steps) - 1
                            for pos, _ in plan.pre_steps))
        self.assertIn("cp -p /usr/local/factory/sysinfo.xml",
                      " ".join(text for _, text in plan.pre_steps))

    def test_hisilicon_auid_sn_can_differ_from_vendor_derivation(self):
        """auid.sn 允许与「厂商 ID + MAC」派生值不同。"""
        plan = build_plan("HISILICON", {
            **FORM, "auid_sn": "0x58 0x50 0x4F 0x4E 0xDD 0x91 0xAE 0x96"})
        self.assertIn(
            "hi_cfm set sysinfo.auid.sn 0x58 0x50 0x4F 0x4E 0xDD 0x91 0xAE 0x96",
            plan.commands)
        self.assertNotIn("0x48 0x57 0x54 0x43", " ".join(plan.commands))

    def test_hisilicon_pre_steps_bound_to_their_write_step(self):

        """填了超级账号口令后，两条 echo 绑在 adminusername 写入之前。



        模板只保留 ``{ADMIN_USER}`` / ``{ADMIN_PASSWORD}`` 占位符，实际值由

        表单填写项渲染：既验证占位符确实存在真实填充链路，也验证模板里不残留

        任何口令明文、渲染结果里不残留任何占位符。

        """

        templates = [step.command for step in get_profile("HISILICON").writes

                     if step.phase == "PRE_WRITE"]

        self.assertIn(

            "echo adminusername={ADMIN_USER} >> /usr/local/factory/factory.txt",

            templates)

        self.assertIn(

            "echo  adminuserpwd={ADMIN_PASSWORD} >> "

            "/usr/local/factory/factory.txt",

            templates)



        plan = build_plan("HISILICON", {**FORM, **CREDS})

        pre = [text for _, text in plan.pre_steps]

        self.assertEqual(len(pre), 7)

        echo_user = next(text for text in pre if "adminusername=" in text)

        echo_pwd = next(text for text in pre if "adminuserpwd=" in text)

        # 渲染值必须来自表单填写项（真实填充链路），而不是模板里的固定值

        self.assertIn(CREDS["admin_user"], echo_user)

        self.assertIn(CREDS["admin_password"], echo_pwd)

        # 下发前不得残留未解析占位符

        for text in pre:

            self.assertNotIn("{", text)

            self.assertNotIn("}", text)



        admin = next(i for i, s in enumerate(plan.steps)

                     if s.command.startswith("hi_cfm set default.adminusername"))

        echo_pos = {text: pos for pos, text in plan.pre_steps}[echo_user]

        self.assertEqual(echo_pos, admin)

        customer = len(plan.steps) - 1

        self.assertTrue(all(pos == customer for pos, text in plan.pre_steps

                            if text.startswith("cp -p")))



    def test_pre_steps_dropped_when_credentials_absent(self):

        """未填超级账号口令：带占位符的前置命令整条跳过，绝不原样下发。"""

        plan = build_plan("HISILICON", FORM)

        pre = [text for _, text in plan.pre_steps]

        self.assertEqual(len(pre), 5)

        joined = " ".join(pre)

        self.assertNotIn("adminusername=", joined)

        self.assertNotIn("adminuserpwd=", joined)

        self.assertNotIn("{ADMIN_USER}", joined)

        self.assertNotIn("{ADMIN_PASSWORD}", joined)

        self.assertTrue(any("未填写" in s for s in plan.skipped))

        # 固定前置命令（备份 / 补节点）不受影响

        self.assertTrue(any(text.startswith("cp -p") for text in pre))



    def test_read_catalog_lists_profile_reads(self):
        catalog = read_catalog()
        self.assertEqual(set(catalog), {"REALTEK", "HISILICON", "MTK"})
        self.assertIn("hi_cfm get sysinfo.llid0_mac",
                      [r["command"] for r in catalog["HISILICON"]["reads"]])
        self.assertTrue(all(r["command"] for r in catalog["REALTEK"]["reads"]))
        # EPON_MAC 回读是海思 reads 中的独立正式条目：字段归属 EPON_MAC、
        # 命令固定、已验证，终端操控读取表可直接展示并执行。
        reads = catalog["HISILICON"]["reads"]
        epon = [r for r in reads if r["field"] == "EPON_MAC"]
        self.assertEqual(len(epon), 1)
        self.assertEqual(epon[0]["command"], "hi_cfm get sysinfo.llid0_mac")
        self.assertTrue(epon[0]["verified"])
        self.assertEqual(reads.index(epon[0]), len(reads) - 1)
        # 条数与《读取指令更新.txt》一致：瑞昱 23、海思 21（20 条资料 + 第 21 条
        # EPON_MAC 回读）、MTK 19。
        self.assertEqual(catalog["REALTEK"]["count"], 23)
        self.assertEqual(catalog["HISILICON"]["count"], 21)
        self.assertEqual(catalog["MTK"]["count"], 19)
        # MTK「读取普通用户名」资料为空：留空待补，不得编造命令。
        self.assertEqual(catalog["MTK"]["pending"], 1)
        empty = [r for r in catalog["MTK"]["reads"] if not r["command"]]
        self.assertEqual([r["field"] for r in empty], ["WEB_USER"])
        # 方案严格隔离：不得互相串入别家命令。
        marks = {"REALTEK": ("flash get", "cat "),
                 "HISILICON": ("hi_cfm", "cat "),
                 "MTK": ("prolinecmd", "grep ", "cat ")}
        foreign = {"REALTEK": ("hi_cfm", "prolinecmd"),
                   "HISILICON": ("flash get", "prolinecmd"),
                   "MTK": ("flash get", "hi_cfm")}
        for code, info in catalog.items():
            joined = "\n".join(r["command"] for r in info["reads"])
            for word in foreign[code]:
                with self.subTest(profile=code, forbidden=word):
                    self.assertNotIn(word, joined)
            self.assertIn(marks[code][0], joined)
        # 折叠表每条「执行」都走终端只读白名单，不能被门控拒绝。
        from workbench_console import assert_console_read
        for code, info in catalog.items():
            for item in info["reads"]:
                if not item["command"]:
                    continue
                with self.subTest(profile=code, command=item["command"]):
                    assert_console_read(item["command"])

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


class RebootCommandTests(unittest.TestCase):
    """三套方案的「设备重启」命令都来自资料：有 reboot 取资料，没有则回退通用写法。"""

    def test_all_profiles_yield_reboot(self):
        for code in ("REALTEK", "HISILICON", "MTK"):
            with self.subTest(code=code):
                command, source = reboot_command(get_profile(code))
                self.assertEqual(command, "reboot")
                self.assertTrue(source)

    def test_realtek_takes_commit_step(self):
        command, source = reboot_command(get_profile("REALTEK"))
        self.assertEqual(command, "reboot")
        self.assertIn("生效序列", source)

    def test_hisilicon_takes_factory_mode_step(self):
        command, source = reboot_command(get_profile("HISILICON"))
        self.assertEqual(command, "reboot")
        self.assertIn("factory_mode", source)

    def test_mtk_falls_back_to_generic_reboot(self):
        command, source = reboot_command(get_profile("MTK"))
        self.assertEqual(command, REBOOT_FALLBACK)
        self.assertIn("回退", source)

    def test_missing_reboot_falls_back(self):
        class _Step:
            command = "prolinecmd restore default"
            note = ""

        class _Empty:
            factory_mode = ()
            pre_write = ()
            writes = ()
            commit = (_Step(),)

        command, source = reboot_command(_Empty())
        self.assertEqual(command, REBOOT_FALLBACK)
        self.assertIn("回退", source)

    def test_unsafe_step_is_not_used(self):
        class _Step:
            command = "reboot; rm -rf /tmp/x"
            note = ""

        class _Risky:
            factory_mode = ()
            pre_write = ()
            writes = ()
            commit = (_Step(),)

        command, source = reboot_command(_Risky())
        self.assertEqual(command, REBOOT_FALLBACK, source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
