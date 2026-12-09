# 瑞昱产测写入实测：命令清单与回滚方案

日期：2026-11-28 · 设备：瑞昱方案 ONU（telnet 192.168.1.1，实测机型 UN-WIFI5）
状态：**待审批**。本文档只列命令与回滚方式；脚本默认 dry-run，未下发任何写入。

对应待验证疑点：`REALTEK_GET_DEF_SEMANTICS` / `REALTEK_DEFAULT_CS_SCOPE`（HIGH）。

---

## 1. 目的与待证假设

资料把 `flash default cs + reboot` 放在全部 `flash set` 之后，注释为「恢复出厂使写入生效」。
但设备上 `flash` 的帮助写的是 `default <cs/hs> — write program default value to flash`，
即"把编译期默认值写入 flash"。若它把刚写入的产测值冲掉，整条产测流程就是错的。

唯一目的：**用最小、可回滚的一次写入，证明 `flash set` 的值在 `flash default cs + reboot` 之后是否保留。**

- **H1（资料成立）**：`flash set` 写 hs 区，`flash default cs` 只重置 cs 区 → 写入值保留。
- **H2（资料有误）**：`default cs` / `reboot` 连带重置 hs 区 → 写入值丢失，必须调整 Profile 的 commit 顺序。
- **H3（写入未落盘）**：`flash set` 只改内存，需要别的提交动作 → 回读仍是原值。

## 2. 只读实测事实（2026-11-28，未经任何写入）

| 事实 | 证据 | 对本次实测的意义 |
|---|---|---|
| 参数分 cs / hs 两区 | `flash all cs` 首行 `MIB Table Information(8)` 且含 `LAN_IP_ADDR=192.168.1.1`、`LAN_DHCP=0`、`WAN_MODE=7`；`flash all hs` 首行 `MIB Table Information(2)` 且含 `ELAN_MAC_ADDR`、`HW_SERIAL_NO`、`HW_HWVER`、`GPON_SN`、`NORMAL_PASSWORD`、`SUPER_PASSWORD`、`DEFAULT_WLAN_SSID`、`CONFIG_NAME` | **全部产测标识与口令都在 hs 区**；cs 区是网络/用户配置 |
| `default <cs/hs>` 语义 | `flash` 帮助：`write program default value to flash` | 是写入动作，且带区参数；`default cs` 作用于 cs 区 |
| `all [cs\|hs]` 只读 | `flash` 帮助：`dump all flash parameters` | 可在不写入的前提下做**全量参数基线**，这是回滚的依据 |
| `get` ≠ `get_def` | `flash get HW_HWVER` = 当前值；`flash get_def HW_HWVER` = 编译期默认值；`flash get_def ELAN_MAC_ADDR` 为芯片原厂值 | 判定必须用 `get`，不得用 `get_def` |
| 写入语法 | `set <MIB-NAME MIB-VALUE> [...]`，支持一次多键 | 单键写入即可，不必批量 |
| 权限 | telnet 登录为 `uid=1(useradmin)`，`flash get` 报 `/dev/voip/mgr errno=13`；`su -` 免密得 `uid=0(root)` | 所有命令必须在 root shell 下执行 |
| 其他分区手段 | `/proc/mtd` 存在 `static_conf`(mtd3, 128KB) 与 `/dev/mtd3ro`；`flash r <OFFSET>` 只读读原始 flash | 作为 R3 的取证/兜底，不在常规流程使用 |

**风险结论（必须让执行人知道）**：`flash default cs` 会重置整个 cs 区，其中包含管理 IP 与 DHCP 开关。
执行后 **设备可能换 IP、甚至 telnet 暂时失联**；口令在 hs 区，理论上不受影响，但未经写入验证。
因此 Phase B 的前置条件是「现场有人能物理接触设备（复位键/串口）」。

## 3. 最小变更设计

只动一个键：`HW_HWVER`。

选择理由：位于 hs 区、纯展示型标识、不参与 PON 注册 / 网络 / WiFi / 认证；
当前值与编译默认值不同，便于区分 H1 / H2 / H3；写入值可一眼辨认且可原路回滚。

- 测试值：`TWTEST1128`（仅 `A-Z 0-9 - . _ :`，不含空格与 shell 元字符）
- 原值 `V0`：执行时从基线读取，不硬编码
- **不写入**：MAC / SN / GPON SN / SSID / WPA / 各类口令 / `PON_DETECT_*` / `CONFIG_NAME`
- **不执行**：`flash clear`、`flash erase`、`flash w`、`flash_eraseall`、`rm`、任何 mtd 擦写

## 4. 命令清单

### Phase A — `flash set` 即时生效与回滚验证（零失联风险，建议先单独跑）

| # | 命令 | 类别 | 预期 / 观察点 |
|---|---|---|---|
| A0 | 登录 telnet 后 `su -` | 提权 | `uid=0(root)`；本机免密 |
| A1 | `flash get HW_HWVER` | 只读 | 记录 `V0` |
| A2 | `flash get_def HW_HWVER` | 只读 | 记录编译默认值 `VD` |
| A3 | `flash set HW_HWVER TWTEST1128` | **写入** | 仅改 hs 区一个键 |
| A4 | `flash get HW_HWVER` | 只读 | `TWTEST1128` → 证明 `set` 即时生效 |
| A5 | `flash all hs \| grep HW_HWVER` | 只读 | hs 区出现测试值 → 证明写入落在 hs 区 |
| A6 | `flash set HW_HWVER <V0>` | **写入（回滚）** | 恢复原值 |
| A7 | `flash get HW_HWVER` | 只读 | 必须等于 `V0`，否则立即停止并报告 |

A 阶段**不下发** `flash default cs`、不下发 `reboot`，无重启窗口，风险最低。
它能单独回答：`flash set` 是否即时生效、是否写 hs 区、单键回滚是否可靠。

### Phase B — 资料流程验证（高风险，需单独确认）

| # | 命令 | 类别 | 预期 / 观察点 | 风险 |
|---|---|---|---|---|
| B0 | `flash set HW_HWVER TWTEST1128` | **写入** | 同 A3 | 低 |
| B1 | `flash get HW_HWVER` | 只读 | `TWTEST1128` | 无 |
| B2 | `flash default cs` | **写入（高危）** | 按帮助语义重置整个 cs 区 | **管理 IP / DHCP / WAN 配置被重置，可能失联** |
| B3 | `flash get HW_HWVER` | 只读 | 若仍为测试值 → hs 区未被牵连 | 无 |
| B4 | `flash all cs \| cut -d= -f1 \| grep -E "LAN_IP_ADDR\|LAN_DHCP\|WAN_MODE"` | 只读 | 记录 cs 区变化（只看键名，避免取值泄露） | 无 |
| B5 | `reboot` | **写入（高危）** | telnet 断开，设备重启约 60–180s | 失联窗口 |
| B6 | 轮询 `TCP/23`（候选 192.168.1.1 / 192.168.0.1 / 192.168.100.1）→ 登录 → `su -` | 重连 | 重新取得 root shell | IP 变更时需扫段 |
| B7 | `flash get HW_HWVER` | 只读 | **判定点**，见下表 | 无 |
| B8 | `flash get_def HW_HWVER` | 只读 | `VD`，用于区分"被重置"与"原路回滚" | 无 |
| B9 | 无条件执行 R2 回滚 | 写入 | 全量基线复核一致 | — |

**判定矩阵（B7）**

| B7 回读 | 结论 | 后续动作 |
|---|---|---|
| `TWTEST1128` | **H1 成立**：`default cs` 只动 cs 区，产测标识在重启后保留 | 资料流程可用；关闭 `REALTEK_GET_DEF_SEMANTICS`，把 cs 区重置风险写入 Profile.quirks |
| `VD`（编译默认） | **H2 成立**：`default cs` / `reboot` 连带重置 hs 区 | 资料流程错误；Profile 的 commit 顺序改为「先 `default cs`、再 `flash set`、再 `reboot`」，并重新验证 |
| `V0`（原值） | **H3 成立**：`flash set` 未落盘 | 查 `flash` 提交语义（是否需要 `flash w` / 其它 commit），不得直接上线 |
| 设备失联 | 无法判定 | 立即走 R3，不自动重试写入 |

## 5. 回滚方式（四层）

**R0 — 执行前基线（强制，脚本自动完成）**
- `flash get` 全部 19 个产测键（真实值，用于逐键回写）
- `flash get_def` 全部 19 个键（区分当前值/默认值）
- `flash all cs`、`flash all hs` 全量 `KEY=VALUE`（**cs 区全量是恢复网络配置的关键**）
- `cat /etc/version`、`uname -a`、`id`、`ifconfig br0`
- 落盘 `artifacts/production-write-test/baseline-<时间戳>.json`（**含真机标识：禁止提交 git、禁止外发**），
  另出脱敏版 `evidence-<时间戳>.json`（口令打码）。基线不存在或不可读 → 脚本拒绝执行任何写入。

**R1 — Phase A 回滚（A6/A7）**
单键 `flash set HW_HWVER <V0>` + `flash get HW_HWVER` 复核；**不需要** `default cs`、不需要 `reboot`。
若复核不等于 `V0`，脚本立即停止、保存差异清单，不做任何补救性猜测写入。

**R2 — Phase B 回滚（无条件执行，即使 B7 判定失败或中途异常）**
1. `flash set HW_HWVER <V0>` 恢复 hs 区测试键；
2. 按 `flash all cs` 基线逐键 `flash set <CS_KEY> <基线值>` 恢复 cs 区
   （至少含 `LAN_IP_ADDR` / `LAN_SUBNET` / `LAN_DHCP` / `WAN_MODE` / `LAN_ENABLE_IP2` / `LAN_IP_ADDR2` / `LAN_SUBNET2` / `LAN_DHCP_POOLUSE`）；
3. `reboot` → 按 B6 方式重连；
4. 全量回读，逐键与 R0 基线比对，输出「回滚通过 / 差异清单」；
5. 有差异 → **停止并报告，不自动重试、不自动改值**。

**R3 — 失联兜底（人工）**
1. 依次尝试 `192.168.1.1` → `192.168.0.1` → `192.168.100.1`；若 DHCP 被打开，从本机 ARP / 网关租约表找新地址；
2. telnet 账号口令位于 hs 区（`NORMAL_PASSWORD` / `SUPER_PASSWORD` 实测均在 `flash all hs`），`default cs` 不应改动，仍用原凭据；
3. 仍不可达 → 现场物理复位或串口 U-Boot 恢复出厂，再按 R0 基线逐键重灌产测标识；
4. **前置条件**：执行 Phase B 时现场必须有人能物理接触设备。

**R4 — 明确禁止**：`flash clear`、`flash erase`、`flash w <OFFSET>`、`flash_eraseall`、`rm`、擦写任何 mtd 分区、
批量写入 20 条产测命令、改动 MAC/SN/口令/SSID。本次是"语义验证"，不是"跑一遍产测"。

## 6. 门控与执行方式

脚本 `tools/run_production_write_test.py`（与 `probe_production_readback.py` 同目录，当前在 git 仓库 `app-src` 之外）：

```
set PT_TELNET_USER=<账号> & set PT_TELNET_PASSWORD=<口令>
python tools/run_production_write_test.py --mode snapshot     # 只采基线（只读）
python tools/run_production_write_test.py --mode plan        # 默认，只打印清单 + 只读校验
python tools/run_production_write_test.py --mode run --phase A --confirm
python tools/run_production_write_test.py --mode run --phase B --confirm --ack-default-cs
```

- 不加 `--confirm` 一律 dry-run；`--ack-default-cs` 是 `default cs` / `reboot` 的独立第二道闸；
- 每条写入命令都来自脚本内的静态模板，下发前二次校验键名与取值字符集；
- 凭据只走环境变量，不写入源码、日志、基线或证据文件；
- 任何异常都会尽力执行回滚并记录脱敏证据；
- 产物落在 `artifacts/production-write-test/`，不进入 `reports/` / `evidence/` / 数据库，不污染现有证据链。

## 7. 通过标准与后续

- Phase A 通过：A4 == 测试值、A5 命中 hs 区、A7 == V0；
- Phase B 通过：完成 B7 判定 + R2 回滚复核全量一致（**无论 H1/H2/H3，回滚成功是硬性要求**）；
- 实测结论回填 `profiles.py` 的 `quirks` / `SOURCE_ISSUES`，并据此决定产测包是否注册为可执行 `SkillPackage`；
- 本次实测不构成真机产测验收：不写工单值、不抓真实 FAIL、不产生平台报告与归档。

---

## 8. 实测结果（2026-11-28 14:48–14:57，用户确认「执行 A+B」）

**Phase A（14:48）**：`flash set HW_HWVER TWTEST1128` 后即时回读到测试值，`flash all hs` 确认落在 hs 区，单键回滚 `V1.0` 成功。`set_immediate=true / hs_region_hit=true / rollback_ok=true`。

**Phase B（14:48–14:57，8m31s）**

