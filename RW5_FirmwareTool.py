#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
固件修改计划 - REDMI Watch 5 eSIM 固件修改工具（All in One）
==============================================================
合并来源：
  * Vela_Firmware_Tool.py                —— 交互式固件修改（快应用删除 / 字体替换 / RPK 导出）
  * patch_rmw5.py                        —— 解除快应用 20 个安装上限（最早上游脚本）
  * xxvinciaxx/RedmiWatch5-ReserchNote   —— o65m 3.110.078 固件深度补丁 + 活力骑行表盘
      - scripts/patch_o65m_3110078.py
      - scripts/patch_watchface_cycling_hr.py

交互流程（任务计划模式）：
  主菜单 - 1 新建任务计划 / 2 一键全套 / Q 退出
  计划菜单 - 逐项添加任务，最后 E 一次性执行、只输出一个固件
      1 删除系统预装快应用（当场勾选要保留的应用）
      2 替换系统字体            （.ttf → 6 个 MiSans 变体）
      3 系统补丁（按 6 类分组勾选，共 11 项）
          数量与空间限制 / 心率广播 / PPG 与传感器 / 后台与保活 / iOS 兼容 / 界面手感
      4 生成「活力骑行」表盘 .bin（从固件提取「活力跃动」并注入骑行广播控件）
      5 导出全部预装快应用 RPK
      R 重置计划  Q 放弃
  执行结束统一打印任务报告：已完成 / 已跳过 / 失败

固件补丁锚点全部位于 vela_ap.bin（image base 0x605c0000），只做等长常量/指令级替换，
不改动分区布局与包内其余 32 个文件；写盘后逐文件 CRC 校验，防止误改。

