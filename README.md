# RW5_FirmwareTool

**REDMI Watch 5 eSIM（`miwear.watch.o65m` / Vela 平台）固件修改工具 —— 单文件 Python 脚本**

[![Language](https://img.shields.io/badge/language-Python-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Python](https://img.shields.io/badge/python-3.8%2B-blue?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey)](#环境要求)
[![Device](https://img.shields.io/badge/device-REDMI%20Watch%205%20eSIM-red)](#仅支持-rw5-系列)
[![Firmware](https://img.shields.io/badge/firmware-3.110.078-orange)](#仅支持-rw5-系列)
[![Single File](https://img.shields.io/badge/single--file-yes-success)](#环境要求)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](https://www.apache.org/licenses/LICENSE-2.0)

---

## 仅支持 RW5 系列

> **本工具只针对 REDMI Watch 5 系列（`miwear.watch.o65m`，eSIM 版，固件 `3.110.078`）开发与验证。**
>
> - **未在 RW5 之外的任何型号上做过测试**：Redmi Watch 4、RW5 标准版、其它 Vela 机型、其它固件版本**均未验证，不保证可用，也不提供支持**。
> - 所有补丁都是**按固件版本一一绑定的字节偏移**。换型号或换版本时会直接报「锚点不匹配」并放弃写入 —— 这是保护机制，不是缺陷。
> - 若绕过校验强行用于其它固件，**极可能变砖**。请自行承担全部风险。

已验证环境：

| 项目 | 值 |
|---|---|
| 设备 | REDMI Watch 5 eSIM（`miwear.watch.o65m`） |
| 固件 | `3.110.078` |
| `vela_ap.bin` | `21 979 136` 字节 · `sha256 5854008a0df5e2d2a04e0dc1187403bcbf56c7b0254d6c5d589cbb311457f400` |
| 系统 | Windows（主要验证）· Linux / macOS（同一份代码，未逐项回归） |

---

## 功能

一个脚本完成全流程：**先选任务、最后一次性解包打包，只产出一个固件包**。

- **精简预装快应用** —— 勾选要保留的应用，其余从 `vela_quickapp.bin` 移除并同步 `rpk_info.json`

- **替换系统字体** —— 任意 `.ttf` 伪装成 6 个 MiSans 变体写入 `vela_font.bin`

- **11 项系统补丁** —— 数量上限、空间保留、心率广播、原生 PPG 裸流、后台保活、iOS 兼容、LVGL 手感

- **生成「活力骑行」表盘** —— 从固件提取「活力跃动」，为 6 套配色注入骑行广播控件，输出独立 `.bin`

- **导出全部预装 RPK** —— 只读，保留分区内目录结构

- **任务报告** —— 结束列出「已完成 / 已跳过 / 失败」，失败附偏移与实际字节

- **完整性校验** —— 写盘后逐文件 CRC 比对，确保只改了该改的文件

  > 另：一般字体由于字体文件过大问题一般无法压缩至固件，可通过https://github.com/giszhc/glyph-core的项目：[字域引擎](https://giszhc.github.io/glyph-core/#top)进行字体文件压缩后再压入固件（注：需要输出字体文件为ttf格式）

---

## 目录

- [仅支持 RW5 系列](#仅支持-rw5-系列)
- [功能](#功能)
- [环境要求](#环境要求)
- [快速开始](#快速开始)
- [界面与操作](#界面与操作)
- [系统补丁一览](#系统补丁一览)
- [输出与校验](#输出与校验)
- [表盘：活力骑行](#表盘活力骑行)
- [常见问题](#常见问题)
- [免责声明](#免责声明)
- [致谢与相关项目](#致谢与相关项目)
- [License](#license)

---

## 环境要求

| 项目 | 要求 |
|---|---|
| Python | 3.8+（Windows / Linux / macOS） |
| 第三方库 | 仅 `fonttools`，**只有改字体时才需要**，缺失会自动 `pip install` |
| 输入固件 | `.zip` 格式的 RW5 eSIM OTA 包（`3.110.078`） |

打补丁、删快应用、导出 RPK、生成表盘**不需要任何第三方库**。

```bash
# 可选：只用到字体替换功能时
pip install fonttools
```

---

## 快速开始

```bash
python RW5_FirmwareTool.py
```

1. 选 `1` 新建任务计划，或 `2` 一键全套
2. 把固件 `.zip` 拖进终端（或粘贴路径）
3. 在计划菜单里逐项添加任务，最后按 `E` 执行
4. 产物出现在固件同目录

```text
主菜单
  1 - 新建任务计划（选固件 → 添加任务 → 最后一次性输出）
  2 - 一键全套（全部功能跑一遍，最后统一输出）
  Q - 退出脚本
```

---

## 界面与操作

### 计划菜单（选择阶段不生成任何固件）

```text
 1 - 删除系统预装快应用      当场勾选要保留的应用（未选中=删除）
 2 - 替换系统字体            .ttf → 6 个 MiSans 变体
 3 - 系统补丁（分类多选）
 4 - 生成「活力骑行」表盘     .bin 单独产物
 5 - 导出全部预装快应用 RPK   只读，不影响固件
 E - 执行全部任务并输出
 R - 重置计划
 Q - 放弃并返回主页
```

菜单顶部实时显示计划摘要（哪些已配置、最终输出文件名）。

### 快捷键

| 场景 | 按键 |
|---|---|
| 勾选补丁 | `↑` `↓` 移动 · `空格` 单项切换 · `A` 全选 · `N` 清空 · `1`–`6` 整组切换 · `回车` 完成 |
| 选择快应用 | `↑` `↓` 移动 · `空格` 选中/取消 · `回车` 确认（默认全不选 = 全部删除） |
| 任意列表 | 终端过矮时自动滚动视口 |

---

## 系统补丁一览

11 项补丁全部锚定在 `vela_ap.bin`（image base `0x605C0000`），**等长常量 / 指令级替换**，不改分区布局、不动其余 32 个包内文件。

| 分组 | 补丁 | 效果 |
|---|---|---|
| 数量与空间限制 | 快应用上限 | 20 → 256 个 |
| | 表盘上限 | 20 → 256 个 |
| | 空间保留 | 350 MB → 32 MB（进阶，默认不选） |
| 心率广播 | 置顶设置菜单 | 从第 7 位挪到首位 |
| | 跳过二次确认 | 点开即播，无弹窗 |
| | 表盘指南针重定向 | 指南针控件 → 心率广播 |
| PPG 与传感器 | 原生 PPG 裸流 | `subscribeHumidity()` 直通 `sensor_ppgd`，24 B FIFO，锁 40 ms（25 Hz） |
| 后台与保活 | 禁用 60 s 强杀 | 切后台不再被音乐超时回收 |
| | 息屏保持定时器 | 熄屏后 JS `setInterval` 继续运行 |
| iOS 兼容 | 保留自制快应用 | iOS Mi Fitness 同步不再清掉自制快应用 |
| 界面手感 | LVGL 参数 | 滑动 6 px / 惯量 7 / 手势 40 px / 长按 300 ms |

<details>
<summary><b>偏移表（点开查看）</b></summary>

| 补丁 | 偏移（`vela_ap.bin`） | 原值 → 新值 |
|---|---|---|
| 快应用上限 | `0x4882D4` | `1328` → `ff28` |
| 表盘上限 | `0x55EC10` | `132c` → `ff2c` |
| 空间保留 | `0x4882F4` · `0x55EC2E` | `b2f1af5f` → `b2f1007f` |
| 心率广播置顶 | 菜单表 `0x14AD49C` 起 196 B | 条目轮转 `[6]` → `[0]` |
| 跳过二次确认 | 菜单条目 `+0x0C` | `37` → `38` |
| 指南针重定向 | `0x96F878` · `0x96F8EA` · `0x96F97C` | 见源码注释 |
| PPG 裸流 | `0x12BA458` · `0x7A9608` · `0x7A9F72` · `0x7AA1A0` | 见源码注释 |
| 禁用 60 s 强杀 | `0x489018` | `90b58fb0…` → `7047`（`bx lr`） |
| 息屏保持定时器 | `0x7AAD18` | `2de9f04385b0` → `012001217047` |
| iOS 保留 | `0x48ABB0` · `0x48AC9C` · `0x48AFE0` | `d1` → `e0`（改跳转） |
| LVGL 参数 | `0x44A49C` | `0a0a033290016400` → `060703282c015000` |

</details>

### 安全机制

- **幂等**：锚点已是目标值 → 记为「跳过」，不重复写入
- **原子**：多锚点补丁（如 PPG 的 5 处）任一处不符则整项回滚，绝不留半残状态
- **不猜**：锚点完全不匹配 → 该项记失败并继续其它任务，报告打印实际字节与邻近 16 B

---

## 输出与校验

输出目录默认 = **输入固件所在目录**（可在脚本顶部 `OUTPUT_DIR` 写死）。

| 计划内容 | 文件名 |
|---|---|
| 仅快应用上限补丁 | `原名_Mod_Unlock.zip` |
| 仅标准 10 项补丁 | `原名_Mod_All.zip` |
| 仅全部 11 项补丁 | `原名_Mod_AllSpace.zip` |
| 其它补丁组合 | `原名_Mod_Patch.zip` |
| 删快应用 / 字体 / 混合 | `原名_Mod_App.zip` · `_Mod_Font.zip` · `_Mod_Font_AllSpace.zip` … |

- 已存在同名文件时自动追加 `_2`、`_3`，**不覆盖**旧产物
- 表盘：`vital_flow_cycling_hr_<ID>.bin`
- RPK 导出：`原名_vela_quickapp_rpk/`（递增编号，保留分区内目录结构）
- 压缩级别与官方包一致（deflate 9），补丁类输出体积与原包基本一致

| 路径 | 校验内容 |
|---|---|
| 仅补丁（zip 级直改） | 条目顺序 / 时间戳保留；除 `vela_ap.bin` 外逐文件 CRC 与大小不变 |
| 含解包改动的重打包 | 条目集合一致；未处理文件（ap / quickapp / font 之外）CRC 不变 |

执行结束打印：

```text
任务报告
已完成 N 项： [完成] …
已跳过 M 项： [跳过] 已是目标状态
失败 K 项：   [失败] 锚点不匹配，偏移 0x…（含实际字节）
```

有失败项时标题为「处理完成，但有 K 项失败」，产物照常生成（失败项未写入）。

---

## 表盘：活力骑行

从固件内「活力跃动」`120917345946/resource.bin` 提取，为 6 套配色各渲染一枚公路自行车图标（4×4 超采样抗锯齿），在 4 个控件槽位插入跳转码 `0x11870001`。

- 默认新 ID `120917345996`，标签「骑行广播」，标题改为 `Vital Bike / 活力骑行`
- 可自定义 ID（回车默认，输入 `-` 保留原 ID）与标签（≤ 35 字节）
- 控件跳转目标由固件的「表盘指南针 → 心率广播」补丁提供，**两者需配套使用**

---

## 常见问题

<details>
<summary><b>提示「缺少 fonttools」</b></summary>

`pip install fonttools`。仅字体替换需要，其余功能不受影响。
</details>

<details>
<summary><b>补丁报「锚点不匹配」</b></summary>

固件不是 `3.110.078`，或该处已被其它工具改过。报告会打印实际字节与邻近 16 B。原版指纹：`sha256 5854008a…457f400`，`21 979 136` 字节。
</details>

<details>
<summary><b>提示「字体分区空间不足」</b></summary>

`vela_font.bin` 原始 `32 867 328` 字节，新 RomFS 不得超过它。换更小的字体，或先做子集化：

```bash
pyftsubset input.ttf --text-file=常用字符集.txt --output-file=small.ttf
```
</details>

<details>
<summary><b>固件里没有可删的快应用</b></summary>

该包已被精简，或只剩黑名单应用（米家 / 微信）。脚本会跳过并记入报告。
</details>

<details>
<summary><b>能改其它型号或版本吗</b></summary>

不能。偏移与固件版本一一绑定，换包会直接锚点失败。**本工具未做 RW5 以外任何型号的测试，不保证、不支持。**
</details>

---

## 免责声明

- 本工具**仅适用于 REDMI Watch 5 eSIM（`o65m`）固件 `3.110.078`**；其它型号与版本**未经测试，不保证可用**。
- 刷机有风险：可能导致设备异常、数据丢失、保修失效、无法回退。**操作前请备份原始固件包**，风险自负。
- 无特殊需求时，优先使用成品固件：<https://rom.luming.cool/>
- 本项目为个人研究用途，与小米 / Redmi 官方无关。

---

## 致谢与相关项目

| 来源 | 贡献 |
|---|---|
| `Vela_Firmware_Tool.py` | 交互框架、RomFS 读写、字体伪装、快应用精简、RPK 导出 |
| `patch_rmw5.py` | 最早期的 20 个快应用上限解除 |
| [xxvinciaxx/RedmiWatch5-ReserchNote](https://github.com/xxvinciaxx/RedmiWatch5-ReserchNote)（Apache-2.0） | 11 项补丁的锚点与效果、活力骑行表盘注入与图标渲染 |

未合入（属独立服务，非本工具职责）：`hrv_quickapp`（Node + aiot-toolkit 打包）、`hrv_dashboard.py` / `deploy/hrv-server`（HRV 看板与接收端）。

---

## License

本脚本是上述来源的整合与重写。上游研究笔记以 **Apache-2.0** 发布，本脚本沿用同一许可：[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)。