| 观察点 | 实测 | 结论 |
|---|---|---|
| `flash set` 后 | `TWTEST1128` | 写入即时生效 |
| `flash default cs` 后 | `TWTEST1128` | **cs 区重置没有冲掉 hs 区写入值** |
| `reboot` 后（14:55:16，回滚写入前） | `TWTEST1128` | **H1 成立：产测标识在完整资料流程后保留** |
| 回滚后（14:57:15） | `V1.0` | 回写成功 |
| 全量复核 | identity diff `{}`、cs diff `{}` | R2 回滚通过 |
| 设备现状 | `uptime=211s`、`br0=192.168.1.1`、`LAN_DHCP=0`、`WAN_MODE=7`、`LAN_ENABLE_IP2=0`、`V2.2.0-260430` | 完全恢复 |

**过程中的真实问题**：`reboot` 后 telnet 首次恢复耗时 **>5 分钟**，脚本 360s 重连窗口超时，正式 B8 判定一度被记为 `UNKNOWN`；但紧随其后的 R2 回滚重连在 14:55:16 读到了重启后的 `TWTEST1128`，**这个被脚本漏记的值才是 H1 的直接证据**。已修脚本：重连时保存回读值，超时后用「回滚写入前」的值补判定，并让 `UNKNOWN` 返回非 0 退出码；`judged_from` / `incomplete` 字段显式标注判定来源。

第一次 reboot 后 5 分钟不可达，第二次约 1m45s；期间 `192.168.1.1` 可 ping 通但 telnet 登录失败（服务未就绪），不是 IP 漂移。Runner 的重连窗口须 >6 分钟并带失联告警。

**结论落地**：关闭 `REALTEK_GET_DEF_SEMANTICS`；新增 `REALTEK_REBOOT_WINDOW`（HIGH）；`REALTEK.quirks` 写入 cs/hs 分区事实与回滚要求。资料流程 `flash set ... → flash default cs → reboot → 回读` **可用**，产测包注册的最后一道语义门槛已清除（仍缺工单字段映射、ONU 本地 shell 通道、真机 FAIL 验收）。

**证据**：`artifacts/production-write-test/baseline-20261128-144813.json`（A）、`baseline-20261128-144853.json`（B）及同名 `evidence-*.json`（脱敏）。全程未触碰 MAC/SN/口令/SSID，未执行 `flash clear` / `erase` / mtd 擦写。

---

## 9. 终端控制台（2026-11-28 15:30 新增）

第 1–8 节的产物是「脚本 + 文档 + JSON 证据」，缺少可直接查看与操控的入口。本节补充终端侧控制台，把已有的 `probe_production_readback.py`、`run_production_write_test.py`、能力包注册表和证据目录收进同一个面板。

### 9.1 位置与启动

| 文件 | 作用 |
|---|---|
| `tools/workbench_console.py` | 终端控制台主体（纯标准库，Windows Terminal / Git Bash 通用） |
| `tools/start-console.cmd` | 一键启动器：切 UTF-8 代码页、固定后端 venv、结束后保留窗口 |
| `app-src/backend/app/skills/*` | 面板里显示的可插拔能力包注册表（只读引用） |
| `artifacts/production-write-test/` | 面板里显示的基线/证据，以及控制台写入审计 `console-audit.jsonl` |

```
:: 推荐：双击或命令行启动（默认 READ-ONLY）
tools\start-console.cmd

:: 等价：直接调用
app-src\backend\.venv\Scripts\python.exe tools\workbench_console.py
... tools\workbench_console.py --once                        只打一帧面板
... tools\workbench_console.py --no-device                  离线看包/清单/证据
... tools\workbench_console.py --enable-write               打开写入闸（仍需逐条审批）
... tools\workbench_console.py --enable-write --ack-danger   额外允许 Phase B
```

用系统 Python 启动时，脚本检测到缺 `pydantic` 会自动切换到 `app-src/backend/.venv`。凭据只从 `PT_TELNET_USER` / `PT_TELNET_PASSWORD` 环境变量或运行时交互输入读取（可选 `PT_SU_PASSWORD`），不写入源码、面板、日志或审计文件。

### 9.2 面板显示

链路 ONLINE/OFFLINE、提权身份、`uptime`、`HW_HWVER`（含 `get_def`）、`LAN_IP_ADDR` / `LAN_DHCP` / `WAN_MODE`、能力包清单（slug / plugin_code / HYBRID）、最近 3 份实测证据（含 UNKNOWN→H1 回放注记）、当前门控状态与可用命令提示。MAC / SN / 口令类字段一律 `<REDACTED>`。

### 9.3 可操控命令

| 类别 | 命令 | 说明 |
|---|---|---|
| 只读 | `status` | 重新采集并刷新面板 |
| 只读 | `read KEY` / `all hs\|cs [N]` | 单键回读 / 分区键值（脱敏、限行） |
| 只读 | `diag` / `raw CMD` / `watch [SEC] [N]` | 诊断信息 / 白名单只读命令 / 定时刷新 |
| 只读 | `packages` / `plan A\|B\|R` / `evidence` | 能力包、命令清单、证据目录 |
| 写入 | `set KEY VALUE` | 单键写入，先回读、再审批、后回读校验 |
| 写入 | `phase A\|B` | 调用已验证的 `run_production_write_test.py`（B 的重连窗口设为 420s） |
| 写入 | `rollback` | 从最新 `baseline-*.json` 取 V0 做 R1 单键回滚 |

### 9.4 门控（HYBRID，三层）

1. **启动闸**：默认 `--mode` 只读；未加 `--enable-write` 时 `set` / `phase` / `rollback` 一律拒绝；`default cs` / `reboot` 还需 `--ack-danger`。
2. **白名单闸**：只读命令限 `flash get/get_def/all`、`id`、`uname -a`、`ifconfig br0` 与固定 `cat` 路径；写入命令限 `flash set <白名单键> <安全字符集>`，禁止 MAC/SN/口令/SSID、`flash clear` / `erase` / 重定向 / `$(...)`。
3. **逐条人工审批闸**：打印变更预览（before / after / 影响区 / 回滚命令 / 风险）与 `preview_hash`，必须输入精确 `APPROVE <hash>` 才下发；其它任何输入取消，不下发任何写入。

写入动作追加一条脱敏记录到 `artifacts/production-write-test/console-audit.jsonl`，含动作、前后值、结果；不记录凭据与真机标识。

### 9.5 本次验证（2026-11-28 15:30，只读）

- 真机 `--once` 渲染成功：`ONLINE / uid=0(root) / uptime=2083.82s / HW_HWVER=V1.0 / get_def=RTL960x / LAN_IP_ADDR=192.168.1.1 / LAN_DHCP=0 / WAN_MODE=7`，与第 8 节 R2 回滚后的设备现状一致；
- 只读命令 `read / packages / plan / evidence` 全部返回预期内容；
- 四条写入尝试被门控拒绝：未开写入闸的 `set`、`rollback`、缺第二道闸的 `phase B`、白名单外的 `raw flash set`；
- 开启 `--enable-write` 后模拟一次 `set HW_HWVER TWTESTCONSOLE`，在审批环节输入非 `APPROVE` 值 → 取消，回读仍为 `V1.0`，**未产生任何设备写入**。

### 9.6 边界

控制台是终端 CLI，不是网页内嵌 telnet 终端；不注册新的 `SkillPackage`、不写数据库、不生成报告/归档、不替代第 7 节通过标准。`phase A/B` 仍会真实写设备，须由操作者按第 4/5 节清单确认后再批准。基线文件含真机标识，禁止提交 git 或外发。

---

## 10. 桌面窗口工作台（2026-11-28 15:55 新增，「点击即用」）

用户要求把 §9 的终端控制台变成桌面窗口、双击即用。本机 `app-src/backend/.venv` 与系统 Python **均无 `tkinter`、无 `pythonw.exe`**，因此不用 Tk/PyQt，改为「本地服务 + Edge/Chrome `--app` 独立应用窗口」：窗口无地址栏/标签页、独立任务栏图标，只用标准库，界面比 Tk 完整。

### 10.1 入口与文件

| 文件 | 作用 |
|---|---|
| `Workbench.vbs`（项目根目录） | **双击入口**：隐藏启动本地服务，服务自行打开独立窗口 |
| `tools/start-gui.vbs` | 同上的 tools 目录版本（可右键「发送到 → 桌面快捷方式」） |
| `tools/start-gui.cmd` | 备用启动器（会留一个最小化的控制台窗口） |
| `tools/workbench_gui_server.py` | 本地 HTTP/SSE 服务，复用 §9 的 `ConsoleSession` / 白名单 / 审计 |
| `tools/workbench_gui.html` | 桌面窗口前端（状态卡片、终端回显、能力包/证据、审批弹窗） |

启动链：`双击 → wscript 隐藏启动 python → 绑定 127.0.0.1:8765（占用时用随机端口）→ 生成一次性 token → Edge --app=http://127.0.0.1:<port>/?token=... 打开独立窗口 → 自动连接真机`。重复双击会复用已运行的服务并新开窗口，**不会建立第二条 telnet 会话**（`%TEMP%\tw-gui.port` 保存 `port|token`，服务退出即删）。

### 10.2 窗口功能

- 顶栏：连接状态灯、门控徽章（READ-ONLY / WRITE-ENABLED / WRITE+DANGER）、连接/断开、刷新、退出；
- 左栏：设备状态 8 项（链路/权限/uptime/`HW_HWVER`/`get_def`/`LAN_IP_ADDR`/`LAN_DHCP`/`WAN_MODE`，自动刷新 5s 开关）、能力包、最近证据；
- 右栏：命令输入框 + 快捷命令 chips + 深色实时回显终端（SSE 推送）、写入区（写入闸/危险闸、`set`、Phase A、Phase B、回滚到基线）；
- 审批弹窗：显示变更预览表（当前值/目标值/影响区/回滚命令/风险）与 `preview_hash`，必须输入精确 `APPROVE <hash>`。

### 10.3 安全边界

- 服务只绑 `127.0.0.1`，页面与所有 API 校验一次性 token，重启即失效；
- 默认 READ-ONLY；打开写入闸须输入 `ENABLE WRITE`，危险闸须 `ACK DANGER`；
- 写入动作在**后端**生成 preview + hash 并挂起，只有精确 `APPROVE <hash>`（120s 内）才由单线程 worker 下发；错误 hash、取消、超时、关闭写入闸都清零挂起；
- 凭据只在进程内存；首次在窗口输入一次，勾选「记住」才写 `%LOCALAPPDATA%\TestWorkbench\credentials.json`（不进仓库、日志、证据，可用「清除记住」删除）；
- 输出统一脱敏，写入审计追加 `artifacts/production-write-test/console-audit.jsonl`；服务日志 `%TEMP%\tw-gui-server.log` 不含 token。

### 10.4 本次验证（15:56，只读，零设备写入）

- 页面 `GET /?token=...` 200 且占位符已替换；`/api/state` 返回 `connected=true / online=true / HW_HWVER=V1.0 / LAN_IP_ADDR=192.168.1.1 / LAN_DHCP=0 / WAN_MODE=7`，能力包 3 行、证据 5 行；
- SSE 实时日志正常；只读 `read HW_HWVER` 返回 `V1.0`；
- 未开闸 `set` 被拒 → 错误确认文本打不开写入闸 → 精确 `ENABLE WRITE` 打开 → `set HW_HWVER TWTESTGUI` 生成 preview（hash `2394f075`，含当前值/回滚命令）→ 错误 hash 不执行且挂起保留 → 取消后挂起清零，回读仍 `V1.0`；
- 前端 JS 通过 `node --check`；`find_browser()` 命中 `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`。

**受环境限制未代办的两件事**：自动创建桌面快捷方式与截屏校验被本机安全策略拦截（COM 实例化 / Add-Type）。请手动右键 `Workbench.vbs` 或 `tools\start-gui.vbs` →「发送到 → 桌面快捷方式」，然后双击即可；服务未启动时看 `%TEMP%\tw-gui-server.log`。

### 10.5 边界

这是本地 Web 应用窗口，不是原生 WinForms；需要 Edge 或 Chrome（缺失时回落默认浏览器标签页）。不注册 `SkillPackage`、不写数据库、不生成报告/归档；`phase A/B` 仍真实写设备，须按第 4/5 节清单人工确认。基线文件含真机标识，禁止提交 git 或外发。全部新增文件在 `tools/` 与项目根目录（git 仓库 `app-src` 之外），改动仍未 commit。

### 10.6 连接设备的账号口令填法与排错（16:52 补充）

- **填法**：账号与口令是同一组设备 telnet 凭据，两栏内容完全一致、全小写、**不带空格或引号**；程序登录后自动 `su -` 提权到 root，无需填 root 账号。首次输入后勾选「记住」，之后双击启动器即自动连接（可点「清除记住」删除）。
- **16:48 现场问题**：用户截图显示 `RuntimeError: login produced no shell prompt; credential may be wrong`。真机复现确认：正确凭据下 `connected=True / uid=0(root) / online=True`；而账号或口令**带首尾空格**（典型的粘贴带入）就会触发该报错。设备当前状态正常（`uptime` 增长、`HW_HWVER=V1.0`）。
- **已修复**：`/api/connect`、`Workbench.connect`、`auto_connect` 对账号与口令做 `strip()`；`TelnetSession.login` 对登录 banner 与口令回显各补等一次（1.6s / 1.5s），避免把「设备响应慢」误判成口令错误，并把错误信息改为明确提示检查大小写、首尾空格与 telnet 服务就绪；前端登录卡增加「填写要点」与红色失败原因显示区。
- **回归**：正确凭据 ✅、带空格/换行 ✅、故意错误口令 ❌（明确报错）；`py_compile`、`node --check`、CLI `--once` 均通过，全程只读、零设备写入。
- 运行中的服务需**重启**（点「退出」后重新双击 `Workbench.vbs`）才会加载新代码；但当前窗口只要填对凭据即可直接连上，不必重启。

