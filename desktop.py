"""桌面能力层：把 Linux（优先 GNOME / Wayland）上的常用桌面动作包成函数。

这一层不接触 LLM，只负责「把动作真正做出来」，失败时抛 DesktopError，
由 tools.py 统一回填给模型。

设计约束：
- 只依赖 Python 标准库 + 系统自带命令（xdg-open / gtk-launch / notify-send）。
- 外部命令一律带超时，Launch 类动作要脱离父进程（start_new_session）。
- 缺工具时给出「装什么」的可操作提示。
"""
from __future__ import annotations  # 新式类型注解

import difflib  # 应用名模糊匹配
import os  # 环境变量、负载
import platform  # 主机名/系统名
import re  # 识别网址
import shutil  # which / disk_usage
import subprocess  # 调外部命令
from dataclasses import dataclass  # 应用描述
from datetime import datetime  # 当前时间
from pathlib import Path  # 路径

APP_DIRS = [  # .desktop 文件的搜索目录，按优先级
    Path.home() / ".local/share/applications",  # 用户自己安装的
    Path("/usr/share/applications"),  # 系统安装的
    Path("/var/lib/flatpak/exports/share/applications"),  # Flatpak
    Path("/var/lib/snapd/desktop/applications"),  # Snap
]

_WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]  # weekday() 是 0=周一


class DesktopError(RuntimeError):
    """桌面动作失败：缺工具、无图形会话、目标不存在。"""


@dataclass(frozen=True)
class DesktopApp:
    name: str  # 显示名（优先中文）
    app_id: str  # 文件名，如 org.gnome.Nautilus.desktop
    path: Path  # .desktop 文件的完整路径


# ============================================================
# 应用发现
# ============================================================

_APP_CACHE: list[DesktopApp] | None = None  # 进程级缓存，避免每次 open 都全盘扫描


def _parse_desktop_file(path: Path) -> dict[str, str]:
    """手写解析 [Desktop Entry]，比 configparser 更适合 .desktop 的重复键。"""
    data: dict[str, str] = {}  # 键值对
    in_entry = False  # 当前是否在 [Desktop Entry] 段里
    text = path.read_text(encoding="utf-8", errors="replace")  # 读文件
    for raw in text.splitlines():  # 逐行
        line = raw.strip()  # 去首尾空白
        if not line or line.startswith("#"):  # 空行/注释
            continue  # 空行/注释跳过
        if line.startswith("[") and line.endswith("]"):  # 段标题
            in_entry = line == "[Desktop Entry]"  # 只认这一段
            continue  # 只认 [Desktop Entry] 段
        if not in_entry or "=" not in line:  # 不在目标段或不是键值行
            continue  # 不在目标段或不是键值行
        key, value = line.split("=", 1)  # 只按第一个 = 切
        data.setdefault(key.strip(), value.strip())  # 重复键取第一次（同 GLib 行为）
    return data  # 返回解析结果


def _localized(data: dict[str, str], base: str) -> str:
    for key in (f"{base}[zh_CN]", f"{base}[zh]", base):  # 中文优先，再英文
        value = data.get(key)  # 取值
        if value:  # 有就用
            return value  # 有就用
    return ""  # 都没有


def list_apps() -> list[DesktopApp]:
    global _APP_CACHE  # 要写缓存
    if _APP_CACHE is not None:  # 已经扫过
        return _APP_CACHE  # 已扫过直接返回缓存

    seen: dict[str, DesktopApp] = {}  # 按文件名去重
    for directory in APP_DIRS:  # 逐个目录
        if not directory.is_dir():  # 目录不存在（比如没装 flatpak）
            continue  # 跳过该目录
        for file in sorted(directory.glob("*.desktop")):  # 稳定顺序
            data = _parse_desktop_file(file)  # 解析
            if not data:  # 空文件
                continue  # 空文件
            if data.get("Type", "Application") != "Application":  # 只要应用
                continue  # 只要应用
            if data.get("NoDisplay", "").casefold() == "true":  # 明确不显示
                continue  # 明确不显示
            if data.get("Hidden", "").casefold() == "true":  # 已隐藏
                continue  # 已隐藏
            exec_line = data.get("Exec", "").strip()  # 启动命令
            try_exec = data.get("TryExec", "").strip()  # 用来判断程序是否装了
            if not exec_line or (try_exec not in ("", "/") and not shutil.which(try_exec)):  # 没命令或程序不存在
                continue  # 没命令或程序不存在
            seen[file.name] = DesktopApp(  # 后扫到的目录覆盖前面的
                name=_localized(data, "Name") or file.stem,  # 没有 Name 就用文件名
                app_id=file.name,  # 文件名就是 app_id
                path=file,  # 完整路径
            )

    _APP_CACHE = sorted(seen.values(), key=lambda app: app.name.casefold())  # 按名字排序后缓存
    return _APP_CACHE  # 返回缓存