注意：仅适用于 REDMI Watch 5 eSIM (miwear.watch.o65m) 固件 3.110.078。
"""

import hashlib
import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from collections import Counter

# 颜色常量
GREEN = '\033[92m'
RED = '\033[91m'
YELLOW = '\033[93m'
RESET = '\033[0m'
BOLD = '\033[1m'

# ============================ 输出配置 ============================
# None  = 输出到输入固件所在目录（默认）
# 也可写死为绝对路径，例如 r'D:\mainly\table\project\vela\REDMI watch 5esim\固件'
OUTPUT_DIR = None

# 与官方固件包一致的压缩级别（官方包实测为 deflate level 9）
COMPRESS_LEVEL = 9

# ============================ 固件内文件名 ============================
AP_NAME = 'vela_ap.bin'
QUICKAPP_NAME = 'vela_quickapp.bin'
FONT_NAME = 'vela_font.bin'
WATCHFACE_NAME = 'vela_watchface.bin'

# ============================ 固件版本指纹 ============================
BASE_ADDR = 0x605C0000
EXPECTED_AP_SIZE = 21_979_136
EXPECTED_AP_SHA256 = '5854008a0df5e2d2a04e0dc1187403bcbf56c7b0254d6c5d589cbb311457f400'

# 不能被删除、也不在选择列表中显示的快应用
BLACKLIST = [
    'com.xiaomi.smarthome.watch.1.0.2.rpk',
    'com.tencent.wechatrtos.release.1.0.0.rpk',
]


class ToolError(Exception):
    """可预期的业务错误：只提示，不打印堆栈。"""


class PatchError(ToolError):
    """补丁锚点不匹配。"""


# ============================ 固件补丁定义 ============================
# ANCHOR_PATCHES[key] = (标题, [(偏移, 期望 hex, 替换 hex 或 None(仅校验), 说明), ...])
HUMI_CB_ORIG = (
    'f0b587b004afd0b31546c2b3d0e93d23'
    '014650f8046c0c1f304627f1c9fe18b3'
    'd5ed027afdeee77a304617ee901a28f1'
    '55fa9fed197b01238ded007b03970293'
    'd4e93e23c7e90001304628f165fb0b46'
    '0246304627f1ccfed7e90023304627f1'
    'c7fe0c37bd46f0bd0d4a40f293130320'
    '0c49009239f08eff'
)
HUMI_CB_NEW = (
    '2de9f04188b006af98b392b3182b30d3'
    '154602eb0308d0e93d2350f8046c041f'
    '304627f1c5fe20b3d4e93e23032b20d0'
    'a968304628f152fa9fed177b01238ded'
    '007b03970293d4e93e23c7e900013046'
    '28f162fb0b460246304627f1c9fed7e9'
    '0023304627f1c4fe183505f118034345'
    'dad908b0bde8f081'
)

MENU_TABLE_OFF = 0x14AD49C
MENU_ENTRY_SIZE = 28
MENU_ENTRY_0_EXPECT = bytes.fromhex('b0622961502b296100000000350000000a0000002d69a76000000000')
MENU_ENTRY_6_EXPECT = bytes.fromhex('f46329612464296100000000370000000a0000002d69a76000000000')

ANCHOR_PATCHES = {
    'quickapp_limit': (
        '快应用安装数量上限 20 → 256',
        [(0x4882D4, '132826dc', 'ff28', 'QuickApp install limit (20 -> 256)')],
    ),
    'watchface_limit': (
        '表盘安装数量上限 20 → 256',
        [(0x55EC10, '132c01d9', 'ff2c', 'Watchface install limit (20 -> 256)')],
    ),
    'space_limit': (
        '空间保留 350MB → 32MB（快应用 + 表盘）',
        [
            (0x4882F4, 'b2f1af5f73f10003', 'b2f1007f', 'QuickApp free-space reserve (350MB -> 32MB)'),
            (0x55EC2E, 'b2f1af5f73f10003', 'b2f1007f', 'Watchface free-space reserve (350MB -> 32MB)'),
        ],
    ),
    'ppg_via_humidity': (
        'subscribeHumidity() 映射原生 PPG 裸流（25/50Hz 24B FIFO）',
        [
            (0x12BA458, 'a82c2161', '18302161', 'jse_sensor Humidity slot -> ORB_ID(sensor_ppgd)'),
            (0x7A96A0, '0000000003000000', None, 'JS_UNDEFINED literal 校验'),
            (0x7A9608, HUMI_CB_ORIG, HUMI_CB_NEW, 'sensor_humi_cb -> 24B FIFO batch loop，ppg[0] 直通'),
            (0x7A9F72, '40f20e3303208f4a9649009539f00dfb', 'b9f1080f04d128237b6100f0dbb800bf',
             'subscribeHumidity 强制 40ms（25Hz, batch=0）'),
            (0x7AA1A0, 'e9e6', 'e7e6', '首次订阅缺失 interval -> 走 40ms PPG 判定'),
        ],
    ),
    'qapp_bg_keepalive': (
        '禁用快应用 60 秒后台强杀',
        [(0x489018, '90b58fb0144c02af', '7047', 'music_timeout_cb -> bx lr')],
    ),
    'wf_compass_hr_broadcast': (
        '表盘「指南针」控件 → 心率广播',
        [
            (0x96F878, '422dc7e91386', '182d', 'image_click_cb cmp app_id 0x42 -> 0x18'),
            (0x96F8EA, 'c7e905132549254b79629b683a739847', 'b96000bf00bf254b00bf5b6800bf',
             'image_click_cb -> open_page(msg) with msg+4'),
            (0x96F97C, '207d9061', '38001600', 'literal -> 0x00160038 (hr.broadcast)'),
        ],
    ),
    'ui_snappy': (
        'LVGL 滑动/惯性参数微调',
        [(0x44A49C, '0a0a033290016400', '060703282c015000',
          'scroll 6px / throw 7 / gesture 40px / longpress 300ms')],
    ),
    'ios_quickapp_keep': (
        'iOS 配对后保留自制快应用',
        [
            (0x48ABB0, '2ed1', '2ee0', 'system_state_change_cb -> keep QuickApps on iOS'),
            (0x48AC9C, '1fd1', '1fe0', 'quickapp_register_app -> keep QuickApps on iOS'),
            (0x48AFE0, '18d1', '18e0', 'register_based_on_phone -> keep QuickApps on iOS'),
        ],
    ),
    'qapp_bg_timers': (
        '息屏/后台保持 JS 定时器运行',
        [(0x7AAD18, '2de9f04385b0', '012001217047', 'AIOTJS::__timer_run -> return JS_TRUE')],
    ),
}

# 补丁分类：(分类名, [补丁 key...])；组内顺序即应用顺序
# 「心率广播置顶」必须排在「跳过二次确认」之前（后者依赖置顶后的条目位置）
PATCH_GROUPS = [
    ('数量与空间限制', ['quickapp_limit', 'watchface_limit', 'space_limit']),
    ('心率广播', ['hr_broadcast_top', 'hr_broadcast_direct', 'wf_compass_hr_broadcast']),
    ('PPG 与传感器', ['ppg_via_humidity']),
    ('后台与保活', ['qapp_bg_keepalive', 'qapp_bg_timers']),
    ('iOS 兼容', ['ios_quickapp_keep']),
    ('界面手感', ['ui_snappy']),
]
PATCH_ORDER = [k for _, ks in PATCH_GROUPS for k in ks]

PATCH_TITLES = {'hr_broadcast_top': '「心率广播」置顶到设置菜单首位',
                'hr_broadcast_direct': '「心率广播」跳过二次确认弹窗'}
PATCH_TITLES.update({k: v[0] for k, v in ANCHOR_PATCHES.items()})

# 上游 --all 的等价集合（不含 space_limit）
PRESET_STANDARD = [k for k in PATCH_ORDER if k != 'space_limit']


# ============================ 控制台 ============================
def enable_ansi():
    """Windows 10+ 打开 VT 转义序列支持。"""
    if sys.platform == 'win32':
        os.system('')


def clear_screen():
    """根据操作系统清理控制台屏幕"""
    if sys.platform == 'win32':
        os.system('cls')
    else:
        sys.stdout.write('\033[H\033[J')
        sys.stdout.flush()


def print_banner():
    """打印脚本标题和警告信息"""
    print('=' * 80)
    print(f'{BOLD}固件修改计划 - REDMI Watch 5 eSIM 固件修改工具 (All in One){RESET}')
    print('-' * 80)
    print(f'{RED}【警告】{RESET}')
    print(f'{RED}本脚本仅适用于 .zip 格式的 REDMI Watch 5 eSIM OTA 更新包，请勿使用其它机型的固件包尝试。{RESET}')
    print(f'{RED}修改固件有风险。{RESET}')
    print(f'{RED}作者不对使用本工具造成的设备故障负责。{RESET}')
    print('=' * 80)


# ============================ 任务报告 ============================
class TaskReport:
    """收集本次操作的成功 / 跳过 / 失败项，最后统一输出。"""

    def __init__(self):
        self.done = []
        self.skipped = []
        self.failed = []

    def ok(self, name, detail=''):
        self.done.append((name, detail))

    def skip(self, name, detail=''):
        self.skipped.append((name, detail))

    def fail(self, name, detail=''):
        self.failed.append((name, detail))

    @property
    def has_failure(self):
        return bool(self.failed)

    def render(self):
        lines = ['', '-' * 80, f'{BOLD}任务报告{RESET}', '-' * 80]

        lines.append(f'{GREEN}已完成 {len(self.done)} 项：{RESET}')
        if self.done:
            for name, detail in self.done:
                lines.append(f'  {GREEN}[完成]{RESET} {name}' + (f' —— {detail}' if detail else ''))
        else:
            lines.append('  （无）')

        if self.skipped:
            lines.append(f'{YELLOW}已跳过 {len(self.skipped)} 项：{RESET}')
            for name, detail in self.skipped:
                lines.append(f'  {YELLOW}[跳过]{RESET} {name}' + (f' —— {detail}' if detail else ''))

        lines.append(f'{RED if self.failed else RESET}失败 {len(self.failed)} 项：{RESET}')
        if self.failed:
            for name, detail in self.failed:
                lines.append(f'  {RED}[失败]{RESET} {name}' + (f' —— {detail}' if detail else ''))
        else:
            lines.append('  （无）')

        return '\n'.join(lines)


def finish(report, output_name=None, output_path=None, extra_lines=None):
    """统一收尾：结果横幅 + 任务报告 + 返回等待。"""
    print('\n' + '=' * 80)
    if report.has_failure:
        print(f'{YELLOW}处理完成，但有 {len(report.failed)} 项失败（见下方报告）{RESET}')
    elif report.done:
        print(f'{GREEN}处理成功！{RESET}')
    else:
        print(f'{YELLOW}未执行任何操作{RESET}')
    if output_name:
        print(f'生成文件: {output_name}')
        print(f'输出位置: {os.path.dirname(os.path.abspath(output_path))}')
    for line in (extra_lines or []):
        print(line)
    print('=' * 80)
    print(report.render())
    input('\n处理完成。按回车键返回主页...')


# ============================ 依赖自动安装 ============================
def check_and_install_dependencies():
    try:
        import fontTools  # noqa: F401
        return True
    except ImportError:
        print_banner()
        print(f'\n{YELLOW}[*] 检测到缺失必要依赖库 (fonttools)，正在尝试自动安装...{RESET}')
        try:
            if sys.platform == 'linux':
                print(f'{YELLOW}[*] 尝试通过 apt 安装 (需要 sudo 权限)...{RESET}')
                try:
                    subprocess.check_call(['sudo', 'apt', 'update', '-y'])
                    subprocess.check_call(['sudo', 'apt', 'install', 'python3-fonttools', '-y'])
                    print(f'{GREEN}[+] 通过 apt 安装成功！{RESET}')
                    clear_screen()
                    return True
                except Exception:
                    print(f'{YELLOW}[!] apt 安装失败，尝试使用 pip...{RESET}')

            subprocess.check_call([sys.executable, '-m', 'pip', 'install', 'fonttools'])
            print(f'{GREEN}[+] fonttools 安装成功！{RESET}')
            clear_screen()
            return True
        except Exception as e:
            print(f'\n{RED}[!] 自动安装失败。{RESET}')
            if sys.platform == 'linux':
                print(f'{YELLOW}请手动运行: sudo apt install python3-fonttools{RESET}')
            else:
                print(f'{YELLOW}请手动运行: pip install fonttools{RESET}')
            print(f'错误信息: {e}')
            return False


def load_ttfont():
    """按需导入 TTFont，缺失时给出可读提示（改字体才需要该依赖）。"""
    try:
        from fontTools.ttLib import TTFont
        return TTFont
    except ImportError:
        raise ToolError('缺少 fonttools 依赖，无法修改字体。请先运行: pip install fonttools')


# 交互按键
try:
    if sys.platform == 'win32':
        import msvcrt

        def get_key():
            ch = msvcrt.getch()
            if ch in [b'\x00', b'\xe0']:
                ch = msvcrt.getch()
                return ch
            return ch

        KEY_UP = b'H'
        KEY_DOWN = b'P'
        KEY_SPACE = b' '
        KEY_ENTER = b'\r'
    else:
        import termios
        import tty

        def get_key():
            fd = sys.stdin.fileno()
            old_settings = termios.tcgetattr(fd)
            try:
                tty.setraw(fd)
                ch = sys.stdin.read(1)
                if ch == '\x1b':
                    ch = sys.stdin.read(2)
                    return ch
                return ch
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

        KEY_UP = '[A'
        KEY_DOWN = '[B'
        KEY_SPACE = ' '
        KEY_ENTER = '\r'
except ImportError:
    pass


def align(n):
    return (n + 15) & ~15


# ============================ RomFS 核心逻辑 ============================
def get_romfs_entries(data):
    entries = {}
    if data[:8] != b'-rom1fs-':
        return None
    pos = 16
    while pos < len(data) and data[pos] != 0:
        pos += 1
    pos = align(pos + 1)
    stack = [(pos, '')]
    processed_offsets = set()
    while stack:
        offset, prefix = stack.pop()
        if offset in processed_offsets or offset >= len(data):
            continue
        processed_offsets.add(offset)
        h = data[offset:offset + 16]
        if len(h) < 16:
            continue
        next_off_raw, spec, size, _ = struct.unpack('>IIII', h)
        next_off = next_off_raw & ~15
        type_bits = next_off_raw & 7
        name_end = data.find(b'\0', offset + 16)
        if name_end < 0:
            continue
        name = data[offset + 16:name_end].decode('utf-8', 'replace')
        data_off = align(name_end + 1)
        if name not in ('.', '..'):
            full_path = f'{prefix}/{name}'.lstrip('/')
            if type_bits == 1:
                if spec != 0:
                    stack.append((spec, full_path))
            else:
                entries[full_path] = data[data_off:data_off + size]
        if next_off != 0:
            stack.append((next_off, prefix))
    return entries


def extract_romfs_file(romfs, target_suffix):
    """按后缀从 -rom1fs- 镜像中提取单个文件（命中即返回，不展开整包）。"""
    if romfs[:8] != b'-rom1fs-':
        raise ToolError('RomFS magic 无效')
    root_off = (romfs.index(b'\x00', 16) + 16) & ~15

    def walk(pos, prefix=''):
        while pos:
            next_hdr, spec, size, _ = struct.unpack_from('>IIII', romfs, pos)
            ftype = next_hdr & 7
            nxt = next_hdr & ~15
            name_end = romfs.index(b'\x00', pos + 16)
            name = romfs[pos + 16:name_end].decode('utf-8', 'replace')
            data_off = (name_end + 16) & ~15
            full = f'{prefix}/{name}' if prefix else name
            if name not in ('.', '..'):
                if ftype == 1:
                    found = walk(spec, full)
                    if found is not None:
                        return found
                elif ftype == 2 and full.endswith(target_suffix):
                    return full, romfs[data_off:data_off + size]
            pos = nxt
        return None

    res = walk(root_off)
    if res is None:
        raise ToolError(f'RomFS 内未找到 {target_suffix}')
    return res


def build_romfs(files_dict, volume_name):
    data = bytearray(b'-rom1fs-')
    data.extend(struct.pack('>I', 0))
    data.extend(struct.pack('>I', 0))
    vol_bytes = volume_name.encode('utf-8') + b'\0'
    header_size = align(16 + len(vol_bytes))
    data.extend(vol_bytes)
    data.extend(b'\0' * (header_size - len(data)))
    items = list(files_dict.items())
    for i, (path, content) in enumerate(items):
        is_last = (i == len(items) - 1)
        name_bytes = path.encode('utf-8') + b'\0'
        h_len = align(16 + len(name_bytes))
        curr_off = len(data)
        next_off = 0 if is_last else (curr_off + h_len + align(len(content)))
        data.extend(struct.pack('>IIII', (next_off | 2), 0, len(content), 0))
        data.extend(name_bytes)
        data.extend(b'\0' * (h_len - 16 - len(name_bytes)))
        data.extend(content)
        data.extend(b'\0' * (align(len(content)) - len(content)))
    struct.pack_into('>I', data, 8, len(data))
    return data


# ============================ 字体处理逻辑 ============================
def modify_font_metadata(font_data, family_name, subfamily_name):
    TTFont = load_ttfont()
    font_file = io.BytesIO(font_data)
    font = TTFont(font_file)
    name_table = font['name']
    full_name = f'{family_name} {subfamily_name}'
    ps_name = f"{family_name.replace(' ', '')}-{subfamily_name.replace(' ', '')}"
    for record in name_table.names:
        if record.nameID == 1:
            record.string = family_name.encode(record.getEncoding())
        elif record.nameID == 2:
            record.string = subfamily_name.encode(record.getEncoding())
        elif record.nameID == 4:
            record.string = full_name.encode(record.getEncoding())
        elif record.nameID == 6:
            record.string = ps_name.encode(record.getEncoding())
        elif record.nameID == 16:
            record.string = family_name.encode(record.getEncoding())
        elif record.nameID == 17:
            record.string = subfamily_name.encode(record.getEncoding())
    out_file = io.BytesIO()
    font.save(out_file)
    return out_file.getvalue()


# ============================ 补丁逻辑 ============================
def _hex_window(buf, off, span=8):
    lo = max(0, off - span)
    hi = min(len(buf), off + span)
    return f'[{lo:#x}] {buf[lo:hi].hex()}'


def _brief(b):
    """长字节串只显示首尾，避免刷屏。"""
    if len(b) <= 8:
        return b.hex(' ')
    return f'{b[:4].hex(" ")} … {b[-2:].hex(" ")}（{len(b)}B）'


def apply_anchor(buf, off, expect_hex, repl_hex, label):
    """单锚点补丁：返回 (是否改动, 说明)。已应用则跳过；不匹配则抛错。"""
    expect = bytes.fromhex(expect_hex)
    repl = bytes.fromhex(repl_hex) if repl_hex else b''
    cur = bytes(buf[off:off + len(expect)])

    if not repl:
        if cur != expect:
            raise PatchError(
                f'[{label}] 校验失败，偏移 {off:#x}（VA {BASE_ADDR + off:#08x}）\n'
                f'  期望 {expect.hex(" ")}\n  实际 {cur.hex(" ")}\n  附近：{_hex_window(buf, off)}')
        return False, f'  - {label}: 锚点校验通过（无需修改）'

    if cur == expect:
        buf[off:off + len(repl)] = repl
        return True, (f'  - {label}: off={off:#x} (VA {BASE_ADDR + off:#08x}) '
                      f'{_brief(cur[:len(repl)])} -> {_brief(repl)}')

    if cur[:len(repl)] == repl:
        return False, f'  - {label}: 已是目标状态，跳过'

    raise PatchError(
        f'[{label}] 锚点不匹配，偏移 {off:#x}（VA {BASE_ADDR + off:#08x}）\n'
        f'  期望 {expect.hex(" ")}\n  实际 {cur.hex(" ")}\n  附近：{_hex_window(buf, off)}\n'
        f'{YELLOW}固件版本不匹配或该处已被其它工具修改，已中止。{RESET}')


def _entry_matches(entry, template):
    """比较菜单条目，忽略 0x0C 处的 sub_id（0x35/0x37/0x38 会被直连补丁改写）。"""
    if len(entry) != MENU_ENTRY_SIZE:
        return False
    a, b = bytearray(entry), bytearray(template)
    a[0x0C:0x10] = b'\x00' * 4
    b[0x0C:0x10] = b'\x00' * 4
    return bytes(a) == bytes(b)


def _hr_entry_offset(buf):
    """心率广播条目在菜单表中的当前偏移（兼容已置顶/未置顶两种状态）。"""
    e0 = bytes(buf[MENU_TABLE_OFF:MENU_TABLE_OFF + MENU_ENTRY_SIZE])
    return MENU_TABLE_OFF if _entry_matches(e0, MENU_ENTRY_6_EXPECT) else MENU_TABLE_OFF + 6 * MENU_ENTRY_SIZE


def apply_hr_broadcast_top(buf):
    e0_off = MENU_TABLE_OFF
    e6_off = MENU_TABLE_OFF + 6 * MENU_ENTRY_SIZE
    e0 = bytes(buf[e0_off:e0_off + MENU_ENTRY_SIZE])
    e6 = bytes(buf[e6_off:e6_off + MENU_ENTRY_SIZE])

    if _entry_matches(e0, MENU_ENTRY_6_EXPECT):
        return False, '  - 设置菜单置顶: 已是目标状态，跳过'
    if not _entry_matches(e0, MENU_ENTRY_0_EXPECT) or not _entry_matches(e6, MENU_ENTRY_6_EXPECT):
        raise PatchError(
            f'[hr-broadcast-top] 菜单表不匹配：\n'
            f'  [0] @{e0_off:#x} 实际 {e0.hex()}\n'
            f'  [6] @{e6_off:#x} 实际 {e6.hex()}')

    span_end = e6_off + MENU_ENTRY_SIZE
    shifted = bytes(buf[e0_off:e6_off])
    buf[e0_off:e0_off + MENU_ENTRY_SIZE] = e6
    buf[e0_off + MENU_ENTRY_SIZE:span_end] = shifted
    return True, (f'  - 设置菜单置顶: 心率广播 [6] -> [0]，'
                  f'off={e0_off:#x}..{span_end:#x}（{span_end - e0_off} 字节轮转）')


def _apply_patch_item(key, ap):
    """应用单个补丁条目，返回 (是否改动, 说明)。锚点不符时抛 PatchError。"""
    if key == 'hr_broadcast_top':
        return apply_hr_broadcast_top(ap)
    if key == 'hr_broadcast_direct':
        off = _hr_entry_offset(ap) + 0x0C
        return apply_anchor(ap, off, '37000000', '38000000',
                            '心率广播跳过二次确认 (0x00160037 -> 0x00160038)')

    changed = False
    applied = []
    for off, expect_hex, repl_hex, label in ANCHOR_PATCHES[key][1]:
        cc, nn = apply_anchor(ap, off, expect_hex, repl_hex, label)
        changed = changed or cc
        if cc:
            applied.append(nn)
    if changed:
        return True, '\n'.join(applied)
    return False, f'  - {PATCH_TITLES[key]}: 已是目标状态，跳过'


def transform_firmware_patches(keys, report=None):
    """返回 transform(ap: bytearray) -> (changed, notes)。

    每个补丁条目独立原子应用：某一项锚点不匹配时整体回滚该项、记入失败并继续，
    不影响其它补丁；最终由任务报告汇总。
    """
    keys = set(keys)

    def transform(ap, log=print):
        if len(ap) != EXPECTED_AP_SIZE:
            log(f'{YELLOW}[!] vela_ap.bin 大小异常：{len(ap)}（官方为 {EXPECTED_AP_SIZE}），按锚点逐项校验。{RESET}')
        sha = hashlib.sha256(ap).hexdigest()
        if sha != EXPECTED_AP_SHA256:
            log(f'{YELLOW}[!] 非官方原版 vela_ap.bin（sha256 {sha[:16]}...），按锚点逐项校验。{RESET}')

        notes = []
        changed = False
        ok_n = skip_n = fail_n = 0
        for key in PATCH_ORDER:
            if key not in keys:
                continue
            snapshot = bytes(ap)
            try:
                c, note = _apply_patch_item(key, ap)
            except PatchError as e:
                ap[:] = snapshot
                fail_n += 1
                notes.append(f'{RED}[失败]{RESET} {PATCH_TITLES[key]}')
                log(f'{RED}[!] {PATCH_TITLES[key]} 失败：{_first_line(e)}{RESET}')
                if report:
                    report.fail(PATCH_TITLES[key], _first_line(e))
                continue
            changed = changed or c
            notes.append(note)
            if c:
                ok_n += 1
                log(note)
                if report:
                    report.ok(PATCH_TITLES[key])
            else:
                skip_n += 1
                log(note)
                if report:
                    report.skip(PATCH_TITLES[key], '已是目标状态')

        if len(ap) != EXPECTED_AP_SIZE:
            raise PatchError('补丁后 vela_ap.bin 大小发生变化，已中止。')

        if report:
            summary = f'应用 {ok_n} 项 / 跳过 {skip_n} 项 / 失败 {fail_n} 项（共 {len(keys)} 项）'
            if ok_n:
                report.ok('固件补丁写入', summary)
            elif not fail_n:
                report.skip('固件补丁写入', summary)
        return changed, notes

    return transform


def _first_line(exc):
    text = str(exc).strip()
    return text.splitlines()[0] if text else repr(exc)


def _clone_info(info):
    zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
    zi.compress_type = info.compress_type
    zi._compresslevel = COMPRESS_LEVEL
    zi.external_attr = info.external_attr
    zi.internal_attr = info.internal_attr
    zi.create_system = info.create_system
    return zi


def verify_zip_untouched(src, dst):
    """写盘后校验：条目集合一致，除 vela_ap.bin 外逐文件 CRC/大小不变。"""
    with zipfile.ZipFile(src) as za, zipfile.ZipFile(dst) as zb:
        ia = {i.filename: i for i in za.infolist()}
        ib = {i.filename: i for i in zb.infolist()}
        if set(ia) != set(ib):
            raise ToolError('输出包条目与原始包不一致')
        for name, info_a in ia.items():
            info_b = ib[name]
            if name == AP_NAME:
                if info_b.file_size != info_a.file_size:
                    raise ToolError(f'{AP_NAME} 大小被改变')
                if info_b.CRC == info_a.CRC:
                    raise ToolError(f'{AP_NAME} 未发生变化（没有补丁被应用？）')
                continue
            if info_b.file_size != info_a.file_size or info_b.CRC != info_a.CRC:
                raise ToolError(f'非目标文件被意外修改: {name}')


def patch_zip_with(src, dst, transform, report=None, log=print):
    """不解包，直接在 zip 层级替换 vela_ap.bin，保留条目顺序与元数据。"""
    with zipfile.ZipFile(src) as zin:
        if AP_NAME not in zin.namelist():
            raise ToolError(f'{src} 中未找到 {AP_NAME}，可能不是 REDMI Watch 5 eSIM 固件。')

        ap = bytearray(zin.read(AP_NAME))
        before = hashlib.sha256(ap).hexdigest()
        changed, _ = transform(ap, log)
        if not changed:
            if report and report.failed:
                raise ToolError('所选补丁全部失败，未生成固件。')
            raise ToolError('所选补丁均已处于目标状态，未生成新文件。')
        after = hashlib.sha256(ap).hexdigest()

        with zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED, compresslevel=COMPRESS_LEVEL) as zout:
            for info in zin.infolist():
                if info.filename == AP_NAME:
                    zout.writestr(_clone_info(info), bytes(ap))
                elif info.is_dir():
                    zout.writestr(_clone_info(info), b'')
                else:
                    with zin.open(info) as fsrc, zout.open(_clone_info(info), 'w') as fdst:
                        shutil.copyfileobj(fsrc, fdst, 1024 * 1024)

    log(f'[*] {AP_NAME} sha256 {before[:16]}... -> {after[:16]}...')
    verify_zip_untouched(src, dst)
    log(f'{GREEN}[+] 校验通过：仅 {AP_NAME} 变化，其余文件逐字节一致。{RESET}')
    if report:
        report.ok('输出固件打包', os.path.basename(dst))
        report.ok('输出包完整性校验', '仅 vela_ap.bin 变化，其余文件逐字节一致')
    return True


# ============================ 活力骑行表盘 ============================
WF_MAGIC = 0x1234A55A
RLE_MAGIC = 0x5AA521E0
COMPASS_JUMP_CODE = 0x11870001  # 0x10070001 | (0x18 << 20)，补丁固件会重定向到心率广播
VITAL_FLOW_SUFFIX = '120917345946/resource.bin'
VITAL_FLOW_TITLE_OFF = 0x3858
VITAL_FLOW_OLD_TITLE = (
    b'\x07\x00\x00\x00\x00\x00\x00\x00\x0a\x00\x00\x00\x0c\x00\x00\x00\x0c\x00\x00\x00'
    + b'Vital flow'
    + '活力跃动'.encode('utf-8')
    + '活力躍動'.encode('utf-8')
)
VITAL_FLOW_NEW_TITLE = (
    b'\x07\x00\x00\x00\x00\x00\x00\x00\x0a\x00\x00\x00\x0c\x00\x00\x00\x0c\x00\x00\x00'
    + b'Vital Bike'
    + '活力骑行'.encode('utf-8')
    + '活力騎行'.encode('utf-8')
)


def rle_decompress(buf):
    magic, hdr = struct.unpack_from('<II', buf, 0)
    if magic != RLE_MAGIC:
        raise ToolError(f'RLE magic 错误 0x{magic:08x}')
    blk = hdr & 0x0F
    out_len = (hdr >> 4) & 0xFFFFFF
    out = bytearray()
    i = 8
    while i < len(buf) and len(out) < out_len:
        ctrl = buf[i]
        i += 1
        if ctrl & 0x80:
            n = (ctrl & 0x7F) * blk
            out.extend(buf[i:i + n])
            i += n
        else:
            px = buf[i:i + blk]
            i += blk
            out.extend(px * ctrl)
    if len(out) != out_len:
        raise ToolError(f'RLE 解压得到 {len(out)} 字节，期望 {out_len}')
    return bytes(out)


def rle_compress(raw):
    out = bytearray(struct.pack('<II', RLE_MAGIC, (len(raw) << 4) | 1))
    n = len(raw)
    i = 0
    while i < n:
        b = raw[i]
        run = 1
        while i + run < n and run < 127 and raw[i + run] == b:
            run += 1
        if run >= 3:
            out.append(run)
            out.append(b)
            i += run
            continue
        lit_start = i
        i += 1
        while i < n and (i - lit_start) < 127:
            if i + 2 < n and raw[i] == raw[i + 1] == raw[i + 2]:
                break
            i += 1
        lit = raw[lit_start:i]
        out.append(0x80 | len(lit))
        out.extend(lit)

    compressed = bytes(out)
    if rle_decompress(compressed) != raw:
        raise ToolError('RLE 编解码往返校验失败')
    return compressed


def decode_i8_rgba(record_bytes):
    """把 cf=0x10 (LV_COLOR_FORMAT_I8) 图像记录解码为 RGBA。"""
    cf, fl, _, w, h, dlen = struct.unpack_from('<BBHHHI', record_bytes, 0)
    if cf != 0x10:
        raise ToolError(f'预期 cf=0x10 (I8)，实际 0x{cf:02x}')
    payload = record_bytes[12:12 + dlen]
    is_rle = ((fl >> 2) & 0x7) == 1
    raw = rle_decompress(payload) if is_rle else payload
    if len(raw) != 1024 + w * h:
        raise ToolError(f'I8 数据长度异常 {len(raw)}（{w}x{h}）')
    pal = [struct.unpack_from('<BBBB', raw, idx * 4) for idx in range(256)]
    indices = raw[1024:1024 + w * h]
    rgba = [(pal[p][2], pal[p][1], pal[p][0], pal[p][3]) for p in indices]
    return w, h, rgba


def encode_i8_rle(w, h, rgb, alpha_bytes):
    """把 alpha 蒙版 + 纯色编码为 cf=0x10 fl=0x04 RLE 图像记录。"""
    if len(alpha_bytes) != w * h:
        raise ToolError(f'alpha 尺寸 {len(alpha_bytes)} != {w}*{h}')
    r, g, b = rgb
    palette = bytearray(1024)
    for idx in range(256):
        struct.pack_into('<BBBB', palette, idx * 4, b, g, r, idx)
    raw = bytes(palette) + alpha_bytes
    rle_payload = rle_compress(raw)
    hdr = struct.pack('<BBHHHI', 0x10, 0x04, 0, w, h, len(rle_payload))
    return hdr + rle_payload


def _dist_segment(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom == 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / denom
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _dist_ring(px, py, cx, cy, radius):
    return abs(math.hypot(px - cx, py - cy) - radius)


def render_bicycle_alpha(size):
    """渲染 (size x size) 公路自行车 alpha 蒙版（4x4 超采样抗锯齿）。"""
    ss = 4
    inv_ss = 1.0 / ss
    inv_size = 1.0 / size
    aa_px = 0.45 * inv_size
    stroke_scale = 1.18 if size <= 42 else 1.0
    w_wheel = 0.032 * stroke_scale
    w_frame = 0.030 * stroke_scale
    w_bar = 0.027 * stroke_scale
    r_wheel = 0.185
    r_hub = 0.042 * stroke_scale

    rw_x, rw_y = 0.220, 0.720
    fw_x, fw_y = 0.780, 0.720
    bb_x, bb_y = 0.455, 0.705
    sc_x, sc_y = 0.365, 0.430
    ht_x, ht_y = 0.635, 0.370
    hc_x, hc_y = 0.655, 0.445

    segments = [
        (rw_x, rw_y, bb_x, bb_y, w_frame * 0.92),
        (rw_x, rw_y, sc_x, sc_y, w_frame * 0.92),
        (bb_x, bb_y, sc_x, sc_y, w_frame),
        (bb_x, bb_y, hc_x, hc_y, w_frame),
        (sc_x, sc_y, ht_x, ht_y, w_frame),
        (ht_x, ht_y, fw_x, fw_y, w_frame),
        (sc_x, sc_y, 0.330, 0.305, w_bar),
        (0.260, 0.300, 0.405, 0.300, w_bar * 1.15),
        (ht_x, ht_y, 0.612, 0.265, w_bar),
        (0.612, 0.265, 0.720, 0.265, w_bar),
        (0.720, 0.265, 0.780, 0.305, w_bar),
        (0.780, 0.305, 0.775, 0.365, w_bar),
        (0.775, 0.365, 0.715, 0.382, w_bar),
    ]

    out = bytearray(size * size)
    for py_i in range(size):
        for px_i in range(size):
            acc = 0.0
            for sy in range(ss):
                ny = (py_i + (sy + 0.5) * inv_ss) * inv_size
                for sx in range(ss):
                    nx = (px_i + (sx + 0.5) * inv_ss) * inv_size
                    d = min(
                        _dist_ring(nx, ny, rw_x, rw_y, r_wheel) - w_wheel,
                        _dist_ring(nx, ny, fw_x, fw_y, r_wheel) - w_wheel,
                        math.hypot(nx - rw_x, ny - rw_y) - r_hub * 0.75,
                        math.hypot(nx - fw_x, ny - fw_y) - r_hub * 0.75,
                        math.hypot(nx - bb_x, ny - bb_y) - r_hub,
                    )
                    for ax, ay, bx, by, hw in segments:
                        sd = _dist_segment(nx, ny, ax, ay, bx, by) - hw
                        if sd < d:
                            d = sd
                    if d <= -aa_px:
                        cov = 1.0
                    elif d >= aa_px:
                        cov = 0.0
                    else:
                        cov = 0.5 - 0.5 * (d / aa_px)
                    acc += cov
            alpha = int(round((acc / (ss * ss)) * 255.0))
            out[py_i * size + px_i] = max(0, min(255, alpha))
    return bytes(out)


def find_style_markers(buf):
    markers = []
    limit = min(len(buf), 0x2000)
    for o in range(0x60, limit, 4):
        if struct.unpack_from('<I', buf, o)[0] == 0x80000000:
            markers.append(o)
    return markers


def parse_section_table(buf, count, off):
    return [struct.unpack_from('<IIII', buf, off + i * 16) for i in range(count)]


def detect_theme_style(buf, sec2_entries, sec9_entries):
    """从既有 60 字节图标快捷方式推断主题色与图标尺寸。"""
    img_map = {uid: (foff, flen) for uid, _, foff, flen in sec2_entries}
    for _, _, foff, flen in sec9_entries:
        if flen == 60:
            img1_uid, _, _, img2_uid, hi_uid, w2, h2 = struct.unpack_from('<IIIIIHH', buf, foff + 36)
            if img2_uid in img_map and img1_uid in img_map:
                o1, _ = img_map[img1_uid]
                o2, l2 = img_map[img2_uid]
                cf1, _, _, w1, h1, _ = struct.unpack_from('<BBHHHI', buf, o1)
                _, _, rgba = decode_i8_rgba(buf[o2:o2 + l2])
                opaque_rgb = [(r, g, b) for r, g, b, a in rgba if a >= 220]
                if not opaque_rgb:
                    opaque_rgb = [(r, g, b) for r, g, b, a in rgba if a >= 128]
                rgb = Counter(opaque_rgb).most_common(1)[0][0]
                return rgb, w1, h1, hi_uid
    raise ToolError('未找到可推断主题色的 60 字节图标快捷方式')


def align4(buf):
    rem = len(buf) & 3
    if rem:
        buf.extend(b'\x00' * (4 - rem))


def patch_watchface(raw_wf, new_id, new_label, jump_code=COMPASS_JUMP_CODE, slot_pos=1, update_title=True):
    """为全部可编辑样式追加「指南针 → 心率广播」骑行快捷方式，不移动既有偏移。"""
    if struct.unpack_from('<I', raw_wf, 0)[0] != WF_MAGIC:
        raise ToolError('表盘文件 magic 无效（期望 0x1234a55a）')

    buf = bytearray(raw_wf)

    if new_id is not None:
        id_bytes = new_id.encode('ascii')
        if len(id_bytes) >= 64:
            raise ToolError('表盘 ID 过长（最多 63 字节）')
        buf[0x28:0x28 + 64] = id_bytes + b'\x00' * (64 - len(id_bytes))

    title_updated = False
    if update_title and len(buf) >= VITAL_FLOW_TITLE_OFF + len(VITAL_FLOW_OLD_TITLE):
        seg = bytes(buf[VITAL_FLOW_TITLE_OFF:VITAL_FLOW_TITLE_OFF + len(VITAL_FLOW_OLD_TITLE)])
        if seg == VITAL_FLOW_OLD_TITLE:
            buf[VITAL_FLOW_TITLE_OFF:VITAL_FLOW_TITLE_OFF + len(VITAL_FLOW_NEW_TITLE)] = VITAL_FLOW_NEW_TITLE
            title_updated = True

    label_bytes = new_label.encode('utf-8')
    if len(label_bytes) > 35:
        raise ToolError('控件标签过长（最多 35 UTF-8 字节）')
    label_field = label_bytes + b'\x00' * (36 - len(label_bytes))

    markers = find_style_markers(buf)
    if not markers:
        raise ToolError('未找到样式头')

    max_sec2_uid = 0x02000000
    max_sec9_uid = 0x09000000
    styles = []
    for mo in markers:
        secs = [struct.unpack_from('<II', buf, mo + 8 + i * 8) for i in range(10)]
        styles.append((mo, secs))
        c2, o2 = secs[2]
        c9, o9 = secs[9]
        if c2:
            for uid, _, _, _ in parse_section_table(buf, c2, o2):
                if uid > max_sec2_uid:
                    max_sec2_uid = uid
        if c9:
            for uid, _, _, _ in parse_section_table(buf, c9, o9):
                if uid > max_sec9_uid:
                    max_sec9_uid = uid

    next_sec2_uid = max_sec2_uid + 1
    next_sec9_uid = max_sec9_uid + 1

    alpha_cache = {}
    summary_styles = []

    for s_idx, (mo, secs) in enumerate(styles):
        c2, o2 = secs[2]
        c8, o8 = secs[8]
        c9, o9 = secs[9]
        if c8 == 0 or c9 == 0:
            continue

        sec2_entries = parse_section_table(buf, c2, o2)
        sec8_entries = parse_section_table(buf, c8, o8)
        sec9_entries = parse_section_table(buf, c9, o9)

        rgb, _, _, hi_uid = detect_theme_style(buf, sec2_entries, sec9_entries)
        img_map = {uid: (foff, flen) for uid, _, foff, flen in sec2_entries}
        w1, h1, w2, h2 = 38, 38, 56, 56
        for _, _, foff, flen in sec9_entries:
            if flen == 60:
                i1, _, _, i2, _, sw2, sh2 = struct.unpack_from('<IIIIIHH', buf, foff + 36)
                if i1 in img_map and i2 in img_map:
                    _, _, _, w1, h1, _ = struct.unpack_from('<BBHHHI', buf, img_map[i1][0])
                    _, _, _, w2, h2, _ = struct.unpack_from('<BBHHHI', buf, img_map[i2][0])
                    break

        for sz in (w1, w2):
            if sz not in alpha_cache:
                alpha_cache[sz] = render_bicycle_alpha(sz)

        align4(buf)
        img1_uid = next_sec2_uid
        next_sec2_uid += 1
        img1_rec = encode_i8_rle(w1, h1, rgb, alpha_cache[w1])
        img1_off = len(buf)
        buf.extend(img1_rec)

        align4(buf)
        img2_uid = next_sec2_uid
        next_sec2_uid += 1
        img2_rec = encode_i8_rle(w2, h2, rgb, alpha_cache[w2])
        img2_off = len(buf)
        buf.extend(img2_rec)

        align4(buf)
        choice_uid = next_sec9_uid
        next_sec9_uid += 1
        choice_rec = label_field + struct.pack('<IIIIIHH', img1_uid, jump_code, 0, img2_uid, hi_uid, w2, h2)
        choice_off = len(buf)
        buf.extend(choice_rec)

        new_sec8_entries = []
        for s8_uid, s8_res, s8_off, s8_len in sec8_entries:
            vals = list(struct.unpack_from(f'<{s8_len // 4}I', buf, s8_off))
            cnt = vals[0]
            items = vals[1:1 + cnt]
            if choice_uid not in items:
                items.insert(min(slot_pos, len(items)), choice_uid)
            align4(buf)
            new_s8_off = len(buf)
            new_payload = struct.pack(f'<{1 + len(items)}I', len(items), *items)
            buf.extend(new_payload)
            new_sec8_entries.append((s8_uid, s8_res, new_s8_off, len(new_payload)))

        new_sec2_entries = sorted(
            sec2_entries + [(img1_uid, 0, img1_off, len(img1_rec)), (img2_uid, 0, img2_off, len(img2_rec))],
            key=lambda x: x[0])
        new_sec8_entries = sorted(new_sec8_entries, key=lambda x: x[0])
        new_sec9_entries = sorted(sec9_entries + [(choice_uid, 0, choice_off, 60)], key=lambda x: x[0])

        align4(buf)
        new_o2 = len(buf)
        for row in new_sec2_entries:
            buf.extend(struct.pack('<IIII', *row))
        new_o8 = len(buf)
        for row in new_sec8_entries:
            buf.extend(struct.pack('<IIII', *row))
        new_o9 = len(buf)
        for row in new_sec9_entries:
            buf.extend(struct.pack('<IIII', *row))

        struct.pack_into('<II', buf, mo + 8 + 2 * 8, len(new_sec2_entries), new_o2)
        struct.pack_into('<II', buf, mo + 8 + 8 * 8, len(new_sec8_entries), new_o8)
        struct.pack_into('<II', buf, mo + 8 + 9 * 8, len(new_sec9_entries), new_o9)

        summary_styles.append({
            'style_idx': s_idx,
            'marker_off': mo,
            'rgb': rgb,
            'img1_uid': img1_uid,
            'img2_uid': img2_uid,
            'choice_uid': choice_uid,
            'slots': len(new_sec8_entries),
            'choices_per_slot': len(items),
        })

    if not summary_styles:
        raise ToolError('没有可编辑的样式（sec[8]/sec[9] 缺失）')

    info = {
        'orig_size': len(raw_wf),
        'new_size': len(buf),
        'title_updated': title_updated,
        'styles_patched': summary_styles,
    }
    return bytes(buf), info


def verify_patched_watchface(patched_wf, expected_id, jump_code, expected_label):
    """校验表头、索引表有序性、越界、RLE 图标与槽位插入。"""
    if struct.unpack_from('<I', patched_wf, 0)[0] != WF_MAGIC:
        raise ToolError('表盘 magic 校验失败')
    wf_id = patched_wf[0x28:0x28 + 64].split(b'\x00', 1)[0].decode('ascii')
    if expected_id is not None and wf_id != expected_id:
        raise ToolError(f'表盘 ID 不符：{wf_id} != {expected_id}')

    markers = find_style_markers(patched_wf)
    if not markers:
        raise ToolError('样式表校验失败')
    normal_count = 0
    for s_idx, mo in enumerate(markers):
        secs = [struct.unpack_from('<II', patched_wf, mo + 8 + i * 8) for i in range(10)]
        for sec_idx, (cnt, off) in enumerate(secs):
            if off + cnt * 16 > len(patched_wf):
                raise ToolError(f'style[{s_idx}] sec[{sec_idx}] 越界')
            tbl = parse_section_table(patched_wf, cnt, off)
            uids = [row[0] for row in tbl]
            if uids != sorted(uids):
                raise ToolError(f'style[{s_idx}] sec[{sec_idx}] 索引未排序')
            if len(uids) != len(set(uids)):
                raise ToolError(f'style[{s_idx}] sec[{sec_idx}] UID 重复')
            for uid, _, foff, flen in tbl:
                if foff + flen > len(patched_wf):
                    raise ToolError(f'UID 0x{uid:08x} 越界')

        c2, o2 = secs[2]
        c8, o8 = secs[8]
        c9, o9 = secs[9]
        if c8 == 0:
            continue
        normal_count += 1
        img_map = {uid: (foff, flen) for uid, _, foff, flen in parse_section_table(patched_wf, c2, o2)}
        matching = []
        for uid, _, foff, flen in parse_section_table(patched_wf, c9, o9):
            if flen == 60:
                lbl = patched_wf[foff:foff + 36].split(b'\x00', 1)[0].decode('utf-8', 'replace')
                i1, jmp, _, i2, hi, w, h = struct.unpack_from('<IIIIIHH', patched_wf, foff + 36)
                if jmp == jump_code and lbl == expected_label:
                    matching.append((uid, i1, i2, hi, w, h))
        if len(matching) != 1:
            raise ToolError(f'style[{s_idx}] 中匹配的快捷方式数量为 {len(matching)}（期望 1）')
        new_uid, i1, i2, hi, w, h = matching[0]
        if not (i1 in img_map and i2 in img_map and hi in img_map):
            raise ToolError(f'style[{s_idx}] 图标 UID 未登记')
        w1, h1, _ = decode_i8_rgba(patched_wf[img_map[i1][0]:img_map[i1][0] + img_map[i1][1]])
        w2, h2, _ = decode_i8_rgba(patched_wf[img_map[i2][0]:img_map[i2][0] + img_map[i2][1]])
        if (w2, h2) != (w, h) or w1 <= 0:
            raise ToolError(f'style[{s_idx}] 图标尺寸不一致')
        for s8_uid, _, s8_off, s8_len in parse_section_table(patched_wf, c8, o8):
            vals = struct.unpack_from(f'<{s8_len // 4}I', patched_wf, s8_off)
            if vals[0] * 4 + 4 != s8_len:
                raise ToolError(f'slot 0x{s8_uid:08x} 长度异常')
            if new_uid not in vals[1:]:
                raise ToolError(f'slot 0x{s8_uid:08x} 未插入新控件')

    if normal_count == 0:
        raise ToolError('未校验到任何可编辑样式')


# ============================ 交互与路径 ============================
def get_input_path(prompt):
    return input(prompt).strip().strip('"').strip("'")


def ask_yes_no(prompt, default=False):
    suffix = '[Y/n]' if default else '[y/N]'
    ans = input(f'{prompt} {suffix}: ').strip().lower()
    if not ans:
        return default
    return ans in ('y', 'yes', '是', '1')


def resolve_output_dir(zip_path):
    out_dir = OUTPUT_DIR or os.path.dirname(os.path.abspath(zip_path))
    os.makedirs(out_dir, exist_ok=True)
    return out_dir


def unique_path(path):
    """避免覆盖已有输出文件。"""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    index = 2
    while os.path.exists(f'{base}_{index}{ext}'):
        index += 1
    return f'{base}_{index}{ext}'


def create_unique_export_dir(zip_path):
    """在固件同级目录创建不覆盖已有内容的快应用导出目录。"""
    firmware_name = os.path.splitext(os.path.basename(zip_path))[0]
    parent_dir = resolve_output_dir(zip_path)
    base_dir = os.path.join(parent_dir, f'{firmware_name}_vela_quickapp_rpk')
    export_dir = base_dir
    suffix = 2
    while os.path.exists(export_dir):
        export_dir = f'{base_dir}_{suffix}'
        suffix += 1
    os.makedirs(export_dir)
    return export_dir


def export_all_rpks(all_files, zip_path):
    """导出 ROMFS 中的全部 RPK，并保留其分区内目录结构。"""
    rpk_files = sorted(
        path for path in all_files
        if path.replace('\\', '/').lower().endswith('.rpk')
    )
    if not rpk_files:
        return None, []

    export_dir = create_unique_export_dir(zip_path)
    export_root = os.path.abspath(export_dir)

    try:
        for path in rpk_files:
            relative_path = path.replace('\\', '/').lstrip('/')
            output_path = os.path.abspath(os.path.join(export_root, *relative_path.split('/')))
            if os.path.commonpath([export_root, output_path]) != export_root:
                raise ValueError(f'RPK 路径不安全: {path}')
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            with open(output_path, 'wb') as output_file:
                output_file.write(all_files[path])
    except Exception:
        shutil.rmtree(export_dir, ignore_errors=True)
        raise

    return export_dir, rpk_files


def _viewport(total, current, max_rows):
    """计算滚动视口 (start, rows)。"""
    window = min(max_rows, total)
    start = 0
    if total > window:
        start = max(0, min(current - window // 2, total - window))
    return start, window


def interactive_select_apps(app_list):
    """交互式选择要保留的快应用"""
    selected_indices = []  # 默认一个都不选 (即默认全部删除)
    current_index = 0
    total = len(app_list)

    banner_lines = [
        '=' * 80,
        f'{BOLD}固件修改计划 - REDMI Watch 5 eSIM 固件修改工具 (All in One){RESET}',
        '-' * 80,
        f'{RED}【警告】{RESET}',
        f'{RED}本脚本仅适用于 .zip 格式的 REDMI Watch 5 eSIM OTA 更新包，请勿使用其它机型的固件包尝试。{RESET}',
        f'{RED}修改固件有风险。{RESET}',
        f'{RED}作者不对使用本工具造成的设备故障负责。{RESET}',
        '=' * 80,
        f'\n{BOLD}请选择要【保留】的快应用（使用 ↑↓ 键移动，空格键 选中/取消，回车键 确认）：{RESET}\n',
    ]
    banner_text = '\n'.join(banner_lines)

    while True:
        rows = max(5, shutil.get_terminal_size((80, 24)).lines - 12)
        start, window = _viewport(total, current_index, rows)

        output = ['\033[H\033[J', banner_text]
        if start > 0:
            output.append(f'  … 上方还有 {start} 项')
        for i in range(start, start + window):
            app = app_list[i]
            marker = '>' if i == current_index else ' '
            checkbox = '[-]' if i in selected_indices else '[ ]'
            if i == current_index:
                output.append(f'{YELLOW}{marker} {checkbox} {app}{RESET}')
            else:
                output.append(f'{marker} {checkbox} {app}')
        if start + window < total:
            output.append(f'  … 下方还有 {total - start - window} 项')
        output.append(f'\n  已选中 {len(selected_indices)} / {total} 项（未选中的将被删除）')

        sys.stdout.write('\n'.join(output) + '\n')
        sys.stdout.flush()

        key = get_key()
        if key == KEY_UP:
            current_index = (current_index - 1) % total
        elif key == KEY_DOWN:
            current_index = (current_index + 1) % total
        elif key == KEY_SPACE:
            if current_index in selected_indices:
                selected_indices.remove(current_index)
            else:
                selected_indices.append(current_index)
        elif key in [KEY_ENTER, '\n', b'\r']:
            clear_screen()
            print_banner()
            break

    return [app_list[i] for i in sorted(selected_indices)]


def interactive_select_patches(default_keys, title='固件补丁选择'):
    """按分类勾选固件补丁，返回按 PATCH_ORDER 排序的 key 列表。"""
    selected = [k for k in PATCH_ORDER if k in set(default_keys)]
    flat = list(PATCH_ORDER)
    current = 0
    total = len(flat)
    hint = '↑↓ 移动  空格 选中/取消  A 全选  N 清空  数字键 切换整组  回车 完成'

    while True:
        lines = ['\033[H\033[J',
                 '=' * 80,
                 f'{BOLD}{title}{RESET}',
                 '-' * 80,
                 f'{YELLOW}提示：仅适用于 {AP_NAME}（固件 3.110.078）；未勾选的补丁不会写入。{RESET}',
                 '=' * 80, '']
        for gi, (gname, keys) in enumerate(PATCH_GROUPS):
            mark = '◼' if all(k in selected for k in keys) else ('◻' if not any(k in selected for k in keys) else '◪')
            lines.append(f'{BOLD}[{gi + 1}] {gname}{RESET}  {mark}')
            for key in keys:
                idx = flat.index(key)
                cur = '>' if idx == current else ' '
                box = '[*]' if key in selected else '[ ]'
                text = f'    {box} {PATCH_TITLES[key]}'
                if idx == current:
                    lines.append(f'{YELLOW}{cur}{text}{RESET}')
                else:
                    lines.append(f'{cur}{text}')
            lines.append('')
        lines.append(f'  {hint}')
        lines.append(f'  已勾选 {len(selected)} / {total} 项')

        sys.stdout.write('\n'.join(lines) + '\n')
        sys.stdout.flush()

        k = get_key()
        if k == KEY_UP:
            current = (current - 1) % total
        elif k == KEY_DOWN:
            current = (current + 1) % total
        elif k == KEY_SPACE:
            key = flat[current]
            if key in selected:
                selected.remove(key)
            else:
                selected.append(key)
        elif k in (b'a', b'A'):
            selected = list(PATCH_ORDER)
        elif k in (b'n', b'N'):
            selected = []
        elif k in [b'1', b'2', b'3', b'4', b'5', b'6'] and len(PATCH_GROUPS) >= int(k):
            keys = PATCH_GROUPS[int(k) - 1][1]
            if all(x in selected for x in keys):
                selected = [x for x in selected if x not in keys]
            else:
                selected.extend(x for x in keys if x not in selected)
        elif k in [KEY_ENTER, '\n', b'\r']:
            clear_screen()
            print_banner()
            break

    chosen = set(selected)
    return [k for k in PATCH_ORDER if k in chosen]


# ============================ 各功能实现 ============================
def edit_quickapp_bin(path, keep=None, log=print):
    """删除未被保留的预装快应用并同步 rpk_info.json；keep=None 时现场交互选择。"""
    with open(path, 'rb') as f:
        raw_data = f.read()

    all_files = get_romfs_entries(raw_data)
    if all_files is None:
        raise ToolError(f'无法解析 {QUICKAPP_NAME}，文件损坏或格式不支持。')

    rpk_files = []
    for p in all_files.keys():
        if p.lower().endswith('.rpk') and 'framework-patches' not in p:
            if not any(b.lower() in p.lower() for b in BLACKLIST):
                rpk_files.append(p)

    if not rpk_files:
        raise ToolError(f'在 {QUICKAPP_NAME} 中未发现可自定义的快应用（可能已被精简过）。')

    if keep is None:
        to_keep = interactive_select_apps(rpk_files)
    else:
        wanted = set(keep)
        to_keep = [app for app in rpk_files if app in wanted]
    to_delete = [app for app in rpk_files if app not in to_keep]

    if not to_delete:
        log(f'{YELLOW}[!] 未选择删除任何应用，快应用分区保持原样。{RESET}')
        return []

    log('[*] 正在删除未保留的快应用...')

    if 'rpk_info.json' in all_files:
        try:
            info = json.loads(all_files['rpk_info.json'].decode('utf-8'))
            info['appList'] = [
                app for app in info.get('appList', [])
                if not any(app['package'].lower() in d.lower() for d in to_delete)
            ]
            all_files['rpk_info.json'] = json.dumps(info, indent=4).encode('utf-8')
        except Exception:
            pass

    final_files = {}
    for p, content in all_files.items():
        if p in to_delete:
            log(f'{GREEN}[-] 已移除: {p}{RESET}')
        else:
            final_files[p] = content

    new_data = bytes(build_romfs(final_files, 'quickapp'))
    if len(new_data) > len(raw_data):
        raise ToolError(f'重建后的 {QUICKAPP_NAME} 反而变大，已放弃写入。')
    # 补齐到原始分区大小，避免 OTA 端对分区尺寸有隐含假设
    new_data = new_data + b'\0' * (len(raw_data) - len(new_data))

    with open(path, 'wb') as f:
        f.write(new_data)
    return to_delete


def list_quickapps(zip_path):
    """从固件 zip 中列出可删除（非黑名单、非 framework-patches）的预装快应用。"""
    with zipfile.ZipFile(zip_path) as zf:
        if QUICKAPP_NAME not in zf.namelist():
            raise ToolError(f'固件包内未发现 {QUICKAPP_NAME}，可能是不兼容的固件。')
        all_files = get_romfs_entries(zf.read(QUICKAPP_NAME))
    if all_files is None:
        raise ToolError(f'无法解析 {QUICKAPP_NAME}，文件损坏或格式不支持。')

    rpks = []
    for p in all_files:
        if p.lower().endswith('.rpk') and 'framework-patches' not in p:
            if not any(b.lower() in p.lower() for b in BLACKLIST):
                rpks.append(p)
    return rpks


def verify_zip_structure(src, dst):
    """重打包后的结构校验：条目集合一致，且未处理的文件 CRC 不变。"""
    targets = {AP_NAME, QUICKAPP_NAME, FONT_NAME}
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst) as b:
        if set(a.namelist()) != set(b.namelist()):
            raise ToolError('输出包条目与原始包不一致')
        for name in a.namelist():
            if name.endswith('/') or name in targets:
                continue
            if a.getinfo(name).CRC != b.getinfo(name).CRC:
                raise ToolError(f'非目标文件被意外修改: {name}')


def edit_font_bin(path, font_path, log=print):
    """用用户字体伪装成 MiSans 全系变体，替换字体分区。"""
    original_size = os.path.getsize(path)
    with open(font_path, 'rb') as f:
        user_font = f.read()

    log('[*] 正在处理字体元数据并替换...')
    font_variants = {
        'MiSans-Regular.ttf': ('MiSans', 'Regular'),
        'MiSans-Medium.ttf': ('MiSans', 'Medium'),
        'MiSans-Demibold.ttf': ('MiSans', 'Demibold'),
        'MiSansF-Regular.ttf': ('MiSansF', 'Regular'),
        'MiSansF-Medium.ttf': ('MiSansF', 'Medium'),
        'MiSansF-Demibold.ttf': ('MiSansF', 'Demibold'),
    }
    final_fonts = {}
    for name, (family, sub) in font_variants.items():
        log(f'  [+] 正在伪装: {name}')
        final_fonts[name] = modify_font_metadata(user_font, family, sub)

    new_romfs_data = build_romfs(final_fonts, 'font')
    new_size = len(new_romfs_data)

    if new_size > original_size:
        log(f'\n{RED}[!] 拒绝修改：新生成的字体分区大小 ({new_size} 字节) 超过了原始大小 ({original_size} 字节)。{RESET}')
        log(f'{RED}[!] 请使用体积更小的字体文件后再试。{RESET}')
        raise ToolError('字体分区空间不足')

    with open(path, 'wb') as f:
        f.write(new_romfs_data)
    return original_size, new_size


def repack_firmware(temp_dir, output_zip, log=print):
    with zipfile.ZipFile(output_zip, 'w', zipfile.ZIP_DEFLATED, compresslevel=COMPRESS_LEVEL) as zip_out:
        for root, _, files in os.walk(temp_dir):
            for file in files:
                full_path = os.path.join(root, file)
                zip_out.write(full_path, os.path.relpath(full_path, temp_dir))


def build_cycling_watchface(zip_path, label, new_id, out_dir, report=None, log=print):
    """从固件提取「活力跃动」，注入骑行广播快捷方式，输出独立 .bin。"""
    with zipfile.ZipFile(zip_path) as zf:
        if WATCHFACE_NAME not in zf.namelist():
            raise ToolError(f'固件包内未发现 {WATCHFACE_NAME}。')
        romfs = zf.read(WATCHFACE_NAME)

    src_name, raw_wf = extract_romfs_file(romfs, VITAL_FLOW_SUFFIX)
    log(f'[*] 已从固件提取 {src_name}（{len(raw_wf)} 字节）')
    if report:
        report.ok('提取原表盘', f'{src_name}，{len(raw_wf)} 字节')

    patched, summary = patch_watchface(raw_wf, new_id, label)
    verify_patched_watchface(patched, new_id, COMPASS_JUMP_CODE, label)

    name = f'vital_flow_cycling_hr_{new_id}.bin' if new_id else 'vital_flow_cycling_hr_orig.bin'
    output_bin = unique_path(os.path.join(out_dir, name))
    with open(output_bin, 'wb') as f:
        f.write(patched)

    log(f'{GREEN}[+] 表盘已生成：{summary["orig_size"]} -> {summary["new_size"]} 字节，'
        f'定制样式 {len(summary["styles_patched"])} 套，标题已改名={summary["title_updated"]}{RESET}')
    for st in summary['styles_patched']:
        log(f'  Style[{st["style_idx"]}] @0x{st["marker_off"]:04x}: RGB={st["rgb"]} '
            f'choice=0x{st["choice_uid"]:08x} slots={st["slots"]}x{st["choices_per_slot"]}')
    if report:
        report.ok('注入骑行广播控件',
                  f'{len(summary["styles_patched"])} 套样式，标签「{label}」，'
                  f'新 ID {new_id or "保留原 ID"}')
        report.ok('表盘结构校验', '样式表有序、图标可解码、槽位已插入')
        report.ok('生成表盘文件', os.path.basename(output_bin))
    return output_bin


# ============================ 任务计划 ============================
HOME_MENU = """
请选择欲进行的操作：
1 - 新建任务计划（选固件 → 添加任务 → 最后一次性输出）
2 - 一键全套（全部功能跑一遍，最后统一输出）
Q - 退出脚本
"""

PLAN_MENU = """
 1 - 删除系统预装快应用
 2 - 替换系统字体
 3 - 系统补丁（分类多选）
 4 - 生成「活力骑行」表盘（.bin）
 5 - 导出全部预装快应用 RPK
 E - 执行全部任务并输出
 R - 重置计划
 Q - 放弃并返回主页
