"""游戏路径自动检索、Windows 计划任务自启与轻量后台监听模块。

设计约束：
  - 纯 Python 标准库实现（绝不导入 numpy / PIL / aiohttp / akframe.win32），
    确保 `--watch-game` 后台轻驻留进程内存占用极低（约 12 MB）。
  - 参考 AFA (CloudTracey/arknights-frame-assistant) 的「启动与退出」模型：
      * 启动游戏时自动启动 AFC（通过当前用户登录计划任务 `AFC_GameAutoStart` 拉起轻驻留监听）；
      * 启动 AFC 时可选联动启动默认游戏；
      * 可选随游戏进程关闭自动退出 AFC。
  - 所有系统级副作用（`schtasks`、监听进程）均仅在用户显式开启时执行；
    默认全部关闭，单测可完整 Mock 校验，零副作用。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from .paths import app_dir, frozen

# ---- 常量定义 ----

TASK_NAME = 'AFC_GameAutoStart'
AUTOSTART_NAME = TASK_NAME
RUN_REG_PATH = r'Software\Microsoft\Windows\CurrentVersion\Run'
WATCHER_MUTEX = 'Local\\AFC_GameWatch_Mutex'
WATCHER_STOP_EVENT = 'Local\\AFC_GameWatch_Stop'
STUDIO_INSTANCE_MUTEX = 'Local\\AFC_Studio_Instance_Mutex'

PC_GAME_EXES = frozenset({'arknights.exe'})
EMULATOR_RULES: dict[str, str] = {
    'mumuplayer.exe': 'MuMu 模拟器',
    'mumunxmain.exe': 'MuMu 模拟器',
    'mumunxdevice.exe': 'MuMu 模拟器',
    'nemuplayer.exe': 'MuMu 模拟器',
    'dnplayer.exe': '雷电模拟器',
    'hd-player.exe': 'BlueStacks 蓝叠',
    'nox.exe': '夜神模拟器',
    'memu.exe': '逍遥模拟器',
}
BUILTIN_TARGET_EXES = frozenset(PC_GAME_EXES | set(EMULATOR_RULES.keys()))

_LAUNCHER_EXE_NAMES = frozenset({'launcher.exe', 'hypergryphlauncher.exe'})
_RELATIVE_GAME_EXES = (
    os.path.join('games', 'Arknights Game', 'Arknights.exe'),
    os.path.join('Arknights Game', 'Arknights.exe'),
    'Arknights.exe',
)

_KEYWORD_RE = re.compile(
    r'(arknights|明日方舟|hypergryph|鹰角|mumu|nemu|ldplayer|雷电|bluestacks|蓝叠|nox|夜神|memu|逍遥)',
    re.IGNORECASE,
)
_EXE_PATH_RE = re.compile(r'([A-Za-z]:\\[^"\r\n<>|*?\x00]{1,260}?\.exe)', re.IGNORECASE)
_EXE_PATH_UTF16_RE = re.compile(
    rb'(?:[A-Za-z]\x00:\x00\\\x00(?:[^\x00"\r\n<>|*?]\x00){1,260}?\.\x00e\x00x\x00e\x00)',
    re.IGNORECASE,
)

# Win32 常量
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ALREADY_EXISTS = 183
_WAIT_OBJECT_0 = 0x00000000
_EVENT_MODIFY_STATE = 0x0002
_SYNCHRONIZE = 0x00100000
_SW_SHOWNORMAL = 1
_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_OFN_FILEMUSTEXIST = 0x00001000
_OFN_PATHMUSTEXIST = 0x00000800
_OFN_NOCHANGEDIR = 0x00000008
_MAX_PATH = 260


# ---- Windows ctypes 结构体 ----

class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', wt.DWORD),
        ('cntUsage', wt.DWORD),
        ('th32ProcessID', wt.DWORD),
        ('th32DefaultHeapID', ctypes.c_size_t),
        ('th32ModuleID', wt.DWORD),
        ('cntThreads', wt.DWORD),
        ('th32ParentProcessID', wt.DWORD),
        ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', wt.DWORD),
        ('szExeFile', wt.WCHAR * _MAX_PATH),
    ]


class _OPENFILENAMEW(ctypes.Structure):
    _fields_ = [
        ('lStructSize', wt.DWORD),
        ('hwndOwner', wt.HWND),
        ('hInstance', wt.HINSTANCE),
        ('lpstrFilter', wt.LPCWSTR),
        ('lpstrCustomFilter', wt.LPWSTR),
        ('nMaxCustFilter', wt.DWORD),
        ('nFilterIndex', wt.DWORD),
        ('lpstrFile', wt.LPWSTR),
        ('nMaxFile', wt.DWORD),
        ('lpstrFileTitle', wt.LPWSTR),
        ('nMaxFileTitle', wt.DWORD),
        ('lpstrInitialDir', wt.LPCWSTR),
        ('lpstrTitle', wt.LPCWSTR),
        ('Flags', wt.DWORD),
        ('nFileOffset', wt.WORD),
        ('nFileExtension', wt.WORD),
        ('lpstrDefExt', wt.LPCWSTR),
        ('lCustData', wt.LPARAM),
        ('lpfnHook', ctypes.c_void_p),
        ('lpTemplateName', wt.LPCWSTR),
        ('pvReserved', ctypes.c_void_p),
        ('dwReserved', wt.DWORD),
        ('FlagsEx', wt.DWORD),
    ]


# ---- 客户端分类与路径规范化 ----

def _norm_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(str(path or '').strip())).lower()


def classify_client(exe_path: str, *, custom_name: str = '') -> tuple[str, str]:
    """根据 exe 路径与文件名推断 `(kind, display_name)`。"""
    exe_lower = os.path.basename(str(exe_path or '')).lower()
    path_lower = str(exe_path or '').lower()
    if custom_name:
        if exe_lower in PC_GAME_EXES:
            return ('pc', custom_name)
        if exe_lower in EMULATOR_RULES:
            return ('emulator', custom_name)
        return ('custom', custom_name)
    if exe_lower in PC_GAME_EXES:
        if 'bilibili' in path_lower or 'bili' in path_lower or 'b服' in path_lower:
            return ('pc', '明日方舟 PC 端 (B站服)')
        if any(k in path_lower for k in ('en', 'jp', 'kr', 'tw', 'global', 'yostar', 'gryphline')):
            return ('pc', '明日方舟 PC 端 (国际/海外服)')
        return ('pc', '明日方舟 (官方 PC 端)')
    if exe_lower in EMULATOR_RULES:
        return ('emulator', EMULATOR_RULES[exe_lower])
    stem = os.path.splitext(os.path.basename(exe_path or ''))[0] or '自定义客户端'
    return ('custom', stem)


def _strip_quotes_and_args(raw: str) -> str:
    """从注册表 DisplayIcon / UninstallString 等字符串中提取裸 exe 路径。"""
    text = str(raw or '').strip()
    if not text:
        return ''
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            text = text[1:end]
        else:
            text = text.strip('"')
    # 去掉 DisplayIcon 尾部 ",0" 等图标索引
    text = re.sub(r',\s*-?\d+\s*$', '', text).strip()
    m = _EXE_PATH_RE.search(text)
    return m.group(1).strip() if m else ''


def _resolve_launcher_dir_to_game(dir_or_exe: str, check_exists) -> str:
    """如果给出的是鹰角启动器目录或 exe，尽量向内解析出 `Arknights.exe`。"""
    raw = str(dir_or_exe or '').strip().strip('"')
    if not raw:
        return ''
    base_dir = raw if not raw.lower().endswith('.exe') else os.path.dirname(raw)
    if not base_dir:
        return ''
    for rel in _RELATIVE_GAME_EXES:
        cand = os.path.join(base_dir, rel)
        if check_exists(cand):
            return os.path.normpath(cand)
    # 若已经是上一层 games 目录或 Arknights Game 子目录
    parent = os.path.dirname(base_dir)
    if parent and parent != base_dir:
        for rel in _RELATIVE_GAME_EXES:
            cand = os.path.join(parent, rel)
            if check_exists(cand):
                return os.path.normpath(cand)
    return ''


def _is_target_exe_name(exe_name: str) -> bool:
    return os.path.basename(str(exe_name or '')).lower() in BUILTIN_TARGET_EXES


# ---- 纯 ctypes Windows 进程、互斥锁、文件框与启动原语 ----

def _kernel32():
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    k.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k.Process32FirstW.restype = wt.BOOL
    k.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k.Process32NextW.restype = wt.BOOL
    k.OpenProcess.restype = wt.HANDLE
    k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    k.QueryFullProcessImageNameW.restype = wt.BOOL
    k.CreateMutexW.restype = wt.HANDLE
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
    k.OpenMutexW.restype = wt.HANDLE
    k.OpenMutexW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
    k.CreateEventW.restype = wt.HANDLE
    k.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    k.OpenEventW.restype = wt.HANDLE
    k.OpenEventW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
    k.SetEvent.argtypes = [wt.HANDLE]
    k.SetEvent.restype = wt.BOOL
    k.ResetEvent.argtypes = [wt.HANDLE]
    k.ResetEvent.restype = wt.BOOL
    k.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    k.WaitForSingleObject.restype = wt.DWORD
    k.ReleaseMutex.argtypes = [wt.HANDLE]
    k.ReleaseMutex.restype = wt.BOOL
    k.CloseHandle.argtypes = [wt.HANDLE]
    k.CloseHandle.restype = wt.BOOL
    return k


def _query_process_path(k32, pid: int) -> str:
    h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return ''
    try:
        buf_len = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(buf_len)):
            return buf.value
        return ''
    finally:
        k32.CloseHandle(h)


def list_running_processes() -> list[dict]:
    """枚举当前系统全部运行中的进程（即使目标为管理员权限，仍可读出 szExeFile）。"""
    if sys.platform != 'win32':
        return []
    k32 = _kernel32()
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return []
    out: list[dict] = []
    entry = _PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            exe = str(entry.szExeFile or '').strip()
            if exe:
                exe_lower = exe.lower()
                path = ''
                if exe_lower in BUILTIN_TARGET_EXES or exe_lower in _LAUNCHER_EXE_NAMES:
                    path = _query_process_path(k32, pid)
                out.append({
                    'pid': pid,
                    'exe': exe,
                    'exe_lower': exe_lower,
                    'path': path,
                })
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


class MutexGuard:
    """Windows 命名互斥体持有者，用于单实例控制。"""

    def __init__(self, handle, k32, acquired: bool) -> None:
        self._handle = handle
        self._k32 = k32
        self.acquired = acquired

    def close(self) -> None:
        h = self._handle
        self._handle = None
        if h:
            try:
                if self.acquired:
                    self._k32.ReleaseMutex(h)
                self._k32.CloseHandle(h)
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> 'MutexGuard':
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()


def acquire_single_instance(mutex_name: str) -> MutexGuard | None:
    """尝试获取单实例命名互斥体；已被其他进程持有时返回 `None`。"""
    if sys.platform != 'win32':
        return MutexGuard(None, None, True)
    k32 = _kernel32()
    ctypes.set_last_error(0)
    h = k32.CreateMutexW(None, True, str(mutex_name))
    if not h:
        return None
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        k32.CloseHandle(h)
        return None
    return MutexGuard(h, k32, True)


def is_mutex_held(mutex_name: str) -> bool:
    """检测命名互斥体当前是否存在（即对应进程是否运行中）。"""
    if sys.platform != 'win32':
        return False
    k32 = _kernel32()
    h = k32.OpenMutexW(_SYNCHRONIZE, False, str(mutex_name))
    if not h:
        return False
    k32.CloseHandle(h)
    return True


def browse_exe_dialog(title: str = '选择游戏或模拟器主程序 (.exe)') -> str | None:
    """弹出 Windows 原生文件选择对话框，返回选中的 `.exe` 路径或 `None`（取消）。"""
    if sys.platform != 'win32':
        return None
    comdlg32 = ctypes.WinDLL('comdlg32', use_last_error=True)
    comdlg32.GetOpenFileNameW.argtypes = [ctypes.POINTER(_OPENFILENAMEW)]
    comdlg32.GetOpenFileNameW.restype = wt.BOOL

    buf = ctypes.create_unicode_buffer(1024)
    ofn = _OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(_OPENFILENAMEW)
    ofn.hwndOwner = None
    ofn.lpstrFilter = '可执行程序 (*.exe)\0*.exe\0所有文件 (*.*)\0*.*\0\0'
    ofn.nFilterIndex = 1
    ofn.lpstrFile = ctypes.cast(buf, wt.LPWSTR)
    ofn.nMaxFile = len(buf)
    ofn.lpstrTitle = str(title)
    ofn.Flags = _OFN_FILEMUSTEXIST | _OFN_PATHMUSTEXIST | _OFN_NOCHANGEDIR
    if comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
        val = buf.value.strip()
        return val if val else None
    return None


def launch_executable(exe_path: str) -> tuple[bool, str]:
    """使用 `ShellExecuteW` 启动目标游戏或模拟器（自动兼容需管理员权限的 UAC 清单）。"""
    path = str(exe_path or '').strip()
    if not path:
        return False, '未指定游戏或模拟器程序路径'
    if not os.path.isfile(path):
        return False, f'程序文件不存在：{path}'
    if sys.platform != 'win32':
        return False, '仅支持在 Windows 上启动外部程序'
    try:
        shell32 = ctypes.WinDLL('shell32', use_last_error=True)
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        shell32.ShellExecuteW.argtypes = [
            wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int,
        ]
        workdir = os.path.dirname(os.path.abspath(path)) or None
        ret = shell32.ShellExecuteW(None, 'open', os.path.abspath(path), None, workdir, _SW_SHOWNORMAL)
        code = int(ret or 0)
        if code > 32:
            return True, f'已启动：{os.path.basename(path)}'
        if code == 5:
            return False, '启动被系统拒绝（权限不足）'
        return False, f'启动失败（ShellExecute 错误码 {code}）'
    except Exception as exc:  # noqa: BLE001
        return False, f'启动失败：{exc}'


# ---- .lnk 快捷方式二进制路径提取 ----

def extract_lnk_exe_path(lnk_path: str) -> str:
    """从 Windows `.lnk` 快捷方式二进制内容中提取最可信的 `.exe` 路径（纯标准库）。"""
    try:
        with open(lnk_path, 'rb') as fh:
            data = fh.read(262144)
    except OSError:
        return ''
    if len(data) < 4 or data[:4] != b'L\x00\x00\x00':
        return ''

    candidates: list[str] = []
    # UTF-16LE 路径段（现代 Windows 快捷方式常用）
    for m in _EXE_PATH_UTF16_RE.finditer(data):
        try:
            text = m.group(0).decode('utf-16-le', errors='ignore').strip()
        except Exception:  # noqa: BLE001
            continue
        if text:
            candidates.append(text)
    # ANSI / GBK / Latin1 路径段（LocalBasePath 等）
    ascii_blob = data.decode('gbk', errors='ignore')
    for m in _EXE_PATH_RE.finditer(ascii_blob):
        text = m.group(1).strip()
        if text:
            candidates.append(text)

    def _score(p: str) -> tuple[int, int, int]:
        name = os.path.basename(p).lower()
        if name in PC_GAME_EXES:
            return (0, 0, len(p))
        if name in EMULATOR_RULES:
            return (1, 0, len(p))
        if name in _LAUNCHER_EXE_NAMES:
            return (2, 0, len(p))
        if 'uninstall' in name or 'unins' in name:
            return (9, 0, len(p))
        return (5, 0, len(p))

    if not candidates:
        return ''
    # 优先返回目标游戏/模拟器 exe，排除卸载程序
    filtered = [c for c in candidates if 'uninstall' not in os.path.basename(c).lower()]
    pool = filtered or candidates
    pool.sort(key=_score)
    best = pool[0]
    if os.path.basename(best).lower() in BUILTIN_TARGET_EXES or os.path.basename(best).lower() in _LAUNCHER_EXE_NAMES:
        return os.path.normpath(best)
    return ''


# ---- 四级高速游戏路径自动检索 ----

def _collect_from_processes(procs: list[dict], add_fn, check_exists) -> None:
    for p in procs:
        exe_lower = str(p.get('exe_lower') or os.path.basename(p.get('exe') or '')).lower()
        path = str(p.get('path') or '').strip()
        if not path:
            continue
        if exe_lower in BUILTIN_TARGET_EXES:
            if check_exists(path):
                add_fn(path, source='运行中进程')
        elif exe_lower in _LAUNCHER_EXE_NAMES:
            resolved = _resolve_launcher_dir_to_game(path, check_exists)
            if resolved:
                add_fn(resolved, source='运行中启动器')


def _scan_uninstall_root(winreg, root, subkey: str, add_fn, check_exists) -> None:
    try:
        with winreg.OpenKey(root, subkey) as base:
            idx = 0
            while True:
                try:
                    name = winreg.EnumKey(base, idx)
                except OSError:
                    break
                idx += 1
                try:
                    with winreg.OpenKey(base, name) as item:
                        def _rv(field: str) -> str:
                            try:
                                val, _ = winreg.QueryValueEx(item, field)
                                return str(val or '')
                            except OSError:
                                return ''

                        display = _rv('DisplayName')
                        install_loc = _rv('InstallLocation')
                        display_icon = _rv('DisplayIcon')
                        uninstall_str = _rv('UninstallString')
                        haystack = f'{name} {display} {install_loc} {display_icon}'
                        if not _KEYWORD_RE.search(haystack):
                            continue

                        for cand_raw in (display_icon, uninstall_str):
                            exe = _strip_quotes_and_args(cand_raw)
                            if exe:
                                if _is_target_exe_name(exe) and check_exists(exe):
                                    add_fn(exe, source='注册表')
                                resolved = _resolve_launcher_dir_to_game(exe, check_exists)
                                if resolved:
                                    add_fn(resolved, source='注册表')
                        if install_loc:
                            loc = install_loc.strip().strip('"')
                            resolved = _resolve_launcher_dir_to_game(loc, check_exists)
                            if resolved:
                                add_fn(resolved, source='注册表')
                            for emu_exe in EMULATOR_RULES:
                                for sub in (
                                    emu_exe,
                                    os.path.join('shell', emu_exe),
                                    os.path.join('nx_main', emu_exe),
                                    os.path.join('nx_device', '12.0', 'shell', emu_exe),
                                    os.path.join('vms', emu_exe),
                                ):
                                    cand = os.path.join(loc, sub)
                                    if check_exists(cand):
                                        add_fn(cand, source='注册表')
                except OSError:
                    continue
    except OSError:
        return


def _scan_vendor_keys(winreg, add_fn, check_exists) -> None:
    vendor_paths = (
        (winreg.HKEY_CURRENT_USER, r'Software\Hypergryph\Launcher'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Hypergryph'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Hypergryph'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\BlueStacks_nxt'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\BlueStacks'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Netease\MuMuPlayer'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Netease\MuMuPlayer-12.0'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\leidian\ldplayer9'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\ChangZhi2\dnplayer'),
    )
    for root, subkey in vendor_paths:
        try:
            with winreg.OpenKey(root, subkey) as key:
                idx = 0
                while True:
                    try:
                        _name, val, _ = winreg.EnumValue(key, idx)
                    except OSError:
                        break
                    idx += 1
                    if not isinstance(val, str):
                        continue
                    text = val.strip().strip('"')
                    if not text:
                        continue
                    if text.lower().endswith('.exe') and _is_target_exe_name(text) and check_exists(text):
                        add_fn(text, source='注册表厂商键')
                    resolved = _resolve_launcher_dir_to_game(text, check_exists)
                    if resolved:
                        add_fn(resolved, source='注册表厂商键')
                    if os.path.isdir(text):
                        for emu_exe in ('MuMuPlayer.exe', 'MuMuNxMain.exe', 'dnplayer.exe', 'HD-Player.exe'):
                            for rel in (emu_exe, os.path.join('shell', emu_exe), os.path.join('nx_main', emu_exe)):
                                cand = os.path.join(text, rel)
                                if check_exists(cand):
                                    add_fn(cand, source='注册表厂商键')
        except OSError:
            continue


def _scan_history_keys(winreg, add_fn, check_exists) -> None:
    """读取 MuiCache 与 AppCompatFlags 历史记录，精确捞取绿色版/自定义盘游戏路径。"""
    history_keys = (
        r'Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache',
        r'Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Compatibility Assistant\Store',
    )
    for subkey in history_keys:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                idx = 0
                while True:
                    try:
                        name, _val, _ = winreg.EnumValue(key, idx)
                    except OSError:
                        break
                    idx += 1
                    exe = _strip_quotes_and_args(name)
                    if not exe:
                        continue
                    base = os.path.basename(exe).lower()
                    if base in BUILTIN_TARGET_EXES and check_exists(exe):
                        add_fn(exe, source='系统历史记录')
                    elif base in _LAUNCHER_EXE_NAMES:
                        resolved = _resolve_launcher_dir_to_game(exe, check_exists)
                        if resolved:
                            add_fn(resolved, source='系统历史记录')
        except OSError:
            continue


def _collect_from_registry(add_fn, check_exists) -> None:
    if sys.platform != 'win32':
        return
    try:
        import winreg
    except ImportError:
        return
    uninstall_roots = (
        (winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'),
    )
    for root, subkey in uninstall_roots:
        _scan_uninstall_root(winreg, root, subkey, add_fn, check_exists)
    _scan_vendor_keys(winreg, add_fn, check_exists)
    _scan_history_keys(winreg, add_fn, check_exists)


def _collect_from_shortcuts(add_fn, check_exists) -> None:
    if sys.platform != 'win32':
        return
    roots = [
        os.path.join(os.path.expanduser('~'), 'Desktop'),
        os.path.join(os.environ.get('PUBLIC', r'C:\Users\Public'), 'Desktop'),
        os.path.join(os.environ.get('APPDATA', ''), r'Microsoft\Windows\Start Menu\Programs'),
        os.path.join(os.environ.get('PROGRAMDATA', ''), r'Microsoft\Windows\Start Menu\Programs'),
    ]
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for cur_dir, dirs, files in os.walk(root):
            rel = os.path.relpath(cur_dir, root)
            depth = 0 if rel == '.' else rel.count(os.sep) + 1
            if depth >= 2:
                dirs[:] = []
            for fname in files:
                if not fname.lower().endswith('.lnk'):
                    continue
                if not _KEYWORD_RE.search(fname):
                    continue
                lnk_path = os.path.join(cur_dir, fname)
                exe = extract_lnk_exe_path(lnk_path)
                if not exe:
                    continue
                base = os.path.basename(exe).lower()
                if base in BUILTIN_TARGET_EXES and check_exists(exe):
                    add_fn(exe, source='快捷方式')
                elif base in _LAUNCHER_EXE_NAMES:
                    resolved = _resolve_launcher_dir_to_game(exe, check_exists)
                    if resolved:
                        add_fn(resolved, source='快捷方式')


def _collect_from_common_paths(add_fn, check_exists) -> None:
    rel_candidates = (
        r'Hypergryph Launcher\games\Arknights Game\Arknights.exe',
        r'Program Files\Hypergryph Launcher\games\Arknights Game\Arknights.exe',
        r'Arknights\Arknights.exe',
        r'Games\Arknights\Arknights.exe',
        r'Program Files\Arknights\Arknights.exe',
        r'Program Files\Netease\MuMuPlayer-12.0\shell\MuMuPlayer.exe',
        r'Program Files\Netease\MuMuPlayer\nx_main\MuMuNxMain.exe',
        r'Program Files\Netease\MuMuPlayer-12.0\nx_main\MuMuNxMain.exe',
        r'MuMuPlayer-12.0\shell\MuMuPlayer.exe',
        r'LDPlayer\LDPlayer9\dnplayer.exe',
        r'leidian\LDPlayer9\dnplayer.exe',
        r'Program Files\BlueStacks_nxt\HD-Player.exe',
        r'Program Files (x86)\Nox\bin\Nox.exe',
        r'Program Files\Microvirt\MEmu\MEmu.exe',
    )
    for letter in ('C', 'D', 'E', 'F', 'G'):
        drive = f'{letter}:\\'
        if not os.path.isdir(drive):
            continue
        for rel in rel_candidates:
            cand = os.path.join(drive, rel)
            if check_exists(cand):
                add_fn(cand, source='常见目录')


def discover_games(
    custom_games: list[dict] | None = None,
    *,
    processes: list[dict] | None = None,
    check_exists=os.path.isfile,
    scan_system: bool = True,
) -> list[dict]:
    """四级检索本机明日方舟客户端与主流安卓模拟器路径并合并用户自定义项。

    返回列表每项字段：
      `name`, `kind` ('pc'|'emulator'|'custom'), `exe_name`, `exe_path`,
      `source`, `custom`, `exists`, `running`, `pid`
    """
    procs = list(list_running_processes() if processes is None else processes)
    running_by_exe: dict[str, int] = {}
    running_by_path: dict[str, int] = {}
    for p in procs:
        el = str(p.get('exe_lower') or os.path.basename(p.get('exe') or '')).lower()
        pid = int(p.get('pid') or 0)
        if el and el not in running_by_exe:
            running_by_exe[el] = pid
        pp = str(p.get('path') or '').strip()
        if pp:
            pk = _norm_key(pp)
            if pk not in running_by_path:
                running_by_path[pk] = pid

    found: dict[str, dict] = {}

    def _add(exe_path: str, *, source: str, custom: bool = False, custom_name: str = '') -> None:
        raw = str(exe_path or '').strip()
        if not raw:
            return
        norm = os.path.normpath(raw)
        key = _norm_key(norm)
        exe_name = os.path.basename(norm)
        exe_lower = exe_name.lower()
        exists = bool(check_exists(norm))
        kind, display_name = classify_client(norm, custom_name=custom_name if custom else '')
        pid = running_by_path.get(key) or running_by_exe.get(exe_lower)
        running = pid is not None

        if key in found:
            cur = found[key]
            if custom:
                cur['custom'] = True
                if custom_name:
                    cur['name'] = custom_name
            if running and not cur['running']:
                cur['running'] = True
                cur['pid'] = pid
            return

        found[key] = {
            'name': display_name,
            'kind': kind,
            'exe_name': exe_name,
            'exe_lower': exe_lower,
            'exe_path': norm,
            'source': source,
            'custom': bool(custom),
            'exists': exists,
            'running': running,
            'pid': pid,
        }

    _collect_from_processes(procs, _add, check_exists)
    if scan_system:
        _collect_from_registry(_add, check_exists)
        _collect_from_shortcuts(_add, check_exists)
        _collect_from_common_paths(_add, check_exists)

    for item in (custom_games or []):
        if not isinstance(item, dict):
            continue
        p = str(item.get('exe_path') or '').strip()
        if not p:
            continue
        _add(p, source='手动添加', custom=True, custom_name=str(item.get('name') or '').strip())

    kind_rank = {'pc': 0, 'emulator': 1, 'custom': 2}
    items = list(found.values())
    items.sort(key=lambda x: (not x['running'], not x['exists'], kind_rank.get(x['kind'], 9), x['name']))
    return items


def effective_watched_exes(prefs: dict, discovered: list[dict] | None = None) -> set[str]:
    """计算当前实际生效的监听 exe 名集合（全部小写）。"""
    configured = [
        os.path.basename(str(x or '')).lower()
        for x in (prefs.get('watched_exes') or [])
        if str(x or '').strip()
    ]
    if configured:
        return set(configured)
    out = set(BUILTIN_TARGET_EXES)
    for item in (prefs.get('custom_games') or []):
        if isinstance(item, dict) and item.get('exe_path'):
            out.add(os.path.basename(str(item['exe_path'])).lower())
    for item in (discovered or []):
        if isinstance(item, dict) and item.get('exe_lower'):
            out.add(str(item['exe_lower']).lower())
    return out


# ---- 边缘触发监听与随游戏退出状态机（独立可单测） ----

class GameWatchState:
    """边缘触发状态机：仅在目标游戏从「未运行 -> 运行」的上升沿触发一次启动。"""

    def __init__(self, watched_exes: set[str] | frozenset[str], initial_procs: list[dict] | None = None) -> None:
        self.watched_exes = {str(x).lower() for x in watched_exes if str(x).strip()}
        self.was_running = bool(self._matched_exes(initial_procs or []))

    def set_watched(self, watched_exes: set[str] | frozenset[str]) -> None:
        self.watched_exes = {str(x).lower() for x in watched_exes if str(x).strip()}

    def _matched_exes(self, procs: list[dict]) -> list[str]:
        hits: list[str] = []
        seen: set[str] = set()
        for p in procs:
            exe = str(p.get('exe_lower') or os.path.basename(str(p.get('exe') or ''))).lower()
            if exe and exe in self.watched_exes and exe not in seen:
                seen.add(exe)
                hits.append(exe)
        hits.sort(key=lambda e: (0 if e in PC_GAME_EXES else 1, e))
        return hits

    def step(self, procs: list[dict], *, studio_running: bool = False) -> str | None:
        """推进一次进程快照检测；触发时返回命中的 exe 名（优先 `arknights.exe`），否则 `None`。"""
        hits = self._matched_exes(procs)
        now_running = bool(hits)
        triggered = None
        if now_running and not self.was_running and not studio_running:
            triggered = hits[0]
        self.was_running = now_running
        return triggered


class AutoExitTracker:
    """随游戏关闭自动退出状态机：仅在曾检测到游戏运行后连续消失 >= grace_seconds 才触发退出。"""

    def __init__(self, grace_seconds: float = 3.0) -> None:
        self.grace_seconds = max(0.5, float(grace_seconds))
        self.saw_game = False
        self._gone_since: float | None = None

    def reset(self) -> None:
        self.saw_game = False
        self._gone_since = None

    def step(self, game_running: bool, now: float) -> bool:
        if game_running:
            self.saw_game = True
            self._gone_since = None
            return False
        if not self.saw_game:
            return False
        if self._gone_since is None:
            self._gone_since = float(now)
            return False
        return (float(now) - self._gone_since) >= self.grace_seconds


# ---- 轻量设置读写（避免导入 settings -> state -> numpy） ----

def _read_launcher_prefs_light(path: str) -> dict:
    defaults = {
        'auto_start_with_game': False,
        'launch_game_on_start': False,
        'auto_exit_with_game': False,
        'default_game_path': '',
        'watched_exes': [],
        'custom_games': [],
    }
    if not path or not os.path.isfile(path):
        return defaults
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        raw = data.get('launcher') if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return defaults
        out = dict(defaults)
        for k in ('auto_start_with_game', 'launch_game_on_start', 'auto_exit_with_game'):
            if k in raw:
                out[k] = bool(raw[k])
        if raw.get('default_game_path'):
            out['default_game_path'] = str(raw['default_game_path']).strip()[:1024]
        if isinstance(raw.get('watched_exes'), list):
            out['watched_exes'] = [
                os.path.basename(str(x)).lower()
                for x in raw['watched_exes']
                if str(x or '').strip().lower().endswith('.exe')
            ][:64]
        if isinstance(raw.get('custom_games'), list):
            out['custom_games'] = [
                dict(x) for x in raw['custom_games']
                if isinstance(x, dict) and x.get('exe_path')
            ][:32]
        return out
    except (OSError, ValueError, TypeError):
        return defaults


def _save_launcher_auto_start_light(path: str, enabled: bool) -> dict:
    prefs = _read_launcher_prefs_light(path)
    prefs['auto_start_with_game'] = bool(enabled)
    if not path:
        return prefs
    try:
        if os.path.isfile(path):
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                data = {}
        else:
            data = {}
    except (OSError, ValueError, TypeError):
        data = {}
    data['launcher'] = prefs
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return prefs


# ---- AFC 启动命令、Windows 计划任务（当前用户，无需管理员权限）与监听进程 ----

def build_afc_command(extra_args: list[str] | None = None) -> tuple[str, list[str], str]:
    """构造启动 AFC 的 `(executable, args, workdir)`。"""
    args = [str(a) for a in (extra_args or [])]
    workdir = app_dir()
    if frozen():
        return sys.executable, args, workdir
    py_exe = sys.executable
    py_dir = os.path.dirname(py_exe)
    pythonw = os.path.join(py_dir, 'pythonw.exe')
    if os.path.basename(py_exe).lower() == 'python.exe' and os.path.isfile(pythonw):
        py_exe = pythonw
    script = os.path.join(workdir, 'run_monitor.py')
    return py_exe, [script, *args], workdir


def _quote_cmd_arg(arg: str) -> str:
    s = str(arg)
    if not s or any(ch in s for ch in (' ', '\t', '"')):
        return '"' + s.replace('"', '\\"') + '"'
    return s


def build_scheduled_task_xml(exe: str, args: list[str], workdir: str) -> str:
    """生成 Task Scheduler 1.2 XML（当前用户登录触发，无需管理员权限）。"""
    arg_str = ' '.join(_quote_cmd_arg(a) for a in args)
    xml_text = (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <RegistrationInfo>\n'
        '    <Description>AFC 明日方舟游戏启动自动拉起轻驻留监听</Description>\n'
        '  </RegistrationInfo>\n'
        '  <Triggers>\n'
        '    <LogonTrigger>\n'
        '      <Enabled>true</Enabled>\n'
        '    </LogonTrigger>\n'
        '  </Triggers>\n'
        '  <Principals>\n'
        '    <Principal id="Author">\n'
        '      <LogonType>InteractiveToken</LogonType>\n'
        '      <RunLevel>LeastPrivilege</RunLevel>\n'
        '    </Principal>\n'
        '  </Principals>\n'
        '  <Settings>\n'
        '    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n'
        '    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n'
        '    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n'
        '    <AllowHardTerminate>true</AllowHardTerminate>\n'
        '    <StartWhenAvailable>true</StartWhenAvailable>\n'
        '    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n'
        '    <AllowStartOnDemand>true</AllowStartOnDemand>\n'
        '    <Enabled>true</Enabled>\n'
        '    <Hidden>false</Hidden>\n'
        '    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n'
        '    <Priority>7</Priority>\n'
        '  </Settings>\n'
        '  <Actions Context="Author">\n'
        '    <Exec>\n'
        f'      <Command>{xml_escape(str(exe))}</Command>\n'
        f'      <Arguments>{xml_escape(arg_str)}</Arguments>\n'
        f'      <WorkingDirectory>{xml_escape(str(workdir))}</WorkingDirectory>\n'
        '    </Exec>\n'
        '  </Actions>\n'
        '</Task>\n'
    )
    # 校验 XML 格式合法性
    ET.fromstring(xml_text.replace('encoding="UTF-16"', 'encoding="UTF-8"'))
    return xml_text


def _run_schtasks(cmd: list[str], *, run_fn=subprocess.run) -> tuple[bool, str]:
    kwargs = {
        'capture_output': True,
        'text': True,
        'timeout': 10,
    }
    if sys.platform == 'win32':
        kwargs['creationflags'] = _CREATE_NO_WINDOW
    try:
        proc = run_fn(cmd, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    out = ((getattr(proc, 'stdout', '') or '') + '\n' + (getattr(proc, 'stderr', '') or '')).strip()
    return (int(getattr(proc, 'returncode', 1)) == 0), out


def _log_info(msg: str) -> None:
    try:
        from .log import get_logger
        get_logger('akframe.launcher').info(msg)
    except Exception:  # noqa: BLE001
        pass


def _log_warn(msg: str) -> None:
    try:
        from .log import get_logger
        get_logger('akframe.launcher').warning(msg)
    except Exception:  # noqa: BLE001
        pass


def _startup_vbs_path() -> str:
    appdata = os.environ.get('APPDATA', '')
    if not appdata:
        return ''
    return os.path.join(
        appdata, 'Microsoft', 'Windows', 'Start Menu', 'Programs', 'Startup',
        f'{AUTOSTART_NAME}.vbs',
    )


def build_autostart_command_line(settings_path: str) -> str:
    """构造用于 HKCU\\Run / Startup 脚本的完整 `--watch-game` 命令行。"""
    exe, args, _workdir = build_afc_command(['--watch-game', '--settings', os.path.abspath(settings_path)])
    return ' '.join([_quote_cmd_arg(exe), *(_quote_cmd_arg(a) for a in args)])


def is_autostart_installed(*, winreg_mod=None, check_exists=os.path.isfile) -> bool:
    """检查当前用户登录自启（`HKCU\\Run` 或 Startup `.vbs` 兜底）是否已注册。"""
    vbs = _startup_vbs_path()
    if vbs and check_exists(vbs):
        return True
    if sys.platform != 'win32' and winreg_mod is None:
        return False
    wr = winreg_mod
    if wr is None:
        try:
            import winreg as wr  # type: ignore[no-redef]
        except ImportError:
            return False
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_REG_PATH) as key:
            val, _ = wr.QueryValueEx(key, AUTOSTART_NAME)
            return bool(str(val or '').strip())
    except OSError:
        return False


def is_scheduled_task_installed(*, run_fn=subprocess.run) -> bool:
    """兼容旧调用名：现统一检查免权限当前用户登录自启状态。"""
    del run_fn
    return is_autostart_installed()


def _write_startup_vbs(cmdline: str, workdir: str) -> tuple[bool, str]:
    vbs_path = _startup_vbs_path()
    if not vbs_path:
        return False, '找不到当前用户启动目录（APPDATA 为空）'
    esc_cmd = cmdline.replace('"', '""')
    esc_wd = workdir.replace('"', '""')
    script = (
        'Set sh = CreateObject("WScript.Shell")\n'
        f'sh.CurrentDirectory = "{esc_wd}"\n'
        f'sh.Run "{esc_cmd}", 0, False\n'
    )
    try:
        os.makedirs(os.path.dirname(vbs_path), exist_ok=True)
        with open(vbs_path, 'w', encoding='utf-16') as fh:
            fh.write(script)
        return True, f'已写入用户启动目录兜底脚本 {AUTOSTART_NAME}.vbs'
    except OSError as exc:
        return False, f'写入启动目录脚本失败：{exc}'


def _remove_startup_vbs() -> None:
    vbs_path = _startup_vbs_path()
    if vbs_path and os.path.isfile(vbs_path):
        try:
            os.remove(vbs_path)
        except OSError:
            pass


def install_autostart(settings_path: str, *, winreg_mod=None) -> tuple[bool, str]:
    """注册免管理员权限的当前用户开机自启（优先 `HKCU\\Run`，拦截时兜底 Startup `.vbs`）。"""
    cmdline = build_autostart_command_line(settings_path)
    workdir = app_dir()
    if sys.platform == 'win32' or winreg_mod is not None:
        wr = winreg_mod
        if wr is None:
            try:
                import winreg as wr  # type: ignore[no-redef]
            except ImportError:
                wr = None
        if wr is not None:
            try:
                with wr.CreateKey(wr.HKEY_CURRENT_USER, RUN_REG_PATH) as key:
                    wr.SetValueEx(key, AUTOSTART_NAME, 0, wr.REG_SZ, cmdline)
                _remove_startup_vbs()
                _log_info(f'已注册 HKCU\\Run 自启项 {AUTOSTART_NAME}: {cmdline}')
                return True, f'已注册开机自启 {AUTOSTART_NAME}'
            except OSError as exc:
                _log_warn(f'写入 HKCU\\Run 失败，尝试启动目录兜底: {exc}')

    ok_vbs, msg_vbs = _write_startup_vbs(cmdline, workdir)
    if ok_vbs:
        _log_info(msg_vbs)
        return True, msg_vbs
    _log_warn(msg_vbs)
    return False, f'注册开机自启失败：{msg_vbs}'


def uninstall_autostart(*, winreg_mod=None) -> tuple[bool, str]:
    """清理 `HKCU\\Run\\AFC_GameAutoStart` 与兜底 Startup `.vbs`。"""
    reg_err = ''
    if sys.platform == 'win32' or winreg_mod is not None:
        wr = winreg_mod
        if wr is None:
            try:
                import winreg as wr  # type: ignore[no-redef]
            except ImportError:
                wr = None
        if wr is not None:
            try:
                with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_REG_PATH, 0, wr.KEY_SET_VALUE) as key:
                    wr.DeleteValue(key, AUTOSTART_NAME)
            except FileNotFoundError:
                pass
            except OSError as exc:
                # Windows 不存在值通常报 errno 2 / winerror 2
                if getattr(exc, 'winerror', None) != 2 and getattr(exc, 'errno', None) != 2:
                    reg_err = str(exc)
    _remove_startup_vbs()
    if reg_err:
        _log_warn(f'卸载 HKCU\\Run 自启项失败: {reg_err}')
        return False, f'卸载开机自启失败：{reg_err}'
    _log_info(f'已卸载开机自启 {AUTOSTART_NAME}')
    return True, f'已卸载开机自启 {AUTOSTART_NAME}'


def is_watcher_running() -> bool:
    return is_mutex_held(WATCHER_MUTEX)


def start_watcher_process(settings_path: str) -> tuple[bool, str]:
    """后台静默拉起 `--watch-game` 轻驻留监听进程（无标准句柄隐患 + 就绪探测）。"""
    if is_watcher_running():
        return True, '后台监听已在运行'
    exe, args, workdir = build_afc_command(['--watch-game', '--settings', os.path.abspath(settings_path)])
    kwargs: dict = {
        'cwd': workdir,
        'close_fds': True,
        'stdin': subprocess.DEVNULL,
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
    }
    if sys.platform == 'win32':
        kwargs['creationflags'] = _CREATE_NO_WINDOW | _DETACHED_PROCESS
    try:
        proc = subprocess.Popen([exe, *args], **kwargs)
    except Exception as exc:  # noqa: BLE001
        _log_warn(f'启动后台监听失败: {exc}')
        return False, f'启动后台监听失败：{exc}'

    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        if is_watcher_running():
            _log_info(f'后台游戏监听已就绪 (pid={proc.pid})')
            return True, '已启动后台游戏监听'
        rc = proc.poll()
        if rc is not None:
            _log_warn(f'后台监听进程提前退出 (code={rc})')
            return False, f'后台监听进程启动后异常退出（退出码 {rc}）'
        time.sleep(0.08)

    _log_info(f'已拉起后台游戏监听 (pid={proc.pid})')
    return True, '已启动后台游戏监听'


def stop_watcher_process() -> bool:
    """向正在运行的监听进程发送退出事件，让其毫秒级优雅结束。"""
    if sys.platform != 'win32':
        return False
    k32 = _kernel32()
    h = k32.OpenEventW(_EVENT_MODIFY_STATE, False, WATCHER_STOP_EVENT)
    if not h:
        return False
    try:
        return bool(k32.SetEvent(h))
    finally:
        k32.CloseHandle(h)


def set_auto_start_with_game(enabled: bool, settings_path: str) -> dict:
    """开启或关闭「启动游戏时自动启动 AFC」并同步开机自启、监听进程与设置文件。"""
    want = bool(enabled)
    if want:
        ok_auto, msg_auto = install_autostart(settings_path)
        if not ok_auto:
            return {
                'ok': False,
                'error': msg_auto,
                'prefs': _read_launcher_prefs_light(settings_path),
                'autostart_installed': is_autostart_installed(),
                'task_installed': is_autostart_installed(),
                'watcher_running': is_watcher_running(),
            }
        ok_watch, msg_watch = start_watcher_process(settings_path)
        prefs = _save_launcher_auto_start_light(settings_path, True)
        return {
            'ok': True,
            'message': f'{msg_auto} · {msg_watch}' if ok_watch else f'{msg_auto}（{msg_watch}）',
            'prefs': prefs,
            'autostart_installed': True,
            'task_installed': True,
            'watcher_running': is_watcher_running() or ok_watch,
        }

    stop_watcher_process()
    ok_del, msg_del = uninstall_autostart()
    prefs = _save_launcher_auto_start_light(settings_path, False)
    installed = is_autostart_installed()
    return {
        'ok': ok_del,
        'message': msg_del if ok_del else None,
        'error': None if ok_del else msg_del,
        'prefs': prefs,
        'autostart_installed': installed,
        'task_installed': installed,
        'watcher_running': is_watcher_running(),
    }


def _launch_studio_from_watch(matched_exe: str, settings_path: str) -> None:
    exe, args, workdir = build_afc_command([
        '--from-watch',
        '--watch-exe', str(matched_exe),
        '--settings', os.path.abspath(settings_path),
    ])
    kwargs: dict = {
        'cwd': workdir,
        'close_fds': True,
        'stdin': subprocess.DEVNULL,
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
    }
    if sys.platform == 'win32':
        kwargs['creationflags'] = _CREATE_NO_WINDOW | _DETACHED_PROCESS
    try:
        proc = subprocess.Popen([exe, *args], **kwargs)
        _log_info(f'检测到 {matched_exe} 启动，已自动拉起 AFC (pid={proc.pid})')
    except Exception as exc:  # noqa: BLE001
        _log_warn(f'自动拉起 AFC 失败: {exc}')


def run_game_watcher(
    settings_path: str,
    *,
    poll_interval: float = 2.0,
    max_seconds: float = 0.0,
) -> int:
    """轻驻留游戏进程监听主循环（供 `run_monitor.py --watch-game` 调用）。"""
    guard = acquire_single_instance(WATCHER_MUTEX)
    if guard is None:
        return 0
    k32 = _kernel32() if sys.platform == 'win32' else None
    stop_event = None
    if k32 is not None:
        stop_event = k32.CreateEventW(None, True, False, WATCHER_STOP_EVENT)
        if stop_event:
            k32.ResetEvent(stop_event)

    try:
        prefs = _read_launcher_prefs_light(settings_path)
        watched = effective_watched_exes(prefs)
        state = GameWatchState(watched, initial_procs=list_running_processes())
        poll_ms = max(200, int(round(max(0.2, float(poll_interval)) * 1000)))
        t0 = time.monotonic()
        last_reload = t0

        while True:
            if max_seconds > 0 and (time.monotonic() - t0) >= max_seconds:
                break
            if k32 is not None and stop_event:
                rc = k32.WaitForSingleObject(stop_event, poll_ms)
                if rc == _WAIT_OBJECT_0:
                    break
            else:
                time.sleep(poll_ms / 1000.0)

            now = time.monotonic()
            if (now - last_reload) >= 6.0:
                last_reload = now
                prefs = _read_launcher_prefs_light(settings_path)
                state.set_watched(effective_watched_exes(prefs))

            procs = list_running_processes()
            hit = state.step(procs, studio_running=is_mutex_held(STUDIO_INSTANCE_MUTEX))
            if hit:
                _launch_studio_from_watch(hit, settings_path)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        if k32 is not None and stop_event:
            try:
                k32.CloseHandle(stop_event)
            except Exception:  # noqa: BLE001
                pass
        guard.close()