def find_apps(query: str, limit: int = 5) -> list[DesktopApp]:
    query = (query or "").strip().casefold()  # 统一小写
    apps = list_apps()  # 取全部应用
    if not query:  # 空查询
        return []

    def matches(app: DesktopApp) -> tuple[str, str, str]:  # 三个可匹配字段
        return (app.name.casefold(), app.app_id.casefold(), app.app_id[:-8].casefold())  # 名字/文件名/去掉 .desktop

    exact = [app for app in apps if query in matches(app)]  # 整串包含
    if exact:  # 整串命中就直接返回
        return exact[:limit]
    prefix = [app for app in apps if any(m.startswith(query) for m in matches(app))]  # 前缀匹配
    if prefix:  # 前缀命中
        return prefix[:limit]
    contains = [app for app in apps if any(query in m for m in matches(app))]  # 子串匹配
    if contains:  # 子串命中
        return contains[:limit]

    close = difflib.get_close_matches(query, [app.name for app in apps], n=limit, cutoff=0.6)  # 模糊匹配
    return [app for app in apps if app.name in close][:limit]  # 映射回对象


# ============================================================
# 打开 / 启动
# ============================================================

def _spawn(argv: list[str]) -> None:
    subprocess.Popen(
        argv,  # 参数列表
        stdout=subprocess.DEVNULL,  # 不要输出
        stderr=subprocess.DEVNULL,  # 不要输出
        stdin=subprocess.DEVNULL,  # 不要输入
        start_new_session=True,  # 桌面助理退出后应用继续活着
    )


def launch_app(app: DesktopApp) -> str:
    gtk = shutil.which("gtk-launch")  # 首选 gtk-launch
    if gtk:  # 首选 gtk-launch
        result = subprocess.run([gtk, app.app_id], capture_output=True, text=True, timeout=15)  # 按 app_id 启动
        if result.returncode == 0:  # 成功
            return f"已启动 {app.name}"  # 成功

    gio = shutil.which("gio")  # 备选 gio launch
    if gio:  # 备选 gio
        result = subprocess.run([gio, "launch", str(app.path)], capture_output=True, text=True, timeout=15)  # 按文件启动
        if result.returncode == 0:  # 成功
            return f"已启动 {app.name}"  # 成功
        detail = (result.stderr or result.stdout).strip()  # 失败原因
    else:  # 两个都没有
        detail = "gtk-launch 与 gio 都不可用"  # 两个都没有
    raise DesktopError(f"启动 {app.name} 失败：{detail[:300]}")  # 交给 tools 回填


def open_path(path: Path) -> str:
    path = Path(path).expanduser()  # 展开 ~
    if not path.exists():  # 不存在
        raise DesktopError(f"路径不存在：{path}")  # 不存在
    opener = shutil.which("xdg-open")  # 系统默认打开方式
    if not opener:  # 系统默认打开方式
        raise DesktopError("找不到 xdg-open，无法用默认程序打开文件")  # 找不到 xdg-open
    _spawn([opener, str(path)])  # 脱离父进程打开
    return f"已用默认程序打开 {path}"  # 已打开


def open_url(url: str) -> str:
    url = url.strip()  # 去空白
    opener = shutil.which("xdg-open")  # 默认浏览器
    if not opener:  # 默认浏览器
        raise DesktopError("找不到 xdg-open，无法打开链接")  # 找不到 xdg-open
    _spawn([opener, url])  # 脱离父进程打开
    return f"已在浏览器打开 {url[:120]}"  # 已打开