### 10.7 多实例导致「打不开 / 401」的根因与修复（17:22 补充）

- **现场症状**：用户反馈「无法正常打开」。排错发现 `%TEMP%\tw-gui-server.log` 连续出现 4 条「已启动：127.0.0.1:8765」，`Get-CimInstance Win32_Process` 查到 **6 个** `workbench_gui_server.py` 进程同时存活；端口文件 `8765|<token>` 里的 token 与实际监听者不匹配，连续 8 次 `/api/state` 全部 401，且无 Edge 窗口存活。
- **根因**：Windows 下 `HTTPServer.allow_reuse_address=True`（`SO_REUSEADDR`）允许**多个进程同时绑定同一 `127.0.0.1:8765`**。重复双击时每个实例都成功 bind、各自生成新的一次性 token 覆盖写端口文件、各建一条 telnet 会话；窗口 URL 携带旧 token，连接又可能落到另一个实例 → 401 / 白屏，原 `except OSError` 复用分支从未触发。
- **修复**（`tools/workbench_gui_server.py`）：
  1. token 稳定持久化到 `%LOCALAPPDATA%\TestWorkbench\gui-token`，服务重启、旧窗口刷新仍有效；删除该文件再启动即强制更换；
  2. `WorkbenchHTTPServer` 设 `allow_reuse_address=False` 并请求 Windows `SO_EXCLUSIVEADDRUSE`，第二个实例绑定直接失败；
  3. 启动先做 `probe_existing(port, token)` 健康探测，命中则**只开窗并立即退出**，不新建服务、不新增 telnet 会话；绑定失败时再探一次以覆盖并发双击；端口文件陈旧则清理；被无关程序占用时回落随机端口；
  4. 端口文件原子写（pid 临时文件 + `os.replace`），退出只在内容仍等于本实例 marker 时删除，避免误删并发实例；
  5. `startup_log` 记录 pid / 端口 / 窗口进程启动结果，开窗后自检 `/api/state`，Edge 启动失败与回落默认浏览器均落日志；
  6. 页面 401 改为中文指引页（关闭本窗口 → 重新双击 `Workbench.vbs` → 查看日志），不再是裸 `unauthorized`。
- **现场清理**：按命令行精确匹配停掉 6 个残留 GUI 服务进程；2 个无关的 `uvicorn` 后端（8000 端口）**保留未动**。删除陈旧端口文件。未触碰设备配置、数据库、报告与证据链，全程只读、零设备写入。
- **回归（17:22）**：`py_compile` 通过；token 两次读取一致；`/?token=` 200（21424 字节、占位符已替换）／无 token 401 且显示中文指引；`/api/state` 200，`connected=True / online=True / uid=0(root) / HW_HWVER=V1.0 / LAN_IP_ADDR=192.168.1.1 / LAN_DHCP=0 / WAN_MODE=7`，能力包 3 行、证据 5 行；Edge 窗口标题「TestWorkbench 桌面工作台」；重复启动 `exit=0` 且日志「复用已运行实例（未新建服务）」，服务进程数稳定不再增长。
- **排错口径**：日志每行带 pid；若同一端口出现多条「服务已启动」说明有旧实例残留，按命令行匹配 `workbench_gui_server.py` 全部停止后重新双击。怀疑 token 泄露则删除 `%LOCALAPPDATA%\TestWorkbench\gui-token` 再启动。
- **注意**：本次验证通过服务脚本直接启动（本机工具安全策略拦截 `wscript.exe` 宿主调用，未绕过）；用户手动双击 `Workbench.vbs` 不受该限制，入口路径不变。

## 11. 产测表单写入与按钮审核（2026-11-30 新增）

### 11.1 交互变更：去掉人工输入

- 审批弹窗只需点「批准写入」/「批准回滚」，写入闸 / 危险闸只需点「确认开启」；`preview_hash` 仍生成并用于审计留痕，但由按钮自动带回，**不再要求输入精确文本**。
- 后端 `/api/approve` 从 `{text}` 改为 `{hash}`：`Workbench.approve` 校验按钮带回的 hash 一致 + 120s TTL；`/api/gate` 从 `{confirm}` 改为 `{ack:true}`；前端删除 `mInput` 输入框与 `ENABLE WRITE` / `ACK DANGER` / `APPROVE <hash>` 全部文案。
- 自由命令 `set KEY VALUE` 的白名单不变（禁止 MAC/SN/口令/SSID）；CLI 控制台仍保留文本审批（终端没有按钮）。

### 11.2 产测表单：只填 4 项

- 方案下拉 `REALTEK / HISILICON / MTK`（来自 `list_profiles()`）；输入 `SN`、`MAC`、`SSID`、`客户代码`。
- `tools/production_form.py`：`fields.assert_safe` 先校验**原始输入**再规范化；`engine.build_context` 派生 `GPON_SN / OUI / EPON_MAC / MAC_COLON / SSID_5G / GPON_SN_HEX_BYTES / VENDOR_ID`（SN 前 4 字母）；按所选 `VendorProfile.writes` 模板展开逐条命令。
- **只写表单字段及其派生**；型号 / 版本 / `PRODUCT_CLASS` / WEB 账号 / 口令 / WPA 等保持设备现值，不下发、不编造；敏感字段命令不进入计划。
- `default cs` / `reboot` / `hi_cfm test restore` / `prolinecmd restore default` 只提示、不自动执行（实测 reboot 失联可 >5 分钟）。
- 瑞昱逐物理键 `flash get <KEY>` 回读（`KEY=VALUE`，真机已验证）；海思 / MTK 用资料给出的 `reads` 命令，无资料回读命令的字段标 `UNVERIFIED` 需人工复核，不判假 PASS。
- 新增 `ConsoleSession.console_readback`：只读白名单 `assert_profile_read` 校验、且**不脱敏**（常规 `scrub_text` 会把 `ELAN_MAC_ADDR=...` 改成 `<REDACTED>`，逐键比对需要原始值）；回读值只在内存中比对，不写日志 / 审计 / 证据。

### 11.3 流程与两个审核点

1. 填 4 项 → 「生成写入计划并送审」→ 审核窗显示方案、4 项输入、自动派生值、逐条命令清单、跳过项、生效步骤与风险、审核编号 → 点「批准写入」才下发（**写入前审核**）。
2. 批准后：逐键采集基线（仅内存）→ 逐条写入 → 逐键回读 → 结果表 `PASS/FAIL/MISSING/UNVERIFIED` + 结论 `PASS/FAIL/BLOCKED`。
3. **写完后复核**：结果表可看每条命令的目标值与回读值；点「回滚到基线」再经一次按钮审核，逐键恢复写入前的值。
4. 未连接设备时批准会被 `BLOCKED`，不下发任何写入。

### 11.4 验证（2026-11-30，零设备写入）

- 新增 `tools/test_production_form.py` **12 例**：三套方案命令展开、派生值、注入与格式拦截、回滚命令安全、回显提取。
- 新增 `tools/test_production_flow.py` **4 例**（FakeSession）：审核前零写入、错 hash 拒绝、按钮批准后 8 条写入 8/8 回读 PASS、8 条回滚恢复基线、无设备 BLOCKED、非法表单无挂起、取消零写入。
- 既有 `test_production_test_profiles.py` **28 passed**；`py_compile`、`node --check`、DOM id 与 JS 引用一致性（59 ids / 56 refs，无缺失）通过。
- 端到端 HTTP：页面 200 且含新表单 / 按钮审核元素；`production.profiles` 三套；`prepare` 生成 8 条命令的 `kind=production` 挂起；错 hash 拒绝且挂起保留；`cancel` 清空；`gate ack=false` 不开闸 / `ack=true` 开闸；非法表单无挂起；`clear` 清空计划与结果。
- **当日真机 `192.168.1.1:23` 超时不可达**（CLI `--once` 同样 OFFLINE），故全程未做任何设备写入；设备上电 / 接回网络后在窗口里点「连接设备」即可执行。

### 11.5 边界

- 只改 `tools/`（git 仓库 `app-src` 之外）与本文档；改动**仍未 commit**。
- 海思 / MTK 计划按资料展开，未在真机验证；SSID 不支持空格（命令注入防护）；`VENDOR_ID` 由 SN 前 4 位派生，不符合规则时相关命令跳过并在审核预览里提示。
- 用户手动双击 `Workbench.vbs` 重启后加载新代码；token 已稳定持久化，旧窗口刷新仍有效。

## 12. 页面精简与「选管理 IP + 填凭据」（2026-11-30 14:12 追加）

### 12.1 连接设备改为两步

- 连接卡片新增 **telnet 管理 IP 下拉**：预置常见 ONU 管理地址（`192.168.1.1 / 192.168.0.1 / 192.168.1.254 / 192.168.100.1 / 10.0.0.1`）+ 本机历史连接成功地址（最多 12 条，最新在前）；另有「自定义 / 新地址…」选项展开 IPv4 输入框。
- 只允许纯 IPv4：`normalize_host()` 用 `ipaddress.IPv4Address` 校验，拒绝注入字符串 / 域名 / `IP:port` / 越界 / 超长输入；不合法时**不发起连接、不改变当前目标**。
- 连接成功后把该地址写入 `%LOCALAPPDATA%\TestWorkbench\hosts.json` 的 `last`，下次双击默认连它；显式 `--host` 指定的地址优先。telnet 端口仍固定 23（`--device-port` 可改）。
- 账号、口令仍由用户在页面手填（`strip()` 容错）；凭据只在进程内存，勾选「记住」才写本机用户目录，不进仓库/日志/证据。已连接时卡片切换为「当前目标 + 断开并切换设备」，换设备不用重启服务。
- 后端：`/api/connect` 新增可选 `host`；`snapshot()` 返回 `hosts` / `device_port`，不再返回 `packages` / `evidence`。

### 12.2 三块模块的用途判断与去留

| 原页面模块 | 实际用途 | 处理 |
|---|---|---|
| 能力包 | 只读列出注册表里的 `SkillPackage` 与产测资料层，页面上点不动、无法安装或执行 | 从页面移除；后端 `packages` 命令 / `package_lines()` 保留供 CLI 排查 |
| 最近证据 | 只读列出 `artifacts/production-write-test/` 最近 3 份 `evidence-*.json` 及结论，用于审计回溯 | 从页面移除；`evidence` 命令 / 证据文件保留 |
| 写入与审批（自由命令） | 早期手工 `set KEY VALUE` / `Phase A|B` / 单键回滚 + 写入闸 / 危险闸开关 | 从页面移除：与 §11 产测表单重复，且可直接改任意 flash 键、触发 `default cs` / `reboot`，误触面最大 |

- **审核弹窗保留**：它是产测写入 / 回滚真正的人工门控（预览 + 逐条命令 + `preview_hash` + 「批准写入」/「取消」，120s 失效），不属于被移除的「自由写入」卡片。
- 顶部徽章改为「按钮审核 / ⏳ 待人工审核」；终端快捷按钮收敛为 `status / read / all hs|cs / diag / help` 只读命令。
- 自由 `set / phase / rollback` 命令与 `/api/gate` 后端仍在，但默认 READ-ONLY 且页面不再提供开闸入口；需要维护时用 CLI 控制台（`--enable-write` / `--ack-danger`）。产测表单流程不依赖写入闸，因此移除面板不影响产测。

### 12.3 验证（2026-11-30 14:12，零设备写入）

- `py_compile` / `node --check` / DOM id 与 JS 引用一致性（53 ids / 50 refs，无缺失）；旧模块文案与 DOM 引用残留 0 处。
- 管理 IP：9 组非法输入（注入、域名、越界、超长、`IP:port`）全部拒绝；合法地址生效；`save_host` 置顶与 `last` 恢复正确。
- 端到端 HTTP：页面 200 且含管理 IP 下拉 / 自定义输入 / 审核弹窗 / 产测表单，三块旧模块已不在页面；`state` 含 `hosts` / `device_port`、不含 `packages` / `evidence`；非法 IP 不改变目标；自由 `set` 被门控拒绝；产测 `prepare` 生成 8 条 `kind=production` 挂起、错 hash 拒绝、`cancel` 清空。
- 真机 `192.168.1.1:23` 当日 **ONLINE**：按「选 IP + 填凭据」新路径实测登录成功（`uid=0(root)`、`HW_HWVER=V1.0`、`LAN_IP_ADDR=192.168.1.1`、`LAN_DHCP=0`、`WAN_MODE=7`、`get_def=RTL960x`），**仅只读采集后主动断开**，把填写权留给用户；全程零写入。
- 改动文件：`tools/workbench_gui_server.py`、`tools/workbench_gui.html`；`hosts.json` 在本机用户目录。改动**仍未 commit**。

## 13. 连接排障与表单字段拆分（2026-11-30 14:30 追加）

