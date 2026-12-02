"""工具层：注册表 + 桌面工具。

两个职责：
1. 给模型看：schemas() 生成 JSON Schema，随每次请求发送。
2. 替模型做：call() 执行工具，把结果（包括错误）变成字符串回填，让模型能自纠。
"""
from __future__ import annotations  # 新式类型注解

import json  # 解析模型给的参数、序列化结果
import os  # 遍历目录
import subprocess  # 执行 shell
from dataclasses import dataclass  # 工具描述结构
from pathlib import Path  # 路径
from typing import Callable  # 工具函数类型

import desktop  # 桌面动作都在这一层
from memory import Notes, canon_relation, format_notes  # 长期记忆

# 搜索时跳过的目录（. 开头的目录本来就会跳过）
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages", "dist", "build"}  # 缓存/构建目录，搜了也没用


def _display_path(path: Path) -> str:
    """家目录内的路径显示成 ~/xxx，更短也更好读。"""
    home = Path.home()  # 当前用户家目录
    return "~/" + str(path.relative_to(home)) if path.is_relative_to(home) else str(path)  # 在家目录内就用 ~ 简写


@dataclass
class Tool:
    name: str  # 工具名，模型用这个名字调用
    description: str  # 给模型看的说明
    parameters: dict  # JSON Schema
    fn: Callable[..., str]  # 真正执行的函数