def open_target(target: str) -> str:
    """统一入口：网址 -> 文件/目录 -> 已安装应用 -> PATH 可执行文件。"""
    target = (target or "").strip()  # 规整输入
    if not target:  # 空目标
        raise DesktopError("没有指定要打开的目标")  # 空目标

    if re.match(r"^(https?://|mailto:)", target, re.IGNORECASE):  # 像网址就走浏览器
        return open_url(target)  # 像网址就交给浏览器

    path = Path(target).expanduser()  # 当路径试试
    if path.exists():  # 存在就打开
        return open_path(path.resolve())  # 存在就直接打开

    candidates = find_apps(target)  # 找应用
    if len(candidates) == 1:  # 唯一匹配
        return launch_app(candidates[0])  # 唯一匹配就启动
    if len(candidates) > 1:  # 多个匹配，让用户说清楚
        names = "、".join(app.name for app in candidates)  # 多个匹配列出来
        raise DesktopError(f"「{target}」匹配到多个应用：{names}。请用更精确的名称。")  # 让用户说清楚

    executable = shutil.which(target)  # 最后当命令名试
    if executable:  # 是可执行文件
        _spawn([executable])  # 直接启动
        return f"已启动 {target}"  # 直接启动

    raise DesktopError(f"找不到与「{target}」匹配的应用、文件或网址")  # 都找不到


# ============================================================
# 剪贴板
# ============================================================

def _run(cmd: list[str], text: str | None = None, timeout: float = 5) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=timeout)  # 统一封装


def _tk_root():
    import tkinter as tk  # 标准库 GUI，作为最后的剪贴板后端
    root = tk.Tk()  # 打开图形会话
    root.withdraw()  # 不弹窗口
    return root

def clipboard_get() -> str:
    for cmd in (
        ["wl-paste", "--no-newline"],  # Wayland
        ["xclip", "-selection", "clipboard", "-o"],  # X11
        ["xsel", "--clipboard", "--output"],  # X11 备选
    ):
        if shutil.which(cmd[0]):  # 装了才试
            result = _run(cmd)  # 执行命令
            if result.returncode == 0:  # 成功
                return result.stdout  # 成功就返回

    root = _tk_root()  # 都失败就用 tkinter
    content = root.clipboard_get()  # 从 tk 读
    root.destroy()  # 关掉窗口
    return content

def clipboard_set(text: str) -> str:
    text = str(text)  # 确保是字符串
    for cmd in (
        ["wl-copy"],  # Wayland
        ["xclip", "-selection", "clipboard"],  # X11
        ["xsel", "--clipboard", "--input"],  # X11 备选
    ):
        if shutil.which(cmd[0]):  # 装了才试
            result = _run(cmd, text=text)  # 从 stdin 喂进去
            if result.returncode == 0:  # 成功
                return f"已写入剪贴板（{len(text)} 字符）"  # 写入成功

    root = _tk_root()  # 兜底
    root.clipboard_clear()  # 清空
    root.clipboard_append(text)  # 写入
    root.update()  # 立刻生效
    root.destroy()  # 关掉窗口
    return f"已写入剪贴板（{len(text)} 字符）"  # 写入成功


# ============================================================
# 通知
# ============================================================

def notify(title: str, message: str, urgency: str = "normal") -> str:
    exe = shutil.which("notify-send")  # 系统通知命令
    if not exe:  # 系统通知命令
        raise DesktopError("找不到 notify-send（Debian/Ubuntu 可安装 libnotify-bin）")  # 找不到 notify-send
    urgency = urgency if urgency in {"low", "normal", "critical"} else "normal"  # 非法值回落
    result = _run([exe, "-a", "Viki", "-u", urgency, str(title)[:120], str(message)[:2000]], timeout=10)  # 限制长度
    if result.returncode != 0:  # 失败
        raise DesktopError(f"发送通知失败：{(result.stderr or result.stdout).strip()[:300]}")  # 失败
    return "已发送桌面通知"  # 成功


# ============================================================
# 系统状态
# ============================================================

def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace").strip()  # 读 /proc、/sys


def _human_bytes(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):  # 逐级换算
        if abs(num) < 1024 or unit == "TB":  # 到合适单位
            return f"{num:.0f} {unit}" if unit in {"B", "KB"} else f"{num:.1f} {unit}"  # 到合适单位
        num /= 1024  # 继续除
    return f"{num:.1f} TB"  # 理论上到不了


def _duration(seconds: float) -> str:
    seconds = int(max(0, seconds))  # 负数归零
    days, rest = divmod(seconds, 86400)  # 天
    hours, rest = divmod(rest, 3600)  # 小时
    minutes = rest // 60  # 分钟
    if days:  # 超过一天
        return f"{days} 天 {hours} 小时"  # 超过一天
    if hours:  # 超过一小时
        return f"{hours} 小时 {minutes} 分钟"  # 超过一小时
    return f"{minutes} 分钟"  # 只要分钟