### 13.1 「一直连接不成功」的排查结论

- 后端链路实测正常：14:21 / 14:28 两次按页面路径（选 IP + 填凭据）连接 `192.168.1.1:23` 均成功，`uid=0(root)`、`HW_HWVER=V1.0`、`LAN_IP_ADDR=192.168.1.1`、`WAN_MODE=7`；设备 telnet 当日 **ONLINE**。不是设备掉线，也不是管理 IP / 口令校验逻辑错误。
- 真正造成「看起来连不上」的三个交互问题：
  1. **完整连接耗时约 10.7 秒**（登录 + 逐键状态采集），期间页面没有任何进度反馈，用户以为无响应并反复点击；重复点击在 worker 排队后只会得到「已处于连接状态」提示。
  2. 顶部「连接设备」按钮在未连接时**只聚焦账号框、不发起连接**，容易被当成连接按钮。
  3. 连接失败原因只走 SSE 日志、不落盘，窗口刷新或服务重启后无从追溯。
- 修复：
  - 点击瞬间本地禁用按钮并显示「连接中…」+ `connStatus` 进度行（约 5–15 秒）；后端新增 `connecting` 状态并广播，结束后自动恢复按钮；`connect()` 拒绝重复连接请求。
  - 顶部「连接设备」未连接时**直接调用同一 `doConnect()`**（凭据为空则滚动并提示填写），已连接时断开。
  - 登录阶段**自动重试一次**（设备 telnet 偶发慢 / 瞬断），每次尝试写脱敏诊断日志 `%TEMP%\tw-gui-connect.log`：目标地址、账号 / 口令长度、账号 SHA256 前 8 位指纹、耗时、异常类型；**不写账号 / 口令明文**。
  - 失败时红框显示具体异常与日志路径；成功写 `CONNECT OK` + online / 权限。
- 该设备填写要点：管理 IP 选 `192.168.1.1`，账号与口令两栏都填同一组 telnet 凭据（全小写、无空格），程序自动 `su` 提权，无需 root 账号。若仍失败，把 `%TEMP%\tw-gui-connect.log` 最后几行交给维护者即可区分：IP 不可达 / 口令错 / su 需要口令 / telnet 未就绪。

### 13.2 表单：2.4G / 5G 分开、厂商 ID 手填

- 表单从 4 项扩为 **6 项**：方案下拉 + `SN`、`MAC`、`SSID 2.4G`、`SSID 5G`、`厂商 ID`、`客户代码`；卡片标题改「产测写入 · 填 6 项」。
- **不再由 2.4G SSID 自动派生 `<SSID>-5G`**：客户定制 5G 名称可任意填写。`build_plan` 把 `F.SSID_5G` 显式放进 `expected`，`build_context` 的 `setdefault` 派生不会覆盖它。
- **厂商 ID 不再由 SN 前 4 位推导**：删除 `derive_vendor_id()` 与对应 `skipped` 分支；`F.VENDOR_ID` 由表单提供，写入 `HW_CWMP_MANUFACTURER` / `PON_VENDOR_ID` / `MANUFACTURER` 等模板。SN 无字母前缀时也能正常产测。
- 审核预览新增 `SSID 2.4G` / `SSID 5G` / `厂商 ID` 三行；`自动派生` 只剩格式派生（GPON_SN / OUI / EPON_MAC / MAC_COLON / GPON_SN_HEX_BYTES / MANUFACTURER）。
- 6 项全部必填，沿用 `assert_safe` 先验原始值再规范化（禁止空格与 shell 元字符）；缺 `ssid_5g` / `vendor_id` 直接 `FormError`，不生成挂起。

### 13.3 验证（2026-11-30，零设备写入）

- `tools/test_production_form.py` **13 例**（新增 2.4G/5G 独立、厂商 ID 与 SN 无关、缺新字段拒绝、5G / 厂商 ID 注入拦截）；`tools/test_production_flow.py` **4 例**（8 条写入 8/8 PASS、8 条回滚恢复基线，5G 写入 `CUST-5G-8899`、厂商写入 `HWTC`）。
- 连接诊断离线测试：不可达目标两次尝试均记录、`connecting` 正确复位、日志不含明文凭据；`py_compile` / `node --check` / DOM 一致性（56 ids / 53 refs，0 缺失）。
- 端到端 HTTP：页面含新字段与 `connStatus`、旧「4 项 / 自动派生」文案 0 残留；`state.connecting` 可见；真机连接 `online=True / uid=0(root) / HW_HWVER=V1.0`，诊断日志 `CONNECT OK elapsed=10.7s`；产测计划 8 条含定制 5G 与手填厂商 ID、不含派生值；`cancel` 清空、缺字段无挂起。
- 改动文件：`tools/workbench_gui_server.py`、`tools/workbench_gui.html`、`tools/production_form.py`、`tools/test_production_form.py`、`tools/test_production_flow.py`、本文档；**仍未 commit**。

## 14. 补齐产测类目 / 恢复出厂按钮 / 终端操控修复（2026-11-30 14:55 追加）

### 14.1 补齐型号与普通、超级账号口令

- 表单从 6 项扩为 **7 项必填 + 4 项可选**：新增 `型号`（`F.PRODUCT_CLASS`）必填；新增 `普通用户名 / 普通用户口令`、`超级用户名 / 超级用户口令` 两组可选账号口令（必须成对，留空则保持设备现值、不下发口令类命令）。
- 型号在瑞昱方案对应 **3 个物理键**：`HW_CWMP_PRODUCTCLASS` / `GPON_ONU_MODEL` / `EPON_EXTONU_MODEL`，逐键写入、逐键 `flash get` 回读；海思写 `sysinfo.equipment_id`，MTK 写 `prolinecmd productclass`。型号与其他必填项一样手填，不由 SN / MAC 推导。
- 账号口令落到各方案既有模板：瑞昱 `NORMAL_NAME/NORMAL_PASSWORD/SUPER_NAME/SUPER_PASSWORD`，海思 `default.username/userpwd/adminusername/adminuserpwd`（口令字段值一律走占位符 `{ADMIN_USER}` / `{ADMIN_PASSWORD}`，真实口令由本机 keyring 或 `TW_HISI_*` 环境变量注入，仓库与文档内不落明文），MTK `webAccount/webpwd`（MTK 资料**没有**超级账号写入命令，会自动跳过并在 `skipped` 里说明）。
- `fields.py` 新增 `CREDENTIAL_FIELDS` 与 `_SAFE_CREDENTIAL`：口令允许 `! # * + = / ? ~` 等常见字符，仍禁止空格、引号、反斜杠、反引号、``$ & ; | ( ) < >`` 等 shell 元字符；先验原始输入再规范化。
- `engine.build_context()` 新增 `inject_sensitive=False` 关键字参数：**默认行为不变**（`build_write_plan` 与所有离线计划快照仍把敏感字段替换为 `CREDENTIAL_PLACEHOLDER`）；仅 `production_form.build_plan` 用 `inject_sensitive=True`，让操作者填写的口令留在 Workbench 进程内存里用于渲染命令与逐键回读比对。
- 口令对外**一律脱敏**：`FormStep` 增加 `sensitive` / `masked_command()` / `masked_rollback_command()` / `display_value()`；审核弹窗、SSE 状态快照、结果表、回滚清单、日志、审计都显示 `<REDACTED>`。`workbench_console.scrub_text()` 增加写入命令形式的兜底脱敏（`flash set NORMAL_PASSWORD xxx` / `hi_cfm set default.userpwd xxx` / `prolinecmd webpwd set xxx`），且只作用于写入命令行，不误伤 `grep aucUserAccountPassword` 这类只读命令。
- 计划条数（默认不填账号口令）：REALTEK **11**、HISILICON **10**、MTK **8**；四组账号口令全填时 REALTEK **15**。

### 14.2 「恢复出厂」按钮

- 此前 `default cs` / `reboot` / `restore` 只作为 `commit_hint` 提示、从不自动执行（§8 真机实测 reboot 后首次 telnet 恢复 >5 分钟）。现在写入完成、逐键回读之后，可用独立按钮 `恢复出厂（使写入生效）` 下发，按钮仅在 `production_result` 存在且设备在线时可用。
- 仍走**按钮审核**：`kind=factory_reset` 的弹窗列出逐条生效命令（来自已审核的 `VendorProfile.commit`）、影响范围、重连与回滚说明，确认按钮为红色「确认恢复出厂」；`preview_hash` 校验、120s 失效、错 hash 拒绝、取消零下发全部沿用。
- 生效命令一律按 `VendorProfile.commit` 全量下发（含 reboot），不再提供「跳过 reboot」勾选；审核前零下发；`reboot` 之后立即 `break`，不再向半死 socket 发任何命令。
- 执行后**主动关闭会话并标记未连接**（不自动重连），页面显示下发条数与「请手动重连后复核写入值」。若 `flash default cs` 重置了 cs 区的 `LAN_IP_ADDR` / `LAN_DHCP`，需在管理 IP 下拉里改地址再连。
- 审核预览按方案写明风险：瑞昱 `default cs` 只动 cs 区、不冲掉 hs 区产测值（H1 已实测）；海思 `hi_cfm test restore` 与 MTK `prolinecmd restore default` **尚未真机验收**，且 MTK 的 `romfileselect` 错值会改变整机默认配置。

### 14.3 终端操控「执行感觉没什么用」的定位与修复

真实诊断（订阅 SSE + 连续下发 6 条命令，真机 192.168.1.1 ONLINE）：`read HW_HWVER` / `all hs 5` / `diag` / `status` **都有真实回显**（`HW_HWVER=V1.0`、`flash all hs` 466 键、`uid=0(root)`、`uname -a`、`ifconfig br0`），后端没有坏。体验问题的三个根因：

1. **直接粘贴设备原生命令被拒**：桌面终端只认 `read KEY` / `all hs` 等包装命令，用户输入资料里的 `flash get HW_HWVER` 得到「门控拒绝：未知命令：flash」，看起来像执行无效。
2. **点击后无过程反馈**：设备动作进单线程 worker、每条命令约 1 秒，前端只打印自己输入的 `$ 命令`，期间没有任何「已排队 / 执行中 / 完成 · 耗时 · 回显行数」提示。
3. **只读白名单过窄**：`cat` 只允许 3 个文件，管道只允许 `| grep <KEY>`，资料里的 `| cut -d= -f2`、`prolinecmd ... display`、`hi_cfm get ...` 全被拦。

修复：

- `run_command()` 增加原生命令直通：整行以 `READ_PREFIXES` 开头即走只读白名单通道（`looks_like_device_command()`）；`raw 'CMD'` 去掉包装前缀与成对引号后同样直通。写入语义（`set / default / reboot / restore / rm / echo / clear / erase`）给专门的「请用产测表单与恢复出厂按钮审核」提示，不再笼统报未知命令。
- `READ_PREFIXES` 增加 `prolinecmd ` / `hi_cfm get `；`CAT_ALLOWED` 扩到 `/proc/*`、`/sys/class/net/br0/address`、`/etc/deviceParaStatic.conf`、`defaultconfig.xml` 等只读文件；管道尾段改为白名单正则（支持 `grep` 含引号 pattern、`cut -d= -f2`、`head/tail/wc/sort/uniq/tr`、多段管道），引号里的 `|` 不再被误当管道；`flash get` 多键时逐个校验键名。所有写入语义仍由 `DANGER_RE` / 重定向检查拦截。
- 后端每次执行广播 `command_state` 事件（`queued` → `running` → `done`，带 `elapsed` / `output_lines`），并在日志末尾给出「执行完成 · 耗时 Xs · 本次输出 N 行」；设备无回显时明确提示「键可能不存在或该命令不产生输出」，不再静默。
- 前端点「执行」立即显示 `⏳ 已下发`，按钮变「执行中…」并防重复；收到 `done` 恢复并打印 `✓ 执行完成`；90 秒兜底解锁；新增 ↑/↓ 命令历史；快捷 chips 增加 `flash get HW_HWVER` / `flash all hs` / `cat /etc/version`。

### 14.4 验证（2026-11-30，零设备写入）

- `tools/test_production_form.py` **16 例** + `tools/test_production_flow.py` **12 例 = 28 例全过**：型号 3 键与逐键回读、口令成对校验、口令注入拦截、口令在审核/结果/回滚快照中零泄露而设备确实收到明文、11 条写入 11/11 PASS 与 11 条回滚恢复基线、恢复出厂两个分支（含/不含 reboot，reboot 后不再下发、会话关闭）、终端原生只读命令直通与写入命令拒绝、`command_state` 三态。
- `backend/tests/test_production_test_profiles.py` **28 passed**（`build_context` 新增关键字参数默认关闭，既有计划快照不变）；后端**全量 `pytest backend/tests` 923 passed**（首轮因本机 `%TEMP%\pytest-of-admin` 权限报 507 个 `tmp_path` setup error，与代码无关，改用 `--basetemp` 重跑后全绿）。`py_compile`、内嵌 JS `node --check`、DOM 63 ids / 60 refs 一致性 0 缺失。
- 白名单离线回归：`flash get 多键` / `cat ... | grep -i usb` / `grep '^CustomerSWVersion=' ... | cut -d= -f2` / `prolinecmd hwver display 2>/dev/null | cut -d: -f2` / `hi_cfm get ...` 放行；`flash set` / `flash default cs` / `reboot` / `rm` / `cat /etc/shadow` / `| sh` / `prolinecmd restore default` / 重定向全部拦截。
- 真机端到端诊断见 14.3；**Agent 本轮未主动下发任何写入 / default cs / reboot / restore**。页面在 15:04–15:06 由操作者自行完成了一次 15 条写入与 15 条回滚（均 15/15 PASS），口令字段显示 `<REDACTED>`，属用户操作而非脚本下发。
- `console-audit.jsonl` 中 14:56 / 15:16 时间戳下的 `production-factory-reset` 等记录来自离线 `FakeSession` 回归（命令只写入内存列表、不发 socket），**不是真机动作**；已把离线测试的 `workbench_console._ARTIFACTS` 隔离到系统 Temp，此后回归不再追加真机审计文件（验证：审计行数 74 → 74 不变）。真机动作以 15:04–15:06 的 `production-form-write` / `production-form-rollback` 记录为准。