"""


def new_plan(zip_path):
    return {
        'zip': zip_path,
        'quickapp': False,
        'quickapp_keep': [],
        'font': None,
        'patches': [],
        'watchface': None,
        'export_rpk': False,
    }


def plan_suffix(plan, patch_applied=None):
    ks = set(plan['patches'])
    if patch_applied is False:
        ks = set()  # 一项补丁都没写进去时，文件名不带 Patch 标记
    pure_patch = bool(ks) and not plan['quickapp'] and not plan['font']
    if pure_patch:
        if ks == {'quickapp_limit'}:
            return '_Mod_Unlock.zip'
        if ks == set(PRESET_STANDARD):
            return '_Mod_All.zip'
        if ks == set(PATCH_ORDER):
            return '_Mod_AllSpace.zip'
        return '_Mod_Patch.zip'

    parts = []
    if plan['quickapp']:
        parts.append('App')
    if plan['font']:
        parts.append('Font')
    if ks:
        parts.append('AllSpace' if ks == set(PATCH_ORDER)
                     else ('All' if ks == set(PRESET_STANDARD) else 'Patch'))
    return '_Mod_' + '_'.join(parts) + '.zip' if parts else '_Mod.zip'


def plan_summary(plan):
    mark_on = f'{GREEN}已配置{RESET}'
    lines = [f'  固件: {plan["zip"]}']

    if plan['quickapp']:
        lines.append(f'  [1] 删除预装快应用      {mark_on} —— 保留 {len(plan["quickapp_keep"])} 个，其余删除')
    else:
        lines.append(f'  [1] 删除预装快应用      {YELLOW}未启用{RESET}')

    if plan['font']:
        lines.append(f'  [2] 替换系统字体        {mark_on} —— {os.path.basename(plan["font"])}')
    else:
        lines.append(f'  [2] 替换系统字体        {YELLOW}未启用{RESET}')

    if plan['patches']:
        if set(plan['patches']) == set(PATCH_ORDER):
            detail = '全部 11 项'
        elif set(plan['patches']) == set(PRESET_STANDARD):
            detail = '标准 10 项'
        else:
            detail = f'{len(plan["patches"])} 项'
        lines.append(f'  [3] 系统补丁            {mark_on} —— {detail}')
    else:
        lines.append(f'  [3] 系统补丁            {YELLOW}未启用{RESET}')

    if plan['watchface']:
        wf = plan['watchface']
        lines.append(f'  [4] 活力骑行表盘        {mark_on} —— 标签「{wf["label"]}」ID {wf["id"] or "保留原 ID"}')
    else:
        lines.append(f'  [4] 活力骑行表盘        {YELLOW}未启用{RESET}')

    lines.append(f'  [5] 导出预装 RPK        ' + (f'{mark_on}' if plan['export_rpk'] else f'{YELLOW}未启用{RESET}'))

    modifies_fw = plan['quickapp'] or plan['font'] or plan['patches']
    if modifies_fw:
        lines.append(f'  输出: {os.path.basename(plan["zip"])[:-4] + plan_suffix(plan)}')
    else:
        lines.append(f'  输出: {YELLOW}不生成固件（仅导出/表盘产物）{RESET}')
    return lines


def plan_menu(plan):
    """编辑任务计划，返回 'run' 或 'quit'。"""
    while True:
        clear_screen()
        print_banner()
        print(f'{BOLD}任务计划{RESET}')
        print('-' * 80)
        for line in plan_summary(plan):
            print(line)
        print('-' * 80)
        print(PLAN_MENU)

        cmd = input('\n请选择: ').strip().upper()
        if cmd == 'E':
            if not (plan['quickapp'] or plan['font'] or plan['patches']
                    or plan['watchface'] or plan['export_rpk']):
                print(f'{RED}错误: 计划为空，请先添加任务。{RESET}')
                input('\n按回车键继续...')
                continue
            return 'run'
        if cmd == 'Q':
            return 'quit'
        if cmd == 'R':
            plan.update(new_plan(plan['zip']))
            continue

        if cmd == '1':
            try:
                rpks = list_quickapps(plan['zip'])
            except ToolError as e:
                print(f'{RED}[!] {e}{RESET}')
                input('\n按回车键继续...')
                continue
            if not rpks:
                print(f'{YELLOW}[!] 该固件没有可删除的预装快应用（可能已被精简）。{RESET}')
                input('\n按回车键继续...')
                continue
            plan['quickapp'] = True
            plan['quickapp_keep'] = interactive_select_apps(rpks)
            continue

        if cmd == '2':
            try:
                load_ttfont()
            except ToolError as e:
                print(f'{RED}[!] {e}{RESET}')
                input('\n按回车键继续...')
                continue
            path = get_input_path('请拖入 .ttf 字体文件（直接回车取消）: ')
            if not path:
                plan['font'] = None
                continue
            if not os.path.exists(path) or not path.lower().endswith(('.ttf', '.otf')):
                print(f'{RED}[!] 必须提供有效的 .ttf 字体文件。{RESET}')
                input('\n按回车键继续...')
                continue
            plan['font'] = path
            continue

        if cmd == '3':
            plan['patches'] = interactive_select_patches(plan['patches'])
            continue

        if cmd == '4':
            label = input('表盘控件标签（回车默认 骑行广播）: ').strip() or '骑行广播'
            raw_id = input('新表盘 ID（回车默认 120917345996，输入 - 保留原 ID）: ').strip()
            plan['watchface'] = {'label': label, 'id': None if raw_id == '-' else (raw_id or '120917345996')}
            continue

        if cmd == '5':
            plan['export_rpk'] = not plan['export_rpk']
            continue

        print(f'{RED}错误: 无效的选择。{RESET}')
        input('\n按回车键继续...')


def make_full_plan(zip_path):
    """一键全套：所有能自动决定的项目都自动配置，只保留必要询问。"""
    clear_screen()
    print_banner()
    print(f'{BOLD}一键全套{RESET}')
    print('-' * 80)
    print('将依次执行：')
    print('  1) 选择要保留的预装快应用（未选中的删除）')
    print('  2) 替换系统字体（可选，提供 .ttf 才执行）')
    print(f'  3) 写入全部 {len(PATCH_ORDER)} 项系统补丁（含空间保留 350MB → 32MB）')
    print('  4) 生成「活力骑行」表盘 .bin')
    print('  5) 导出该固件全部预装快应用 RPK')
    print('  最后统一重新打包，只输出一个固件包')
    print('-' * 80)

    plan = new_plan(zip_path)
    plan['patches'] = list(PATCH_ORDER)
    plan['export_rpk'] = True

    font_path = ''
    try:
        load_ttfont()
        font_path = get_input_path('\n拖入 .ttf 字体文件（直接回车跳过字体替换）: ')
        if font_path and os.path.exists(font_path) and font_path.lower().endswith(('.ttf', '.otf')):
            plan['font'] = font_path
        elif font_path:
            print(f'{YELLOW}[!] 字体路径无效，已跳过字体替换。{RESET}')
    except ToolError as e:
        print(f'{YELLOW}[!] {e} 跳过字体替换。{RESET}')

    label = input('表盘控件标签（回车默认 骑行广播）: ').strip() or '骑行广播'
    raw_id = input('新表盘 ID（回车默认 120917345996，输入 - 保留原 ID）: ').strip()
    plan['watchface'] = {'label': label, 'id': None if raw_id == '-' else (raw_id or '120917345996')}

    try:
        rpks = list_quickapps(zip_path)
        if rpks:
            print(f'\n共 {len(rpks)} 个可删除的预装快应用。')
            plan['quickapp'] = True
            plan['quickapp_keep'] = interactive_select_apps(rpks)
        else:
            print(f'{YELLOW}[!] 没有可删除的预装快应用，跳过该步骤。{RESET}')
    except ToolError as e:
        print(f'{YELLOW}[!] {e} 跳过快应用删除。{RESET}')

    return plan


# ============================ 执行计划 ============================
def execute_plan(plan, report):
    zip_path = plan['zip']
    out_dir = resolve_output_dir(zip_path)
    base = os.path.splitext(os.path.basename(zip_path))[0]
    temp_dir = None
    output_path = None
    artifacts = []

    try:
        # ---- 只读产物：导出 RPK（读原始固件） ----
        if plan['export_rpk']:
            try:
                print('[*] 正在导出预装快应用...')
                with zipfile.ZipFile(zip_path) as zf:
                    if QUICKAPP_NAME not in zf.namelist():
                        raise ToolError(f'固件包内未发现 {QUICKAPP_NAME}。')
                    all_files = get_romfs_entries(zf.read(QUICKAPP_NAME))
                if all_files is None:
                    raise ToolError(f'无法解析 {QUICKAPP_NAME}，文件损坏或格式不支持。')
                export_dir, rpks = export_all_rpks(all_files, zip_path)
                if not rpks:
                    raise ToolError(f'在 {QUICKAPP_NAME} 中未发现任何 RPK 文件。')
                report.ok('导出预装快应用', f'{len(rpks)} 个')
                artifacts.append(f'  导出目录: {export_dir}')
            except ToolError as e:
                print(f'{RED}[!] 导出失败: {_first_line(e)}{RESET}')
                report.fail('导出预装快应用', _first_line(e))

        # ---- 只读产物：活力骑行表盘 ----
        if plan['watchface']:
            try:
                print('[*] 正在生成活力骑行表盘...')
                wf_path = build_cycling_watchface(zip_path, plan['watchface']['label'],
                                                  plan['watchface']['id'], out_dir, report=report)
                artifacts.append(f'  表盘文件: {wf_path}')
            except ToolError as e:
                print(f'{RED}[!] 表盘生成失败: {_first_line(e)}{RESET}')
                report.fail('生成活力骑行表盘', _first_line(e))

        need_unpack = plan['quickapp'] or plan['font']

        # ---- 仅补丁：zip 级直改，快且保留元数据 ----
        if plan['patches'] and not need_unpack:
            output_path = unique_path(os.path.join(out_dir, base + plan_suffix(plan)))
            print(f'[*] 正在写入 {len(plan["patches"])} 项补丁...')
            patch_zip_with(zip_path, output_path,
                           transform_firmware_patches(plan['patches'], report), report=report)

        # ---- 需要解包：一次解包，全部改完，只打包一次 ----
        elif need_unpack:
            patch_applied = None
            temp_dir = tempfile.mkdtemp(prefix='vela_mod_')
            print('[*] 正在解压固件...')
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                zip_ref.extractall(temp_dir)
            report.ok('解压固件', os.path.basename(zip_path))

            if plan['quickapp']:
                try:
                    target_bin = os.path.join(temp_dir, QUICKAPP_NAME)
                    if not os.path.exists(target_bin):
                        raise ToolError(f'固件包内未发现 {QUICKAPP_NAME}。')
                    removed = edit_quickapp_bin(target_bin, keep=plan['quickapp_keep'])
                    if removed:
                        for name in removed:
                            report.ok('删除预装快应用', name)
                    else:
                        report.skip('删除预装快应用', '所选应用全部保留')
                except ToolError as e:
                    print(f'{RED}[!] 快应用处理失败: {_first_line(e)}{RESET}')
                    report.fail('删除预装快应用', _first_line(e))

            if plan['font']:
                try:
                    target_bin = os.path.join(temp_dir, FONT_NAME)
                    if not os.path.exists(target_bin):
                        raise ToolError(f'固件包内未发现 {FONT_NAME}。')
                    old_size, new_size = edit_font_bin(target_bin, plan['font'])
                    report.ok('替换系统字体',
                              f'{os.path.basename(plan["font"])} → 6 个 MiSans 变体，'
                              f'{old_size} → {new_size} 字节')
                except ToolError as e:
                    if str(e) != '字体分区空间不足':
                        print(f'{RED}[!] 字体替换失败: {_first_line(e)}{RESET}')
                    report.fail('替换系统字体', _first_line(e))

            if plan['patches']:
                try:
                    ap_bin = os.path.join(temp_dir, AP_NAME)
                    if not os.path.exists(ap_bin):
                        raise ToolError(f'固件包内未发现 {AP_NAME}，无法写入补丁。')
                    print(f'[*] 正在写入 {len(plan["patches"])} 项固件补丁...')
                    with open(ap_bin, 'rb') as f:
                        ap = bytearray(f.read())
                    applied, _ = transform_firmware_patches(plan['patches'], report)(ap)
                    patch_applied = applied
                    if applied:
                        with open(ap_bin, 'wb') as f:
                            f.write(ap)
                    else:
                        print(f'{YELLOW}[!] 没有补丁被实际写入。{RESET}')
                except ToolError as e:
                    print(f'{RED}[!] 补丁写入失败: {_first_line(e)}{RESET}')
                    report.fail('固件补丁写入', _first_line(e))

            output_path = unique_path(os.path.join(out_dir, base + plan_suffix(plan, patch_applied)))
            print('[*] 正在重新打包固件...')
            repack_firmware(temp_dir, output_path)
            report.ok('重新打包固件', os.path.basename(output_path))
            verify_zip_structure(zip_path, output_path)
            report.ok('输出包结构校验', '条目集合一致，未处理文件 CRC 未变')

        if output_path:
            artifacts.append(f'  文件大小: {os.path.getsize(output_path)} 字节')

        finish(report, os.path.basename(output_path) if output_path else None,
               output_path, extra_lines=artifacts)
        return True

    except ToolError as e:
        if str(e) != '字体分区空间不足':
            print(f'{RED}[!] {e}{RESET}')
        if not report.failed:
            report.fail('当前操作', _first_line(e))
        finish(report, os.path.basename(output_path) if output_path and os.path.exists(output_path) else None,
               output_path, extra_lines=artifacts)
        return True
    except Exception as e:
        print(f'{RED}发生致命错误: {e}{RESET}')
        report.fail('当前操作（异常）', f'{type(e).__name__}: {e}')
        finish(report, extra_lines=artifacts)
        return True
    finally:
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


# ============================ 主流程 ============================
def run_once():
    clear_screen()
    print_banner()
    print(HOME_MENU)

    choice = input('\n请输入选项并回车: ').strip().upper()
    if choice == 'Q':
        return False
    elif choice == '':
        print("你输入你滚木呢！")
    if choice not in ('1', '2'):
        print(f'{RED}错误: 无效的选择，请重试。{RESET}')
        input('\n按回车键返回主页...')
        return True

    zip_path = get_input_path('\n请拖入固件(.zip)文件或输入文件路径: ')
    if not os.path.exists(zip_path) or not zip_path.lower().endswith('.zip'):
        print(f'{RED}错误: 找不到文件或文件格式不是 .zip。{RESET}')
        input('\n按回车键返回主页...')
        return True

    report = TaskReport()

    if choice == '2':
        plan = make_full_plan(zip_path)
    else:
        plan = new_plan(zip_path)
        if plan_menu(plan) != 'run':
            print('已放弃本次任务计划。')
            input('\n按回车键返回主页...')
            return True

    return execute_plan(plan, report)


def main():
    enable_ansi()
    if not check_and_install_dependencies():
        print(f'{YELLOW}[!] 字体功能不可用，其余功能（快应用 / 导出 / 固件补丁 / 表盘）仍可正常使用。{RESET}')
        input('按回车键继续...')

    try:
        while run_once():
            pass
    except (KeyboardInterrupt, EOFError):
        print('\n已中断。')
    print('感谢使用，再见！')
    return 0


if __name__ == '__main__':
    sys.exit(main())