def _os_name() -> str:
    for line in _read("/etc/os-release").splitlines():  # 找发行版名
        if line.startswith("PRETTY_NAME="):  # 找发行版名
            return line.split("=", 1)[1].strip().strip('"')  # 解析 PRETTY_NAME
    return platform.system() or "Linux"  # 找不到就退回内核名


def _memory_line() -> str | None:
    values: dict[str, int] = {}  # 解析 /proc/meminfo
    for line in _read("/proc/meminfo").splitlines():  # 解析 /proc/meminfo
        key, _, rest = line.partition(":")  # 键: 值 kB
        parts = rest.split()  # 键: 值 kB
        if parts and parts[0].isdigit():  # 存 kB
            values[key.strip()] = int(parts[0])  # 存 kB
    total = values.get("MemTotal")  # 总内存
    if not total:  # 拿不到就不显示
        return None  # 没有内存信息就跳过这段
    available = values.get("MemAvailable", values.get("MemFree", 0))  # 可用内存
    used = total - available  # 已用
    text = f"内存：{_human_bytes(used * 1024)} / {_human_bytes(total * 1024)}（{used * 100 // max(total, 1)}%）"  # 已用
    swap_total = values.get("SwapTotal", 0)  # 交换分区
    if swap_total:  # 有交换才显示
        swap_used = swap_total - values.get("SwapFree", 0)  # 有交换才显示
        text += f" · 交换：{_human_bytes(swap_used * 1024)} / {_human_bytes(swap_total * 1024)}"  # 交换用量
    return text  # 返回内存行


def _disk_line() -> str:
    usage = shutil.disk_usage(str(Path.home()))  # 家目录所在分区
    return (
        f"磁盘：/home {_human_bytes(usage.used)} / {_human_bytes(usage.total)}"
        f"（{usage.used * 100 // max(usage.total, 1)}%）"
    )


def _battery_line() -> str | None:
    batteries = sorted(Path("/sys/class/power_supply").glob("BAT*"))  # 所有电池
    parts: list[str] = []
    for battery in batteries:  # 逐个读
        capacity = _read(str(battery / "capacity"))  # 电量百分比
        status = _read(str(battery / "status"))  # Charging/Discharging
        if capacity.isdigit():  # 有数字才算
            label = f"{capacity}%"  # 电量百分比
            if status:  # 带上状态
                label += f" {status.lower()}"  # 带上状态
            parts.append(label)  # 收集
    return "电池：" + "，".join(parts) if parts else None  # 台式机没有电池


def _network_line() -> str | None:
    iface = ""  # 默认路由的网卡
    for line in _read("/proc/net/route").splitlines()[1:]:  # 跳过表头
        fields = line.split()  # 字段
        if len(fields) > 3 and fields[1] == "00000000":  # 目的地址 0.0.0.0 = 默认路由
            if int(fields[3], 16) & 0x2:  # RTF_UP 标志
                iface = fields[0]
                break  # 默认路由
    if not iface:  # 没找到
        return "网络：未发现默认路由"  # 没找到
    state = _read(f"/sys/class/net/{iface}/operstate") or "unknown"  # up/down
    return f"网络：{iface} {'已连接' if state == 'up' else state}"  # 状态


def system_status() -> str:
    now = datetime.now().astimezone()  # 带时区
    tz = now.tzname() or ""  # 时区名
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")[0]  # 桌面环境
    session = os.environ.get("XDG_SESSION_TYPE", "")  # wayland/x11
    lines = [
        f"时间：{now:%Y-%m-%d %H:%M:%S} {tz}（{_WEEKDAYS[now.weekday()]}）",  # 第一行时间
        f"主机：{platform.node()} · {_os_name()}"  # 主机名 + 发行版
        + (f" · {desktop}" if desktop else "")  # 有桌面环境就加
        + (f" ({session})" if session else ""),  # 有会话类型就加
    ]

    uptime = _read("/proc/uptime").split()  # 开机时长
    if uptime:  # 开机时长
        lines.append(f"运行：{_duration(float(uptime[0]))} · 负载：{' / '.join(f'{v:.2f}' for v in os.getloadavg())}")  # 追加运行时间

    for line in (_memory_line(), _disk_line(), _battery_line(), _network_line()):  # 逐段追加
        if line:  # 拿不到就跳过
            lines.append(line)  # 追加这一行
    return "\n".join(lines)  # 拼成多行文本