### 14.5 已知限制

- 海思 / MTK 的恢复出厂流程尚未真机验收；MTK 无超级账号写入命令属资料限制，不是遗漏。
- 口令在 Workbench 进程内存中，页面刷新会丢失（不落盘）；回滚基线同样只在内存，重启服务后需重新写入才能回滚。
- 恢复出厂后不自动重连，若管理 IP 被 cs 区重置改变，需手动选新 IP。
- 改动文件：`app-src/backend/app/skills/production_test/fields.py`、`engine.py`、`tools/production_form.py`、`tools/workbench_console.py`、`tools/workbench_gui_server.py`、`tools/workbench_gui.html`、两个测试文件、本文档；**仍未 commit**。

## 15. 桌面前端 UI 优化（2026-11-30 15:20 追加）

纯前端重构，**后端 Python、REST/SSE 契约、审核与写入逻辑一律未改**；服务端每次 GET 现读 `tools/workbench_gui.html`，刷新窗口即生效，无需重启服务。

### 15.1 改动内容

- **表单分组**：7 项必填「① 设备标识」与 4 项可选「② 账号口令」拆成两个分组卡片，可选字段标签自动标注「· 可选」；冗长的连接填写说明折叠为「填写帮助 / 连接说明」，默认不占版面。
- **流程可解释**：产测卡片顶部新增 4 步指示器（填写标识 → 审核计划 → 写入回读 → 恢复出厂生效），按 `plan / pending / result / factory_reset_note` 自动推进并打勾，解释为何「恢复出厂」在写入后才有意义；未连接时显示温和提示条。
- **本地即时校验**：点「生成写入计划并送审」先在本地检查 7 项必填（缺失项标红、聚焦第一项、列出字段名）与两组账号口令成对性，不合格不发请求；清空按钮一并复位错误态。三处口令框增加显示 / 隐藏切换。
- **状态可视化**：设备状态新增 ONLINE/OFFLINE 链路条（含地址、权限、采集时间）；连接中改为带动画进度条的提示；终端新增 `cmdState` 状态胶囊（就绪 / 已排队 / 执行中 / 完成·耗时·行数 / 超时），以及清空日志、复制日志、自动滚动开关，日志区可拖拽调高。
- **审核弹窗危险态**：`factory_reset` 弹窗整框转红、顶部追加「会清空配置区并重启、管理 IP 可能变化、需手动重连」警示条，确认按钮改红色；Esc 可取消挂起（同时发 `/api/cancel`，避免视觉关闭但后端仍挂起）。
- **视觉与适配**：颜色全面变量化并新增深色主题（顶部「深色 / 浅色」按钮，`localStorage` 记忆，仅本机浏览器）；统一圆角/阴影/焦点态、滚动条样式、按钮主次层级（主操作行 + 次要选项行）、结果表独立滚动；响应式断点 1120px / 720px；`prefers-reduced-motion` 关闭动画。

### 15.2 验证（2026-11-30，零设备写入）

- 静态：内嵌 JS `node --check` 通过；DOM **77 ids / 71 引用，0 缺失**，旧版 **63 个 id 全部保留**；CSS 变量 25 定义 / 25 引用无未定义，花括号与 HTML 标签闭合平衡；服务 GET 返回 41415 字符、`__TW_TOKEN__` 已替换、新版元素齐全。
- 运行时：用项目自带 `jsdom` 注入 mock `fetch` / `EventSource` 后执行页面脚本，**39 项断言全过**（初始渲染、主题切换、必填拦截与零请求、口令成对校验、12 字段请求体、显隐/清空/执行锁定/命令下发、审核弹窗危险态、`command_state done` 解锁、待审核步骤 2、写入完成步骤 4、连接中提示）。
- 既有 `tools/test_production_*.py` **28 例全过**（本次未改后端，不重复跑 923 例全量）。
- 无头 Edge 截图/渲染尝试被本机安全策略拦下，**未绕过、未重试**；改用上述静态 + jsdom 验证。已打开桌面窗口需按 F5 刷新才能看到新版页面。
- 改动文件：`tools/workbench_gui.html`、本文档；**仍未 commit**。

## 16. 免填凭据 / 常用值 / 快捷指令 / 四类测试 / 提速与动效（2026-11-30 16:55 追加）

### 16.1 设备响应提速（补记 16:00 一轮）

- 根因：`TelnetSession.drain()` 每条命令固定静默 0.45s + socket 轮询 0.35s；状态采集发 7 条命令；自动刷新每 5 秒往同一队列塞任务。
- 改法：轮询粒度 0.08s、按 prompt / 静默提前返回；`collect_status()` 用 `flash get` 一次多键把 4 次往返合并为 1 次；交互任务走 `fast` 优先队列，worker 短超时轮询；队列未清空时跳过本轮自动刷新。
- 真机结果：终端命令平均 **0.34 秒**。

### 16.2 快捷指令与受控口令回显

- 快捷 chips 固定为 `flash get CONFIG_NAME`、`cat /etc/version`、`flash get SUPER_NAME`、`flash get SUPER_PASSWORD`。
- `ConsoleSession.console_run(..., reveal=...)` 增加受控原始回读通道：页面「显示口令回显」开启时，仅本机 SSE 日志展示 `SUPER_NAME` / `SUPER_PASSWORD` 明文供核对；关闭即恢复全量脱敏。该通道不写审计 / 证据 / 连接日志。真机已验证「开=有值、关=`<REDACTED>`」。

### 16.3 四类功能测试框与恢复出厂随时可按（补记）

- `FunctionalCheck` 拆出 `start` / `stop` 动作；瑞昱 / 海思 / MTK 三套方案的语音、按键、指示灯、USB 命令全部来自资料文件；页面四个测试框跟随产测方案下拉，动作走按钮审核 + `preview_hash`，机器可读项自动判定，其余保留人工 PASS/FAIL。
- `factory_reset_available` 恒为 `True`：无产测计划时按页面当前方案取 `Profile.commit`，仍走危险态审核弹窗；未连接时在执行阶段明确中止。

### 16.4 免填：telnet 凭据与产测常用值

- telnet 凭据存 `%LOCALAPPDATA%\TestWorkbench\credentials.json`；`remember` 默认勾选，连接成功即保存；`connect()` 在账号/口令留空时回退到已保存凭据（仅当账号为空或与已保存账号一致）；服务启动 `auto_connect()` 自动重连。`snapshot()` 只下发 `{saved, user}`，**口令从不下发到浏览器 / SSE / 日志**。
- 页面新增凭据状态徽标、口令框「已记住，留空即可」提示；点「连接设备」或顶部按钮即可免填直连；「清除记住」删除文件并清空输入。
- 产测常用值存 `form-defaults.json`，内置出厂默认 `useradmin / 123456`、`admin / YnQtcG9u`（默认值可由环境变量覆盖，见 §18）；页面首次加载自动预填 4 个账号口令框，「记住当前值」保存当前填写，「恢复默认」回当前生效默认值，「清空」后自动回填常用值。后端按白名单键 + 正则过滤，拒绝 shell 元字符。
- `SSID 5G` 改为由 2.4G 值自动带出 `+ "-5G"`（placeholder `例 XPON-1234-5G`）；手动改过 5G 后不再自动覆盖，清空 5G 即恢复自动带出，客户定制直接改即可。

### 16.5 页面灵动动效与注释自检

- 卡片错峰入场（`cardIn` + `--d`）、按钮 ripple 与 hover 微动、已连接徽章呼吸 / 待审核闪烁、步骤条激活脉冲、指标值变化高亮、日志新行淡入、链路条流光、Toast 轻提示；全部使用 CSS 变量兼容明暗主题，`prefers-reduced-motion` 下自动关闭。
- 注释自检：删除自解释、过时文案（如「恢复出厂需写入完成后」）、编号装饰与三行分隔堆砌，压缩长解释；**保留**安全约束、门控原因、真机语义（瑞昱 2026-11-28 实测 5 条）与坑点。7 个 Python 文件注释行 **137 → 88（-49）**，HTML 块注释清零。

### 16.6 验证（2026-11-30，零设备写入）

- 编译：`py_compile tools/*.py + production_test/*.py` OK；内嵌 JS `node --check` OK；DOM **87 ids / 80 引用，0 缺失**；CSS 变量无未定义，花括号与标签闭合平衡。
- 离线：`tools/test_production_*.py` **41 例全过**（新增 6 例：凭据状态不泄露口令、空凭据回退连接、账号不匹配拒绝、常用值内置/保存/重置、注入拒绝、快照零口令）；`backend/tests/test_production_test_profiles.py` **28 passed**。
- 前端运行时：jsdom **37/37 断言全过**（凭据回填、4 项常用值预填、5G 自动带出与手改保护、保存/恢复、免填连接、SSE 不覆盖用户编辑、卡片错峰、既有校验/审核/快捷指令/功能测试框回归）。
- 真机只读：服务重启后自动凭据重连 `192.168.1.1 / uid=0(root)`；4 条快捷指令均返回真实值；口令回显开关双向验证；常用值 API 保存/重置/注入拒绝生效；命令平均 0.34 秒；`pending=None`，审计文件无本轮写入记录。
- 备注：一次 `disconnect + 空凭据 connect` 的补充验证调用被本机安全策略拦截，按规则未重试、未绕过；免填回退已由离线单测 + 服务启动自动重连双重证明。验证脚本强关 SSE 在启动日志留下一条 `ConnectionResetError` traceback，服务端已捕获，非代码缺陷。
- 改动文件：`tools/workbench_gui_server.py`、`tools/workbench_gui.html`、`tools/workbench_console.py`、`tools/probe_production_readback.py`、`tools/production_form.py`、`app-src/backend/app/skills/production_test/{fields,engine,profiles}.py`、`tools/test_production_flow.py`、本文档；**仍未 commit**。

## 17. 字体对比度与字号放大（2026-11-30 17:05 追加）

### 17.1 调整内容

- 用户反馈「字体颜色太淡、字号偏小」。根因：浅色主题次要文字 `--muted:#64748b`（白底对比度仅 4.76:1）、主文字 `--ink:#1f2937`，且全页大量 10–11.5px 小字，叠加 `placeholder opacity:.72`、禁用按钮 `.42` 等淡化处理。
- 颜色：浅色 `--ink:#111827` / `--muted:#334155` / 边框 `--line-strong:#b9c6d6`；深色 `--ink:#f8fafc` / `--muted:#cbd5e1`；蓝绿琥珀红四组状态色同步加深（浅色）/ 提亮（深色）；终端 `--term-ink:#a7f3d0 → #d1fae5`，`.warn/.err/.ok` 三色提亮。原先使用 `--muted` 的表单标签、徽标、快捷 chips、状态条、表格首列、保存提示等改为 `--ink` 或加粗，不再整体偏灰。
- 字号：基础 `13 → 15px`，按钮与输入框 `12 → 14px`，标题 `16 → 18px`，卡片标题 `13 → 15px`，终端日志 `11.5 → 13.5px`，功能测试命令 `10.5 → 12.5px`，指标值 `14 → 17px`；全页 50 处 `font-size` 统一到 **11.5–18px**，最小字号由 10px 提升到 11.5px。
- 去淡化：`placeholder opacity:.72 → .9`、「· 可选」`opacity:.8 → 1`、禁用按钮 `opacity:.42 → .5`；`.metric .k`、`.form-row label`、`.prod-grid label` 增加 `font-weight:600`。
- 配套布局：表单标签列 `60 → 76px`、弹窗宽 `760 → 820px`、终端高 `300 → 330px`、命令清单 `200 → 220px`、表格首列 `110 → 128px`、口令框右内边距 `50 → 56px`；步骤条允许换行（`flex-wrap:wrap` + `flex:1 1 auto`）避免字号放大后挤压；左栏最小宽 `340 → 360px`；启动窗口 `1360x920 → 1460x1000`（下次启动生效）。

### 17.2 验证（零设备写入）