class ToolRegistry:
    def __init__(self, root: Path | None = None, *, notes: Notes | None = None):
        self.root = Path(root).expanduser().resolve() if root else Path.home().resolve()  # 相对路径的基准目录
        self._notes = notes  # 延迟创建：启动时不为「可能用不到的」记忆落盘
        self._tools: dict[str, Tool] = {}  # 名字 → 工具
        self._register_builtins()  # 注册 11 个内置工具

    @property
    def notes(self) -> Notes:
        if self._notes is None:  # 第一次访问才真的打开笔记文件
            self._notes = Notes()  # 第一次用到才打开笔记文件
        return self._notes  # 之后复用同一个实例

    # ---- 给模型看的接口 ----

    def schemas(self) -> list[dict]:
        return [  # 转成 OpenAI tools 需要的格式
            {
                "type": "function",  # 固定值
                "function": {
                    "name": tool.name,  # 工具名
                    "description": tool.description,  # 说明
                    "parameters": tool.parameters,  # 参数 schema
                },
            }
            for tool in self._tools.values()  # 遍历注册表
        ]

    def names(self) -> list[str]:
        return list(self._tools)  # /tools 命令用

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool  # 同名会覆盖

    # ---- 替模型做的接口 ----

    def call(self, name: str, raw_args) -> str:
        tool = self._tools.get(name)  # 按名字找工具
        if tool is None:  # 模型编了个不存在的工具
            return f"[error] 未知工具 {name!r}。可用工具：{', '.join(self._tools)}"  # 告诉模型哪些工具可用

        args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})  # 兼容已解析的 dict
        if not isinstance(args, dict):  # 必须是对象
            return "[error] 参数必须是 JSON 对象"  # 模型给了非对象
        return str(tool.fn(**args))  # 执行并转成字符串

    # ---- 内置工具 ----

    def _register_builtins(self) -> None:
        self.add(Tool(  # open：打开应用/文件/目录/网址
            "open",
            "Open a desktop app, file, folder or URL. "
            "Examples: 'Chrome', 'vscode', '~/Downloads', 'https://example.com'.",
            {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "App name, path, or URL"},  # 目标
                },
                "required": ["target"],
            },
            self._open,
        ))
        self.add(Tool(  # search_files：按文件名搜索
            "search_files",
            "Search files by name under a directory (default: home). "
            "Skips hidden/cache folders and returns matching paths.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Part of the file name, case-insensitive"},  # 关键词
                    "path": {"type": "string", "description": "Directory to search, default root (home)"},  # 起始目录
                    "limit": {"type": "integer", "description": "Max results, default 20"},  # 条数上限
                },
                "required": ["query"],
            },
            self._search_files,
        ))
        self.add(Tool(  # list_dir：列目录
            "list_dir",
            "List files and subdirectories of a directory.",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path, default root (home)"},  # 目录
                },
            },
            self._list_dir,
        ))
        self.add(Tool(  # read_file：读文本，带行号
            "read_file",
            "Read a UTF-8 text file with line numbers. Use offset/limit for large files.",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path"},  # 文件
                    "offset": {"type": "integer", "description": "1-based first line, default 1"},  # 起始行
                    "limit": {"type": "integer", "description": "Max lines, default 400"},  # 行数
                },
                "required": ["path"],
            },
            self._read_file,
        ))
        self.add(Tool(  # write_file：写/覆盖
            "write_file",
            "Create or overwrite a UTF-8 text file (parent dirs auto-created).",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path"},  # 目标文件
                    "content": {"type": "string", "description": "Full file content"},  # 全文
                },
                "required": ["path", "content"],
            },
            self._write_file,
        ))
        self.add(Tool(  # run_shell：执行命令
            "run_shell",
            "Run a shell command in the home directory. Returns exit code, stdout and stderr. "
            "Use it for things no other tool covers (package info, scripts, git).",
            {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command"},  # 命令行
                    "timeout": {"type": "integer", "description": "Seconds, default 30"},  # 超时
                },
                "required": ["command"],
            },
            self._run_shell,
        ))
        self.add(Tool(  # clipboard：读写剪贴板
            "clipboard",
            "Read from or write to the system clipboard.",
            {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["get", "set"]},  # 读还是写
                    "text": {"type": "string", "description": "Text to copy (required when action=set)"},  # 要写的内容
                },
                "required": ["action"],
            },
            self._clipboard,
        ))
        self.add(Tool(  # notify：桌面通知
            "notify",
            "Show a desktop notification to the user.",
            {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short title"},  # 标题
                    "message": {"type": "string", "description": "Notification body"},  # 正文
                    "urgency": {"type": "string", "enum": ["low", "normal", "critical"]},  # 紧急程度
                },
                "required": ["title", "message"],
            },
            self._notify,
        ))
        self.add(Tool(  # system_status：系统状态，无参数
            "system_status",
            "Get current date/time, host, uptime, load, memory, disk, battery and network status.",
            {"type": "object", "properties": {}},  # 空 schema
            self._system_status,
        ))
        self.add(Tool(  # remember：记一条长期记忆
            "remember",
            "Save a durable fact or preference about the user (e.g. preferred editor, schedule). "
            "Use it when the user says '记住…' or shares something worth keeping.",
            {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Fact to remember"},  # 正文
                    # 下面三个可选：填了就按「主体 + 关系 = 取值」结构化存储，同键覆盖旧值
                    "subject": {"type": "string", "description": "Who/what the fact is about, e.g. 'vin'"},
                    "relation": {"type": "string", "description": "Field name, e.g. 'birthday'"},
                    "value": {"type": "string", "description": "The value, e.g. '07-07'"},
                },
                "required": ["text"],
            },
            self._remember,
        ))
        self.add(Tool(  # recall：检索长期记忆
            "recall",
            "Search previously saved memories. Empty query returns the most recent ones.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keyword(s), empty for recent"},  # 关键词
                    "limit": {"type": "integer", "description": "Max results, default 5"},  # 条数
                },
            },
            self._recall,
        ))
        self.add(Tool(  # profile：按主体取全部事实
            "profile",
            "List every saved fact about one subject (a person or project). "
            "Use it when the user asks what you know about them, or about one specific field.",
            {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Subject name, e.g. 'vin'"},  # 主体
                    "relation": {"type": "string", "description": "Only this field, e.g. 'habit'"},  # 只看某个关系
                    "limit": {"type": "integer", "description": "Max facts, default 20; 0 = all"},  # 条数上限
                },
                "required": ["subject"],
            },
            self._profile,
        ))
        self.add(Tool(  # forget：删除记忆
            "forget",
            "Delete saved facts for a subject, or for one subject.relation pair. "
            "This is irreversible.",
            {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Subject to clear"},  # 主体
                    "relation": {"type": "string", "description": "Only this field, optional"},  # 可选：只删某字段
                },
            },
            self._forget,
        ))

    # ---- 路径解析 ----

    def _resolve(self, path: str) -> Path:
        target = Path(str(path)).expanduser()  # 展开 ~
        if not target.is_absolute():  # 相对路径按 root 解释
            target = self.root / target  # 相对路径按 root 拼
        return target.resolve()  # 规范化，展开 .. 和软链接

    # ---- 工具实现 ----

    def _open(self, target: str) -> str:
        candidate = Path(str(target)).expanduser()  # 先当路径试试
        if not candidate.is_absolute():  # 相对路径
            rooted = self.root / candidate  # 「打开 Downloads」按根目录解释
            if rooted.exists():  # 确实存在才采用
                candidate = rooted  # 命中 root 下的同名路径才采用
        if candidate.exists():  # 是文件/目录
            return desktop.open_path(self._resolve(str(candidate)))  # 交给桌面层用默认程序打开
        return desktop.open_target(str(target))  # 否则交给桌面层：网址/应用名/可执行文件

    def _search_files(self, query: str, path: str = ".", limit: int = 20) -> str:
        query = str(query).strip().casefold()  # 忽略大小写
        if not query:  # 空关键词没意义
            return "[error] query 不能为空"  # 空关键词没有意义
        root = self._resolve(path)  # 起始目录
        if not root.is_dir():  # 必须是目录
            return f"[error] 不是目录：{path}"  # 必须是目录

        limit = int(limit)  # 转成整数
        hits: list[Path] = []  # 命中的文件
        for dirpath, dirnames, filenames in os.walk(root, onerror=lambda _e: None):  # 递归遍历，读不了的目录跳过
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]  # 剪掉隐藏/缓存目录
            for filename in filenames:  # 看每个文件
                if query in filename.casefold():  # 文件名包含关键词
                    hits.append(Path(dirpath) / filename)  # 记下来
                    if len(hits) >= limit:  # 够了就停
                        break  # 达到 limit 就停止
            if len(hits) >= limit:  # 外层也停
                break  # 外层也停止

        if not hits:  # 一个都没找到
            return f"在 {_display_path(root)} 下没有找到文件名包含「{query}」的文件。"  # 一个都没找到
        body = "\n".join(f"  {_display_path(p)}" for p in hits)  # 每个结果一行
        footer = "\n(已达到结果上限，可用 path 缩小范围)" if len(hits) >= limit else ""  # 提醒可能还有
        return f"找到 {len(hits)} 个结果：\n{body}{footer}"  # 报告命中数

    def _list_dir(self, path: str = ".") -> str:
        target = self._resolve(path)  # 目标目录
        if not target.exists():  # 不存在
            return f"[error] 目录不存在：{path}"  # 目录不存在
        if not target.is_dir():  # 是文件
            return f"[error] {path} 不是目录"  # 不是目录

        entries = sorted(target.iterdir(), key=lambda e: (e.is_file(), e.name.casefold()))  # 目录在前，再按名字
        lines: list[str] = []  # 输出行
        for entry in entries:  # 逐个条目
            suffix = "/" if entry.is_dir() else ""  # 目录加斜杠
            if entry.is_symlink():  # 软链接标一下
                suffix += " ->"  # 软链接加箭头
            size = "" if entry.is_dir() else f"  ({entry.stat().st_size} B)"  # 文件带大小
            lines.append(f"  {entry.name}{suffix}{size}")  # 名称 + 类型 + 大小
        return f"[{_display_path(target)} 共 {len(entries)} 项]\n" + ("\n".join(lines) or "  (空)")  # 空目录给提示

    def _read_file(self, path: str, offset: int = 1, limit: int = 400) -> str:
        target = self._resolve(path)  # 文件路径
        if not target.exists():  # 不存在
            return f"[error] 文件不存在：{path}"  # 文件不存在
        if target.is_dir():  # 是目录
            return f"[error] {path} 是目录，请用 list_dir"  # 是目录，提示换工具

        text = target.read_text(encoding="utf-8", errors="replace")  # 非 UTF-8 字节用占位符替换
        lines = text.splitlines()  # 按行切
        start = max(0, int(offset) - 1)  # 0 基下标
        end = min(len(lines), start + max(1, int(limit)))  # 结束下标
        body = "\n".join(f"{i + 1:>5}  {line}" for i, line in enumerate(lines[start:end], start))  # 行号右对齐 5 位
        header = f"[{_display_path(target)} 第 {start + 1}-{end} 行，共 {len(lines)} 行]"  # 头信息
        if end < len(lines):  # 没读完，告诉模型怎么继续
            header += f"（未读完，可用 offset={end + 1} 继续）"  # 告诉模型怎么继续读
        return header + "\n" + body  # 头信息 + 正文

    def _write_file(self, path: str, content: str) -> str:
        target = self._resolve(path)  # 目标文件
        if target.is_dir():  # 是目录
            return f"[error] {path} 是目录"  # 是目录
        existed = target.exists()  # 先记下是否已存在，用于文案
        target.parent.mkdir(parents=True, exist_ok=True)  # 父目录不存在就建
        target.write_text(content, encoding="utf-8")  # 直接覆盖
        action = "覆盖" if existed else "写入"  # 文案区分
        return f"已{action} {_display_path(target)}（{len(content)} 字符，{content.count(chr(10)) + 1} 行）"  # 写/覆盖结果

    def _run_shell(self, command: str, timeout: int = 30) -> str:
        command = str(command)  # 确保是字符串
        proc = subprocess.run(
            command, shell=True, cwd=self.root,  # 在 root 下用 shell 执行
            capture_output=True, text=True, timeout=int(timeout),  # 捕获输出、超时
        )

        parts = []  # 拼接 stdout/stderr
        if proc.stdout:  # 有标准输出
            parts.append(proc.stdout)  # 标准输出
        if proc.stderr:  # 有标准错误
            parts.append("[stderr]\n" + proc.stderr)  # 标准错误
        body = "\n".join(parts).strip() or "(无输出)"  # 都没有就给提示
        return f"[exit {proc.returncode}]\n{body}"  # 带退出码

    def _clipboard(self, action: str, text: str = "") -> str:
        action = str(action).casefold()  # 统一小写
        if action == "get":  # 读剪贴板
            content = desktop.clipboard_get()  # 读系统剪贴板
            return f"[剪贴板 {len(content)} 字符]\n{content}" if content else "(剪贴板为空)"  # 空剪贴板给提示
        if action == "set":  # 写剪贴板
            if not text:  # 没内容可写
                return "[error] action=set 时需要提供 text"  # 没有内容可写
            return desktop.clipboard_set(str(text))  # 交给桌面层
        return "[error] action 只能是 get 或 set"  # 其他动作

    def _notify(self, title: str, message: str, urgency: str = "normal") -> str:
        return desktop.notify(str(title), str(message), str(urgency))  # 直接转给桌面层

    def _system_status(self) -> str:
        return desktop.system_status()  # 直接转给桌面层

    def _remember(self, text: str, subject: str = "", relation: str = "", value: str = "") -> str:
        count = self.notes.add(str(text), subject=subject, relation=relation, value=value)  # 同键覆盖，不留僵尸条目
        if subject and relation:  # 结构化写入，回显键名便于确认
            return f"已记住 {subject}.{relation} = {value}（长期记忆共 {count} 条）。"
        return f"已记住（长期记忆共 {count} 条）。"  # 返回总条数

    def _recall(self, query: str = "", limit: int = 5) -> str:
        items = self.notes.search(str(query), limit=int(limit))  # 关键词检索
        return format_notes(items)  # 排版

    def _profile(self, subject: str, relation: str = "", limit: int = 20) -> str:
        items = self.notes.profile(str(subject))  # 精确取这个主体的全部事实
        total = len(items)  # 过滤前的总数
        relation = canon_relation(relation)  # 「习惯」→ habit
        if relation:  # 只看某个关系
            items = [i for i in items if canon_relation(i.get("relation", "")) == relation]
        if int(limit) > 0:  # 0 = 不限制
            items = items[: int(limit)]
        if not items:  # 没记录，或过滤后为空
            suffix = f".{relation}" if relation else ""
            return f"(没有关于 {subject}{suffix} 的记录)"
        body = "\n".join(  # 一行一个键值对
            f"- {i.get('relation') or 'note'} = {i.get('value') or i.get('text')}" for i in items
        )
        if len(items) < total:  # 被 relation 或 limit 截过
            body += f"\n(共 {total} 条，显示 {len(items)} 条)"
        return body

    def _forget(self, subject: str = "", relation: str = "") -> str:
        if not str(subject).strip() and not str(relation).strip():  # 至少要有条件
            return "[error] forget 需要 subject 或 relation"
        removed = self.notes.forget(str(subject), str(relation))  # 删掉匹配的条目
        return f"已删除 {removed} 条记忆"