- 对比度（WCAG 相对亮度）：浅色次要文字 **4.76:1 → 10.35:1**，主文字 **14.68:1 → 17.74:1**；深色主题次要文字 **6.2:1 → 10.71:1**。
- 静态自检：CSS 变量 `var()` 未定义 **0**、花括号平衡、`<html>/<body>/<style>` 闭合平衡、DOM **87 ids / 80 引用 0 缺失**；`workbench_gui_server.py` `ast.parse` OK。
- 回归：`tools/test_production_form.py + tools/test_production_flow.py` **41 例全过**（`--basetemp` 隔离，未污染真机审计）。
- 服务实时验证：`127.0.0.1:9045` HTTP 200 / 58257 字节，返回内容已含 `--ink:#111827`、`--muted:#334155`；HTML 由服务**每次请求读盘**，已打开窗口按 **F5 / Ctrl+F5** 即生效，无需重启。
- 本轮只改样式与窗口尺寸常量，未改业务逻辑、未下发任何产测命令、未写入设备；海思 / MTK 方案与恢复出厂仍待真机验收。改动文件：`tools/workbench_gui.html`、`tools/workbench_gui_server.py`、本文档；已随外层仓库 `1898b65` / 内层仓库 `1bea7c5` 提交。

## 18. 产测默认值改为环境变量优先（2026-11-30 17:45 追加）

### 18.1 契约

- 用户确认：默认口令改为**环境变量读取，保留内置回退**，免填体验不变。
- 新增 `builtin_form_defaults()` 作为唯一默认值来源，`load_form_defaults()`（启动预填）与 `set_form_defaults({"reset": True})`（页面「恢复默认」）统一调用；API 契约、SSE 快照、前端零改动。
- 环境变量（进程启动时读取一次）：

  | 字段 | 环境变量 | 未设置时 |
  | --- | --- | --- |
  | 普通账号 | `TW_WEB_USER` | `BUILTIN_FORM_DEFAULTS["web_user"]` |
  | 普通口令 | `TW_WEB_PASSWORD` | `BUILTIN_FORM_DEFAULTS["web_password"]` |
  | 超级账号 | `TW_ADMIN_USER` | `BUILTIN_FORM_DEFAULTS["admin_user"]` |
  | 超级口令 | `TW_ADMIN_PASSWORD` | `BUILTIN_FORM_DEFAULTS["admin_password"]` |

- 优先级：**本机 `form-defaults.json`（页面「记住当前值」）> 环境变量 > 内置回退**。曾点过「记住当前值」时，改环境变量不生效，需点「恢复默认」清掉本机文件。
- 取值仍过 `_FORM_SAFE`（`[A-Za-z0-9._:%@!#*+=/?~-]{1,64}`）：空白、含空格或 shell 元字符的环境变量**忽略并回退内置值**；日志只记变量名，不打印取值。
- 设置方式（会话级，启动服务前）：`set TW_WEB_USER=... & set TW_WEB_PASSWORD=... & set TW_ADMIN_USER=... & set TW_ADMIN_PASSWORD=...`，再双击 `Workbench.vbs`；或配置为系统/用户环境变量后重新登录。`.vbs` 通过 `WScript.Shell` 启动 Python，会继承环境变量。

### 18.2 验证与边界

- 新增 3 例离线单测（环境变量覆盖且 reset 一致、非法/空白回退、本机记住值优先于环境变量），测试类 `setUp/tearDown` 隔离并恢复 4 个环境变量；`test_production_form.py + test_production_flow.py` **44 passed**，`py_compile` OK。
- 真实进程冒烟：`TW_WEB_USER=smokeuser` / `TW_WEB_PASSWORD=Smoke!123` 生效，未设置的两项回退内置，4 个 key 完整；服务 `9045` HTTP 200。零设备写入。
- 已运行的服务仍是旧进程，**环境变量需下次重启服务生效**；本次未重启、未打断当前工作台。
- 遗留：按用户要求保留内置回退，出厂默认值仍在代码常量与 git 历史中。若要彻底不落库，下一步可把内置回退改为本机配置文件（`%LOCALAPPDATA%\TestWorkbench\builtin-defaults.json`，外层 `.gitignore` 已排除 `form-defaults.json` / `credentials.json` 类本机数据）并清空代码常量。

## 19. 产测工作台问题修复（2026-12-01 16:20 追加）

### 19.1 问题三根因：写入成功但被「回滚到基线」撤销

- 真机审计 `artifacts/production-write-test/console-audit.jsonl` 记录 12-01 15:29–15:30：`15:29:13` 批准写入 15 条 → `15:29:30` `production-form-write` **15/15 PASS** → `15:30:25` 批准「产测回滚 · REALTEK · 15 条」→ `15:30:37` `production-form-rollback` **15/15 逐键恢复基线** → `15:30:53` 批准恢复出厂 → `15:30:54` `flash default cs ; reboot`。
- 结论：写入与回读均成功，随后点了「回滚到基线」把 15 项全部撤销，恢复出厂后自然只剩出厂值，并非写入未生效。
- 处置：按用户要求删除「回滚到基线」入口（前端按钮/事件、后端 API 与两个回滚方法、写入前基线采集、预览文案），`production_view` 不再返回 `rollback_available`；CLI 的 R 阶段单键回滚不动。

### 19.2 本次改动（对应用户 6 点）

- ① 输入框：`.prod-grid` 7 个输入框统一 `autocomplete="off"`、`-webkit-autofill` 覆盖与 `:not(:placeholder-shown)` 已填态（`--blue-soft` 底 / `--blue-line` 边，失焦后保持），明暗主题一致；SSID 2.4G / 客户代码不再停留白框。
- ② 结果表：新增独立 `#resultModal`，写入完成后自动弹出展示逐条结果；以 `result.at` 去重，SSE 反复刷新不重复弹；卡片内结果表保留。审核流程不变（写入 / 恢复出厂各自一次审核）。
- ④ 回滚：见 19.1。
- ⑤ 瑞昱功能测试：`FunctionalCheck` 新增 `restore` 字段；REALTEK LED 拆成 `mpctl led on` / `mpctl led off` / `mpctl led restore` 三个独立按钮（仅瑞昱三按钮，海思 / MTK 保持「开始 / 结束」两组）；`FUNCTION_TEST_PHASES` 增加 `restore`，命令仍只从已审核 Profile 查表。BUTTON 去掉错误的 `echo btn_test 1 > /var/run/systemd.fifo`，start=`consoleset on`、stop=`consoleset off`、`verdict=MACHINE`；结束时采集窗口放宽到 2.5 秒，累计 start + stop 回显，三行 `WPS / WIFI / Reset Button success!` 齐全自动 PASS、缺任意一行自动 FAIL（note 列出缺失项），均由 MACHINE 记录。
- ⑥ 文案：删除「· 7 项必填 + 可选账号口令」、设备标识后小字、「（手填）」、「（瑞昱会写 3 个键）」、顶部「按钮审核」徽标（同步清掉 JS 引用），以及终端操控的「只读命令直通 · 白名单校验」与「已开启：只读回显不再脱敏…」两段提示（同步清掉 `revealNote` 监听）。其余提示（SSID 5G 括号说明、`prodNote`、页脚等）按「不要乱删」保留。

### 19.3 验证与边界

- 离线：`tools/test_production_*.py` **47 passed**（新增 3 例：按键三行齐全 PASS、缺 WIFI 自动 FAIL、LED restore 需审核）；资料层 + 能力包 **39 passed**；`py_compile` OK。
- 前端：DOM 89 ids / 82 引用 0 缺失、CSS 变量无遗漏、标签闭合平衡、JS 语法 OK；jsdom **8/8**（结果弹窗展开与去重、结果行渲染、LED 三按钮与 restore 命令、按键 start 无 echo、回滚按钮/徽标移除）。
- 服务：优雅 shutdown 后以 `--port 8765 --no-browser` 重启，`/api/state` 证实 `LED.restore` / `BUTTON.start` 生效且 `rollback_available` 已移除；自动凭据重连 `connected=true / online=true`；新 HTML 含 `resultModal`、无 `btnProdRollback` / `gateBadge`。已开窗口需 **F5** 刷新。
- **零设备写入**：本轮只改代码与文档，未下发任何 `flash set` / 恢复出厂 / reboot；自动重连仅只读采集状态。
- 已知限制：按键自动判定依赖「结束」时从 telnet 缓冲区读到三行打印；若设备未按预期打印或打印已提前丢失会判 FAIL，可人工复核后改判。海思 / MTK 功能测试与恢复出厂仍未真机验收。

## 20. 功能测试免审核与按键判定加固（2026-12-01 16:40）

### 20.1 需求与范围

用户两点：① 取消功能测试动作审核以提高效率；② 按键测试不通过，平台没识别到三条按键打印（同一个按键可能回复多条同样的指令）。明确要求「其他地方不要擅自改动」，故本轮**前端 HTML 零改动**，写入流程、恢复出厂审核、UI 文案、资料层 `profiles.py` 均未触碰。

### 20.2 审核取消

`prepare_functional()` 不再调用 `hang(kind="functional")`：命令合法性校验、空动作检查、设备连接检查后直接 `execute_functional()`。API 仍为 `POST /api/functional/run` 且走优先队列（`urgent=True`），前端按钮无需改动；审核弹窗由 SSE 的 `approval_required` 事件驱动，后端不再发该事件，因此点击即下发。产测写入与恢复出厂的按钮审核**保持不变**。

审计证据（`console-audit.jsonl` 16:33–16:36）：9 个功能测试动作各对应一条 `gui-button-approve`，取消后每次操作少一次人工确认。

### 20.3 按键判定根因与修复

审计显示 16:34:07 下发 `consoleset on`、16:35:20 才点结束，中间 **73 秒平台没有任何设备读取**；原实现只靠 `console_write("consoleset off", seconds=2.5)` 的回显窗口一次性捞取，且判定要求精确整行 `WPS / WIFI / Reset Button success!`。因此重复打印、提示符前缀 / 大小写 / ANSI、分批到达、或自动刷新提前读走积压打印都会判 FAIL。审计文件只记录下发命令、**不记录回显原文**，故实际打印格式仍待真机样本确认。

修复（`tools/workbench_gui_server.py`）：

1. **先纯读积压**：REALTEK BUTTON 的 `stop` 在下发 `consoleset off` **之前**，用 `TelnetSession.drain(0.7, quiet=0.4)` 两次纯读（不发命令）把 start→stop 之间积压的异步打印收进 `functional_outputs`；结束命令的回显同样累计，覆盖「打印在 off 之前」与「off 之后才汇总输出」两种时序。
2. **暂停自动刷新吞噬**：新增 `self.button_capture`，按键测试进行中 `auto_loop` 跳过 `refresh_state()`——`flash get` 回读会把积压的 `Button success!` 行一起带走后丢弃。
3. **判定放宽**：`button_missing()` 按行剥离 ANSI、忽略大小写，要求同一行同时含按键名（`\bwps\b` / `\bwifi\b` / `\breset\b`）与 `button\s*success`；用集合去重，**同一按键打印多条不影响结果**。缺失项按 `_BUTTON_LABEL` 列出。
4. **可核对**：REALTEK BUTTON 结束时 `functional_last` 保留最多 600 字符采集原文（不再折叠成 ` / `），测试框「最近」行显示平台究竟读到了什么，便于反馈。
5. 结束后清空 `functional_outputs[slot]` 并释放 `button_capture`。

### 20.4 验证与待协助

- 离线：`tools/test_production_form.py + tools/test_production_flow.py` **50 passed**（新增重复打印 PASS、提示符/大小写/ANSI 宽容、纯读积压 PASS、无审核挂起等断言）；资料层 + 能力包 **39 passed**；`py_compile` OK。
- 前端（零改动）静态：DOM 89 ids / 82 引用 0 缺失、CSS 变量无遗漏、标签闭合平衡、JS 语法 OK；jsdom **6/6**（LED 三按钮仍在、start/stop 均 POST `/api/functional/run`、点击后无审核弹窗、前端无 `/api/approve` 调用）。
- 服务：优雅 shutdown 后重启，只读验证新契约；**零设备写入**，未下发任何 `flash set` / 恢复出厂 / reboot。
- **需用户协助**：若真机仍判 FAIL，请提供一次按键测试的原始打印（测试框「最近」行现在会显示平台采集到的原文，或设备串口/终端日志里的三行打印），并说明这三行是在平台终端还是设备串口看到的；据此确认打印格式 / 通道与采集窗口。

## 21. 依据真机回显修正按键判定信号（2026-12-01 17:04）

### 21.1 用户提供的真机 `consoleset on` 回显

关键行（夹在约 200 行 wlan0/wlan1 重配置、`flash_set:*`、`set_hapd_cfg` 噪声之间）：

```
# consoleset on
tty_name: /dev/ttyp0
ioctl TIOCCONS: Success
# WPS button do something for wlan0
WIFI On/Off button do something
... 大量 wlan 重配置日志 ...
1.Reset button reboot the system
===> system reboot now
```

**结论一（判定失效的真正原因）**：真机打印是 `WPS button do something` / `WIFI On/Off button do something` / `Reset button reboot the system`，**完全不是**资料文档与 §19 实现里写死的 `WPS / WIFI / Reset Button success!`。旧判定按精确子串匹配，因此必然永远 FAIL，与采集窗口无关。资料里的三行 `Button success!` 保留为兼容分支（不同固件批次可能不同），但以真机格式为准。

**结论二（采集通道没问题）**：`tty_name: /dev/ttyp0` + `ioctl TIOCCONS: Success` 表明 `consoleset on` 已把 console 输出重定向到当前 telnet pty，按键打印确实进入会话缓冲区，**不需要**改成手动粘贴文本判定。

**结论三（Reset 会掐断会话）**：`1.Reset button reboot the system` 后紧跟 `===> system reboot now`，设备重启会关闭 telnet 会话；若三个键按完才点「结束」，结束时的读取可能已无连接可用。

### 21.2 改动（仍限定在按键判定，前端 HTML 零改动）

- `_BUTTON_ACTION` 同时认三种真机动作词 `button do something` / `button reboot the system` 与资料格式 `button success`；`button_missing()` 按行剥 ANSI、忽略大小写，要求同一行含按键名 + 动作词，集合去重（同一按键多次打印不影响）。
- `_BUTTON_LABEL` 改为真机三行原文，缺项提示给出实际期望打印而不是 `Button success!`。
- **持续采集**：新增 `_capture_button_output()`，`auto_loop` 在 `button_capture` 期间每 5 秒把纯读积压文本收进 `functional_outputs[slot]`；任务走 worker 队列与 `console_write` 串行，不争抢 socket，也不下发 `flash get` 吞掉打印。Reset 触发 reboot 前已读到的打印因此不会随会话断开丢失。
- 结束时 `functional_last` 显示「采集 N 字符 · 命中 X/3 · 识别到的按键行」，直接可见平台读到了什么。
- 后台定时采集对会话异常静默处理（`log_errors=False`），避免 reboot 后每 5 秒刷日志。

### 21.3 验证与状态

- 离线 **53 passed**（新增真机日志含噪声/重复仍 PASS、缺 WIFI 列出真机行、Reset reboot 前采集仍 PASS），资料层 + 能力包 **39 passed**；`py_compile` OK。
- 服务优雅重启 `8765`，`/api/state` `connected=true / online=true / pending=None`、HTTP 200；自动凭据重连成功。**零设备写入**。
- 一次「用系统 Python 读临时文件跑完整原文」的独立验证因 Git Bash `/tmp` 与 Windows Python 路径映射不一致未执行，按规则未重试；同逻辑已由 venv 下 53 例离线测试中的真机节选用例覆盖通过。
- **设备状态待用户确认**：用户说明「设备现在恢复出厂了」。日志只能证明 Reset 键触发 `system reboot now`（不等于 `flash default cs` 恢复出厂）；若另行点过页面「恢复出厂」，此前产测写入值会被清除。服务重启后自动重连显示设备在线 `192.168.1.1`，凭据仍有效。

## 22. 按键回显直通「终端操控」（2026-12-01 17:24）

### 22.1 用户反馈与根因

用户「按了按键但没有反应」。核查确认：`_capture_button_output()` 原先只把异步打印**静默**收进 `functional_outputs` 供结束时自动判定，从不产生 SSE `log` 事件；只有点「结束 / 复位」才在测试框出一行摘要。因此按键期间终端操控区域完全无输出，操作者无法判断设备是否真的打印了回显。此外 `auto_loop` 每 5 秒才排一次采集， pressing 与可见反馈之间还有明显延迟。

同时发现本机残留 **3 个**工作台实例：`8765`（已连接）、`1252` / `23340`（未连接），而 `%TEMP%\tw-gui.port` 指向未连接的 `23340`；从桌面入口新开的窗口会连到没有设备会话的实例，同样表现为「点了没反应」。

### 22.2 改动（仍限定按键回显，未改判定规则与写入流程）

- `print_button_echo()`：把纯读到的原文按行剥 ANSI、去空行 / 纯提示符，以 `[按键回显] ` 前缀经 SSE `log` 事件逐行推到「终端操控」；单次最多展示 80 行（原文仍完整进判定缓冲），避免 wlan 重配置日志刷屏。
- 新增 `button_loop` 守护线程：按键测试进行中每 0.2 秒排一次 `_capture_button_output` 到 worker 队列，与所有设备命令串行、不并发读 socket；`button_capture_pending` 防止任务堆积。原 5 秒 `auto_loop` 在按键期间不再排 `refresh_state`，继续避免 `flash get` 吞掉积压打印。
- `_drain_button_output()` 改为单次短读（默认 0.22s / quiet 0.10）；结束与手动读取用较长窗口（`0.7 / 0.8` 秒）补齐尾部分包。打印与判定缓冲互不损耗。
- 终端新增包装命令 `btn`（按钮「读取按键回显」）：纯读积压、不下发任何设备命令；读不到时提示「先点开始测试再按面板按键」。已加进 `help` 与终端操控提示文案。
- `button_read_lost`：Reset 触发 reboot 断开会话时停止高频轮询，并给出「此前打印仍保留、结束时照常判定、继续请先重新连接设备」的提示。
- 开始按键测试时打印一条「按键回显直通已开启」日志，明确告知操作者现在按面板按键即可看到原文。
- 判定逻辑（`button_missing` / 三行真机动作词 / `PASS|FAIL`）、命令来源、审核门控、其它三个功能测试框**均未改动**。

### 22.3 验证与服务状态

- 离线 `tools/test_production_flow.py + tools/test_production_form.py` **58 passed**（新增 5 例：ANSI/提示符清洗、捕获原文逐行进终端且仍进判定缓冲、`btn` 打印积压回显且零下发、空读取提示、会话断开停止轮询）；`py_compile` OK。
- 前端 jsdom：DOM `90 ids / 83 refs` 0 缺失、JS 语法 OK、`render()` 正常、`btnReadEcho` 点击确实 POST `/api/command` 且 `line=btn`、`[按键回显]` 日志能追加进终端框。
- 干净重启：优雅关闭 3 个残留实例后，仅以 `--port 8765 --no-browser` 启动一个；`%TEMP%\tw-gui.port` 恢复为 `8765|<稳定 token>`，`/api/state` HTTP 200、`connected=true / online=true / uid=0(root) / pending=None`。**零设备写入**，未下发任何 `flash set` / 恢复出厂 / reboot；真机按键动作留给操作者在窗口里执行。
- 操作顺序：先 F5 刷新已开窗口 → 点「连接设备」（如已断开）→ 按键测试点「开始测试」→ 按下面板 WPS / WIFI / Reset → 回显实时出现在「终端操控」；Reset 会触发 reboot 断开会话，属正常现象，结束后按需重新连接。

## 23. 十点改造：读取指令表 / 输入记忆 / 海思产测模式 / 网页升级评估（2026-12-08）

### 23.1 用户十点需求与四项确认

用户一次性给出 10 点改造；按「信息不足的地方问我，不要乱编」先确认歧义，用户选定：

| 歧义点 | 用户选择 |
| --- | --- |
| 第 3 点「每个产测指令记住三个刚输入的信息」 | **每个输入框记 3 个值**（`localStorage` + `<datalist>`，可自行清除） |
| 第 5 点海思 telnet 凭据 | **常用凭据下拉一键填**，不动瑞昱 / MTK |
| 第 8 点海思进入产测模式 | **独立按钮手动点一次**，不自动串进写入流程（**该约定已于第 24 节按要求取消，改为写入 / 测试前自动探测**） |
| 第 7 点海思回读不一致 | **海思全部只记录不判定**（`MANUAL` / `RECORD`，人工复核） |

### 23.2 已落地的改动（第 1、2、3、5、6、7、8、9、10 点）

**资料层** `backend/app/skills/production_test/profiles.py`

- 瑞昱 BUTTON `start` 改为 `("consoleset on", "echo btn_test 1 > /var/run/systemd.fifo")` —— 用户确认此前不出现 `Button success!` 的根因是没完全进入按键测试，而非判定信号错误；判定恢复为**只认** `WPS / WIFI / Reset Button success!`，`do something` / `reboot the system` 不再 PASS。
- 海思 `pre_write=()`，固定前置命令改挂到对应写入步骤之前（写入被跳过时一并跳过前置，避免空凭据仍下发 echo）：超级账号口令前两条 `echo adminusername={ADMIN_USER}` / `echo  adminuserpwd={ADMIN_PASSWORD}`（模板只含占位符，由 `production_form.build_plan` 用填单值渲染后才下发；占位符缺值或值含危险字符则整条跳过并记 `skipped`，不会把 `{...}` 原样发到设备）；客户代码前 `cp -p sysinfo.xml.bak`、`if ! grep -q '<customer_code[ >]' …` / `sed -i` / `fi`、`hi_cfm get sysinfo.customer_code`。
- 海思 `EPON_MAC` 回读改为 `hi_cfm get sysinfo.llid0_mac`；`MANUFACTURER` 与厂商 ID 同步；LED 补 `restore=("hi_cfm test led auto",)`。
- `VendorProfile` 新增 `factory_mode`：海思为 `hi_cfm set sysinfo.factory 1` + `reboot`；`quirks` 记录固件回读缺陷与「只记录不判定」。

**计划层** `tools/production_form.py`

- `auid_sn` 成为独立表单字段，可覆盖「厂商 ID + MAC」派生值；`TARGET_FIELDS` 加入 `MANUFACTURER`，`expected` 同步厂商 ID。
- `FormPlan.pre_steps: tuple[tuple[int, str], ...]`：固定前置命令用 `pending_pre` 绑定到紧随其后的写入步骤序号，服务端按序号交错下发；`preview()` 增加「前置命令」。
- 新增 `read_catalog()`：把三套 `Profile.reads` 导出为 `{code: {name, reads:[{field, command, verified}]}}`，供前端折叠表使用。

**服务端** `tools/workbench_gui_server.py`

- `credential_presets()`：只回账号（瑞昱 / MTK `supertelnet`、海思 `root`），口令不再随页面下发，只能由环境变量 `TW_REALTEK_PASSWORD` / `TW_HISI_PASSWORD` 或本机 keyring 记住值提供；缺失时条目带 `hint="凭据缺失，请录入"` 且口令为空，**不回退默认口令**。`snapshot()` 新增 `credential_presets` / `read_catalog` / `factory_mode_ready` / `factory_mode_wait`。
- `execute_production()`：按 `plan.pre_steps` 交错下发固定命令；海思 `record_only` → `verdict="MANUAL"`、每行 `status="RECORD"`、`note="固件回读缺陷 · 只记录，由人工复核"`；未确认产测模式只提示不阻断。
- 新增 `prepare_factory_mode()` / `execute_factory_mode()` / `_reconnect_after_factory_mode()` 与 `POST /api/production/factory-mode`：按钮审核后下发 `factory 1` + `reboot`，关闭会话，后台最长 5 分钟自动重连，成功后 `factory_mode_ready=True`。服务重启后该标志归零，需重新点一次。
- 按键判定恢复 `_BUTTON_SUCCESS = re.compile(r"button\s+success", re.I)`，只认三行 `Button success!`。

**前端** `tools/workbench_gui.html`

- 第 1 点：删除「快捷指令」chips，改为 `<details id="readFold">` 读取指令折叠表；4 条原快捷指令保留为「常用」组，其余按当前方案从 `S.read_catalog` 生成（瑞昱 19 / 海思 20 / MTK 19 条），每行「执行」走 `/api/command` 下发只读命令。
- 第 2 点：高对比 `::selection` + 浮动 `#selTip`（mouseup / Shift+方向键），显示「已选中 N 字符 · M 行」；日志区单独用青色高亮。
- 第 3 点：客户代码 `例 factory`、MAC 瑞昱 / MTK `例 60D2DDXXXXXX`、海思切 `例 60:D2:DD:XX:XX:XX`、型号提示词删除；12 个产测输入框各记最近 3 个值（`tw-prod-history-v1`），提供「清除输入记忆」。
- 第 5 点：`credPreset` 常用凭据下拉一键填入账号 / 口令；连接说明补充两套凭据与 `su` 提权差异。
- 第 6 / 8 点：海思专属 `prodAuidSn` 输入框、`btnFactoryMode` 独立按钮、`factoryModeTip` 状态提示，随方案切换显示 / 隐藏。
- 第 7 点：结果表支持 `MANUAL` 标题与 `RECORD` 行样式；审核弹窗对 `factory_mode` 显示专用标题与「批准进入产测模式并重启」。
- 第 9 点：功能测试框按 `restore` 渲染「恢复正常」按钮，海思 LED 走 `hi_cfm test led auto`、免审核。

**终端白名单** `tools/workbench_console.py`：`CAT_ALLOWED` 增加 `cat /usr/local/factory/factory.txt`，让折叠表里 5 条海思资料回读（`ssidname` / `ssidpwd` / `ssidname5g` / `ssidpwd5g` / `productdate`）能真正执行；纯 cat + grep，不新增写入语义。

### 23.3 校验中发现并修复的三个真实缺陷

1. **读取指令表 5 条海思命令会被门控拒绝**：离线逐条跑 `assert_console_read()` 发现 `cat /usr/local/factory/factory.txt | grep …` 不在 `CAT_ALLOWED`；已放行并在 `test_read_catalog_lists_profile_reads()` 加「每条 reads 必须通过白名单」的回归断言。
2. **拖拽选中高亮被旧规则覆盖**：文件末尾仍有 `::selection{background:var(--blue-soft);color:var(--ink)}`，同优先级后写覆盖新增高对比样式；已删除该行。
3. **输入记忆只存不显示**：`renderMemory()` 拼出 `histprodCustomer`，而实际 datalist 是 `histProdCustomer`，大小写不匹配导致 12 个下拉全空；新增 `histList(id)` 统一首字母大写后修复。

### 23.4 验证结果

- 后端 / 计划层离线回归 `tools/test_production_form.py + tools/test_production_flow.py`：**67 passed**（3.45s）；`py_compile` 四个改动文件 OK；`git diff --check`（内外两仓库）OK。
- 前端：111 个 DOM id 无重复、90 个 `$()` 引用 0 缺失、12 个 `list=` 引用齐全、CSS 变量无未定义（`--d` 由 JS 动态设置且有 fallback）、JS 语法 OK；jsdom 运行时 **34 项检查全绿**（折叠表 23 行 / 点执行下发 / 选中提示 / 记忆 3 值 + 清除 / 凭据下拉 / 海思字段与按钮 / 产测模式 API / LED restore / 按键前置命令 / auid.sn 提交 / MANUAL 结果表）。
- 服务：优雅关闭旧实例（pid 32060）后，仅以 `--port 8765 --no-browser` 启动一个新实例（pid 22292）；`/api/state` 确认 `connected=true / online=true / pending=None`、`factory_mode_ready=false / wait=false`、两组凭据预设、`read_catalog` 三套齐全、海思 `hi_cfm get sysinfo.llid0_mac` 与 LED `hi_cfm test led auto`、瑞昱按键 `echo btn_test 1 > /var/run/systemd.fifo` 均已生效；服务提供的页面为新版（含 `readFold` / `histProdSn` / `btnFactoryMode` / `histList`，无旧 chips、无旧淡色选中规则）。
- **零设备写入**：本轮全部为本地文件改动、离线测试与只读 HTTP 探测，未下发任何 `flash set` / 产测写入 / 恢复出厂 / reboot。已开窗口需 F5 刷新。

### 23.5 第 4 点：网页升级可行性评估（结论：技术可行，但不能直接做，缺设备 Web 契约）

**本机 / 项目现状（只读核查）**

- 升级包确实存在且是「网页升级」专用格式：`D:/Desktop/2026/测试专用-勿删/BT-716XR-9607C_...-网页升级文件-V1.7.2-241220.tar`（14,284,800 字节）与 `V1.7.1-250909-WebUpgrade.tar`。两者内容均为 `fwu.sh`(5KB) + `uImage`(3.3MB) + `rootfs`(~11MB) + `fwu_ver` + `hw_ver` + `md5.txt`。
- `fwu.sh` 会校验 `md5.txt` 与 `HW_HWVER`（不一致直接 `exit 1`），再把 `uImage` / `rootfs` 写进 `/dev/mtd` 的 kernel / rootfs 分区（双镜像 `image 0/1`），最后重启。**这是直写分区的高危操作，失败可能变砖**。
- 设备 Web 在线：`http://192.168.1.1/` 返回 `302 → /webcmcc/index.html`，`Server: HSANHomeGateway`，登录页 `WEB Login`，表单 `loginform`。登录不是普通表单提交，而是 AJAX POST 到 `/aoaform/web_login_exe`（`useradmin`）或 `/boaform/web_login_exe`（其它账号），口令经 `aes_1.js` 的 `encryted_pwd()` 加密；有「仅允许一个用户登录」「三次错误锁一分钟」限制。
- 常见升级页猜测路径（`/cgi-bin/upgrade.cgi`、`/upgrade.html`、`/webcmcc/upgrade.html`）均未登录时返回 404，无法据此确定上传入口。
- 后端已有 `app/local_runner/onu_web/`（`NeutralPlaywrightSurface` + `ONUWebAdapter`），venv 内 **Playwright / requests / httpx 均已安装**，具备「浏览器登录 + 页面操作 + 截图脱敏」能力；但它面向华为风格 `.asp` 页面（`status_wan.asp` / `contentIframe`），**只做 WAN 状态与 ping，没有文件上传 / 固件升级动作，也没有接入桌面工作台 GUI 服务**。GUI 服务端目前只有 telnet 会话，`urllib.request` 仅用于本机健康探测，没有到设备 Web 的客户端。
- 资料里另有 OLT 侧 TFTP 升级（`file download version-ru … tftp` / `remote-unit update-and-reboot`），属于用户明确排除的组播 / 局端方式。

**缺口（不做这些就无法安全实现）**

1. 设备 Web 管理员账号 / 口令，以及登录后的菜单中「版本升级 / 固件升级」页面 URL；
2. 上传请求契约：是 multipart 表单还是自定义 CGI / AJAX、文件字段名、是否带 CSRF token / 一次性 nonce、是否只收 `.tar`；
3. 升级过程状态查询方式、是否自动重启、重启后管理 IP / 凭据是否变化、版本回读命令（可用现有读取指令表）；
4. 目标机型与 `hw_ver` 是否匹配当前设备（不匹配会被 `fwu.sh` 拒绝；强行跳过校验风险极高）；
5. 失败回退路径：双镜像切换 / U-Boot / 串口恢复是否可用，以及升级前配置备份与恢复方式。

**建议分期（待用户确认后再动代码）**

- **阶段 0（零写入探查）**：用 Playwright + 用户提供的 Web 凭据登录，只读枚举菜单与升级页，导出「URL / 表单字段 / 请求样例 / 页面截图」报告；或由用户提供一次手工网页升级的浏览器抓包（HAR）与录屏。
- **阶段 1（离线可验证）**：实现本地升级包校验（tar 完整性、`md5.txt`、`fwu_ver`、`hw_ver`）、升级按钮与**独立高危审核弹窗**、dry-run 模式（只准备不提交）、配置备份；不接触设备。
- **阶段 2（真机）**：二次确认后上传，轮询进度、重启后自动重连、版本回读比对、失败告警与回退；与现有产测写入审核门控同级或更严。

**结论**：网页升级在技术上可实现（本机有包、有 Playwright、设备 Web 在线），但当前工作台没有到设备 Web 的链路，且登录加密 / 上传接口 / 状态与回退契约全部未知；按「不要乱编」原则，本轮**不实现、不猜接口、不上传任何文件**。需用户提供上述 1–3 项信息或授权一次只读登录探查后再进入阶段 0。

### 23.6 状态

- 改动共 7 个文件（外层 `tools/` 6 个 + 内层 `profiles.py`），**均未 commit / push**（用户本轮未要求）。
- 待用户：F5 刷新桌面窗口；按第 10 点在瑞昱真机重新跑按键测试（先「开始测试」，再按 WPS / WIFI / Reset，终端应实时打印 `Button success!` 三行并自动 PASS）；海思写入 / 功能测试会自动探测 `sysinfo.factory`，为 0 时自动进入并重连后自动继续（详见第 24 节）；第 4 点按上述缺口给信息或授权探查。

## 24. 取消人工阻断：海思产测模式改为自动探测 + 自动进入（2026-12-08）

### 24.1 需求

取消「必须人工点『进入产测模式』才算就绪」的阻断：生产写入与功能测试 start 阶段在需要产测模式时自动探测 `hi_cfm get sysinfo.factory` —— 返回 `0` → 下发 `hi_cfm set sysinfo.factory 1` 进入产测模式（沿用 `reboot` + 后台自动重连确认）后继续原操作；返回 `1` → 不下发任何指令直接继续。结束 / 恢复正常命令不受任何阻断。

### 24.2 实现（`tools/workbench_gui_server.py`）

- 新增常量与解析：`FACTORY_FLAG_READ = "hi_cfm get sysinfo.factory"`、`FACTORY_FLAG_ENTER = "hi_cfm set sysinfo.factory 1"`、`FACTORY_AUTO_MAX_DEPTH = 2`；`parse_factory_flag(raw)` 剥 ANSI 后从回显行**从后往前**取独立 `0` / `1`，取不到返回空串。
- `_factory_flag()`：只读下发探测命令（走 `console_run`，命中 `hi_cfm get ` 只读白名单），记日志 + `production-factory-probe` 审计，返回 `'1'` / `'0'` / `''`。
- `ensure_factory_mode(continuation, auto_depth)`：写入与功能测试共用的探测入口，返回 `"ready"` / `"auto"` / `"abort"`：
  - `factory_mode_ready` 已为真 → `ready`（零下发）；
  - 返回 1 → 置 `ready`、零下发继续；
  - 返回 0 → 自动 `prepare_factory_mode(auto=True, continuation=...)` 挂起**进入产测模式审核**（仍保留「先审核后下发」的既有门禁，不会绕过人工批准），返回 `auto`，调用方立即退出；
  - 状态未知（固件不支持 / 回显无 0/1）/ 未连接 / 重试超限 → `abort`，**不下发任何写入**。
- `prepare_production()` / `execute_production()`：原 `not factory_mode_ready → BLOCKED` 分支改为调用 `ensure_factory_mode(lambda: 自身(auto_depth+1))`；非 ready 时 `production_result.verdict` 为 `FACTORY_MODE`（已自动进入、重连后自动继续）或 `BLOCKED`（探测未通过、零写入），并置 `production_plan=None`。
- `prepare_functional()` / `execute_functional()`：仅海思 `start` 走探测；`stop` / `restore`（结束 / 恢复正常）**不做任何探测与阻断**。
- `prepare_factory_mode(continuation=None, auto=False)` / `execute_factory_mode(commands, continuation=None)`：记录 `factory_mode_continuation`；审核标题对自动触发标注「（自动）」，预览补「触发」「后续」两行；审计 `production-factory-mode` 增加 `resume=auto|none`。
- `_reconnect_after_factory_mode()`：重连成功后 `_resume_after_factory_mode()` 把原操作排入 worker 串行续跑（无需重新提交表单或重新点按钮）；凭据缺失 / 重连超时则 `_drop_factory_continuation()` 明确告知原操作已放弃。

### 24.3 前端（`tools/workbench_gui.html`）

- `factoryModeTip` 三态文案改为「重启中：期间不下发任何命令，重连后自动继续原操作」/「已就绪」/「写入 / 测试开始时自动读 sysinfo.factory，为 0 自动进入（set + reboot）后再继续」。
- `btnFactoryMode` 改为「手动进入产测模式（海思 · 会重启）」并加 `title` 说明仅作手动兜底；`POST /api/production/factory-mode` 行为不变。
- 结果弹窗补 `FACTORY_MODE → 已自动进入产测模式，重连后自动继续` 文案。

### 24.4 测试（`tools/test_production_flow.py`）

`FakeSession` 增加 `factory`（默认 1）/ `factory_reply`，`hi_cfm get sysinfo.factory` 回显 `sysinfo.factory = N`，`hi_cfm set sysinfo.factory 1` 回写标志位。删去两处手工 `factory_mode_ready = True` 前置，改由探测路径进入。新增 / 改写用例：

| 用例 | 校验点 |
| --- | --- |
| `test_factory_flag_parser_variants` | 多种回显形态解析 0 / 1，取不到为空串 |
| `test_hisilicon_write_auto_enters_factory_mode_when_flag_zero` | 返回 0：不生成写入计划、verdict=`FACTORY_MODE`、自动挂起 `factory_mode` 审核、审核前零下发、批准后只下发 `set` + `reboot` |
| `test_hisilicon_write_continues_when_flag_one` | 返回 1：直接生成 11 条写入计划，全程无 `set` / `reboot` |
| `test_hisilicon_write_aborts_when_flag_unreadable` | 读不到返回值：零下发、零计划、verdict=`BLOCKED` |
| `test_hisilicon_write_resumes_after_reboot_reconnect` | 返回 0 → 自动进入 → reboot → 重连成功 → **自动续跑**重新生成含 `customer_code` 的写入计划 |
| `test_factory_mode_continuation_resumes_original_action` | 续跑回调被排入 worker 并清空 |
| `test_hisilicon_functional_start_auto_enters_factory_mode` | 功能测试 start 返回 0：挂起进入审核、不下发 `hi_cfm test led on` |
| `test_hisilicon_functional_start_runs_when_flag_one` | 功能测试 start 返回 1：直接下发测试命令，无 `set` / `reboot` |
| `test_hisilicon_led_restore_runs_without_approval`（沿用） | 恢复正常不受阻断，仍免审核下发 `hi_cfm test led auto` |

### 24.5 验证结果

- `py_compile`：`workbench_gui_server.py`、`test_production_flow.py`、`test_production_form.py` 全部 OK。
- 离线回归（venv `backend/.venv/Scripts/python.exe`）：`test_production_flow` **55 passed**、`test_production_form` **20 passed**。
- 前端：内联 script 块 `node --check` OK。
- **零设备写入**：全部为本地文件改动与离线假会话回归，未连真机、未下发任何 `flash set` / 产测写入 / `reboot`。

### 24.6 状态

- 本轮改动：外层 `tools/workbench_gui_server.py`、`tools/workbench_gui.html`、`tools/test_production_flow.py`，内层本文档，**均未 commit / push**。
- 待用户：F5 刷新桌面窗口；海思真机跑一次写入或按键测试，终端应出现「产测模式探测：hi_cfm get sysinfo.factory -> …」；若返回 0 会自动弹出「进入产测模式 · HISILICON（自动）」审核，批准后设备重启、重连成功即自动继续原操作。
