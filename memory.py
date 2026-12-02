"""记忆层：会话历史（短期）+ 长期笔记。

- Session：把一轮轮 messages 落盘成 JSONL，下次 `--continue` 能接着聊。
- Notes：remember / recall 背后的持久化事实库，用 jieba 分词后做关键词检索。

刻意保持简单：不引入向量库，不做摘要。数据都在 `data/` 下，可直接备份或删除。
"""
from __future__ import annotations  # 新式类型注解

import json  # 读写 JSONL
import logging  # 压掉 jieba 的加载日志
import time  # 时间戳与文件名
import warnings  # 压掉 jieba 间接依赖触发的弃用警告
from pathlib import Path  # 路径操作

from config import NOTES_PATH, SESSIONS_DIR, ensure_data_dirs  # 数据目录与笔记路径

warnings.filterwarnings("ignore", message="pkg_resources is deprecated")  # 必须在 import jieba 之前

import jieba  # 中文分词

jieba.setLogLevel(logging.WARNING)  # 首次加载词典时不往 stderr 打 "Building prefix dict"

_STOPWORDS = {  # 检索时忽略的虚词：切出来也没信息量
    "的", "了", "是", "我", "你", "他", "她", "它", "在", "有", "和", "与",
    "吗", "呢", "啊", "呀", "这", "那", "什么", "哪", "哪个", "多少", "怎么", "如何",
}


_SYNONYMS = {  # 查询词 → 规范关系名：让「习惯」也能命中 relation=habit
    "习惯": "habit",  # habit
    "喝": "drink", "喝的": "drink", "饮料": "drink", "饮品": "drink",  # drink
    "编辑器": "editor", "ide": "editor",  # editor
    "生日": "birthday",  # birthday
    "住": "city", "住在": "city", "城市": "city",  # city
    "工作": "job", "职业": "job",  # job
    "名字": "name", "叫": "name",  # name
    "手机": "phone", "电话": "phone",  # phone
    "邮箱": "email", "邮件": "email",  # email
}


def _terms(text: str) -> list[str]:
    """用 jieba 把查询切成词，丢掉标点、单字和虚词；同义词会扩展成规范词。"""
    words: list[str] = []
    for word in jieba.lcut_for_search(text):
        if word in _STOPWORDS or not word.isalnum():  # 虚词和标点不要
            continue
        if len(word) > 1:  # 多字词直接留下
            words.append(word)
        mapped = _SYNONYMS.get(word)  # 「喝」这种单字靠同义词救回来
        if mapped:
            words.append(mapped)
    return list(dict.fromkeys(words))  # 去重保序


def canon_relation(value: str) -> str:
    """把「习惯」「habit」这类叫法统一成规范关系名。"""
    key = str(value or "").strip().casefold()  # 统一小写
    return _SYNONYMS.get(key, key)  # 能映射就映射，不能就原样


# ============================================================
# 会话历史
# ============================================================

class Session:
    """一个 JSONL 会话文件，每行一条 OpenAI 格式的 message。"""

    def __init__(self, path: Path):
        self.path = path  # 会话文件路径
        self._written = 0  # 已经写进文件的消息条数，增量追加用

    @property
    def id(self) -> str:
        return self.path.stem  # 去掉 .jsonl 的名字，如 20261116-0900 就是会话 id

    @classmethod
    def create(cls) -> "Session":
        ensure_data_dirs()  # 确保 data/sessions 存在
        base = time.strftime("%Y%m%d-%H%M%S")  # 用当前时间做文件名
        path = SESSIONS_DIR / f"{base}.jsonl"  # 先试这个名字
        n = 1  # 同秒冲突时的序号
        while path.exists():  # 已经被占用就加 -2、-3
            n += 1  # 冲突时序号加一
            path = SESSIONS_DIR / f"{base}-{n}.jsonl"  # 换成带序号的名字
        path.touch()  # 先建空文件占位
        return cls(path)  # 返回会话对象

    @classmethod
    def latest(cls) -> "Session | None":
        if not SESSIONS_DIR.is_dir():  # 还没建过目录
            return None  # 目录不存在
        files = sorted(SESSIONS_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)  # 按修改时间倒序
        return cls(files[0]) if files else None  # 取最新一个；没有就 None

    def save(self, messages: list[dict]) -> None:
        """增量追加本轮新消息；每 50 条（或消息倒退）整份压缩重写一次。"""
        ensure_data_dirs()  # 目录可能被删过
        if len(messages) < self._written or len(messages) - self._written >= 50:  # 需要压缩或回退
            self._rewrite(messages)
            return
        if len(messages) == self._written:  # 没有新消息
            return
        with self.path.open("a", encoding="utf-8") as fh:  # 追加模式，只写新增
            for msg in messages[self._written:]:  # 从游标位置往后写
                fh.write(json.dumps(msg, ensure_ascii=False) + "\n")  # 保留中文
        self._written = len(messages)  # 更新游标

    def _rewrite(self, messages: list[dict]) -> None:
        """整份重写：先写 .tmp 再原子替换，并重置游标。"""
        tmp = self.path.with_suffix(".tmp")  # 先写临时文件
        with tmp.open("w", encoding="utf-8") as fh:  # 打开临时文件
            for msg in messages:  # 每条消息一行
                fh.write(json.dumps(msg, ensure_ascii=False) + "\n")  # 保留中文
        tmp.replace(self.path)  # 原子替换，旧文件瞬间被换掉
        self._written = len(messages)  # 游标跟上

    def load(self) -> list[dict]:
        messages: list[dict] = []  # 结果列表
        for line in self.path.read_text(encoding="utf-8").splitlines():  # 逐行读
            if line.strip():  # 跳过空行
                msg = json.loads(line)  # 坏行会直接抛，方便发现
                if msg.get("role"):  # 只收有角色字段的消息
                    messages.append(msg)  # 收进结果
        self._written = len(messages)  # 载入的都已写盘，游标对齐
        return messages  # 返回历史


# ============================================================
# 长期笔记
# ============================================================

# 一条笔记有两种形态：
#   结构化：{"ts","subject","relation","value","text"} —— 主体 + 关系 + 取值
#   自由文本：{"ts","text"} —— 兼容老数据，没有主体
# 结构化能让「我的生日是哪天」这类问题直接按 subject 取全部事实，
# 不用在回答时把几条笔记临时拼起来。

REL_ALIAS = "alias"  # 专门存别名（vin = dad = the user），检索时先解析别名


def _clean(value: object) -> str:
    """压掉连续空白，去掉首尾空格，统一成一行。"""
    return " ".join(str(value or "").split())


def _haystack(item: dict) -> str:
    """把一条笔记摊平成检索用字符串：主体、关系、取值、正文都算。"""
    parts = [str(item.get(key, "")) for key in ("subject", "relation", "value", "text")]  # 四个字段都参与
    return " ".join(part for part in parts if part).casefold()  # 空字段跳过，统一小写


class Notes:
    """长期记忆：JSONL 存储，支持按主体查、按关键词查、更新与删除。

    与旧版的区别：新增 subject/relation/value 三个字段，同 (subject, relation)
    再写一次会覆盖旧值，而不是追加一条永远删不掉的历史。
    """

    def __init__(self, path: Path = NOTES_PATH):
        self.path = Path(path)  # 笔记文件路径
        self.path.parent.mkdir(parents=True, exist_ok=True)  # 父目录不存在就建

    # ---------- 读写 ----------

    def _read(self) -> list[dict]:
        if not self.path.exists():  # 还没写过
            return []
        items = []
        for line in self.path.read_text(encoding="utf-8").splitlines():  # 逐行解析
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue  # 坏行跳过，不让一条脏数据毁掉整个记忆库
            if item.get("text") or item.get("subject"):
                items.append(item)
        return items

    def _write(self, items: list[dict]) -> None:
        """整份原子重写：先写临时文件再替换，中断也不会留下半行。"""
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for item in items:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        tmp.replace(self.path)

    # ---------- 写入 ----------

    def add(self, text: str, subject: str = "", relation: str = "", value: str = "") -> int:
        """记一条。给了 subject + relation 就按「upsert」处理：覆盖同键旧值。"""
        entry = {"ts": time.strftime("%Y-%m-%d %H:%M")}
        subject = _clean(subject).casefold()  # 主体统一小写，避免 Vin / vin 分裂
        relation = _clean(relation).casefold()  # 关系名同理
        if subject:
            entry["subject"] = subject
        if relation:
            entry["relation"] = relation
        if _clean(value):
            entry["value"] = _clean(value)
        entry["text"] = _clean(text)[:2000]  # 正文保留人类可读的一句话

        items = self._read()
        if subject and relation:  # 结构化：先删掉同一个键的旧条目
            items = [
                it for it in items
                if not (it.get("subject") == subject and it.get("relation") == relation)
            ]
        elif not subject and not relation:  # 自由文本：完全重复就不写了
            if any(it.get("text") == entry["text"] and not it.get("subject") for it in items):
                return len(items)
        items.append(entry)
        self._write(items)
        if len(items) > 500:          # 超过 500 条自动合并一次
            self.compact()
        return len(items)

    def upsert(self, subject: str, relation: str, value: str, text: str = "") -> int:
        """显式版 add：主体 + 关系 + 取值。"""
        return self.add(text or f"{subject}.{relation} = {value}", subject=subject, relation=relation, value=value)

    def forget(self, subject: str = "", relation: str = "") -> int:
        """删掉某个主体（或某主语的某个关系）的全部条目，返回删除条数。"""
        subject = _clean(subject).casefold()
        relation = _clean(relation).casefold()
        if not subject and not relation:  # 不允许无条件清库
            raise ValueError("forget 需要 subject 或 relation，不能为空")
        items = self._read()
        kept = [
            it for it in items
            if not ((not subject or it.get("subject") == subject) and (not relation or it.get("relation") == relation))
        ]
        removed = len(items) - len(kept)
        if removed:
            self._write(kept)
        return removed

    def compact(self) -> int:
        """合并重复条目：结构化按 (subject, relation) 留最新，自由文本按正文去重。"""
        items = self._read()
        seen: dict[tuple, int] = {}  # 键 -> 在结果里的下标
        merged: list[dict] = []
        for item in items:
            if item.get("subject") and item.get("relation"):
                key = ("s", item["subject"], item["relation"])
            else:
                key = ("t", item.get("text", ""))
            if key in seen:
                merged[seen[key]] = item  # 后来的覆盖前面的（时间更新）
            else:
                seen[key] = len(merged)
                merged.append(item)
        if len(merged) != len(items):
            self._write(merged)
        return len(merged)

    # ---------- 读取 ----------

    def all(self) -> list[dict]:
        return self._read()

    def resolve(self, term: str) -> str:
        """把 dad / mom / the user 这类叫法解析成主体名。解析不出就原样返回。"""
        term = _clean(term).casefold()
        if not term:
            return ""
        for item in self._read():
            subject = item.get("subject", "")
            if not subject:
                continue
            if item.get("relation") == REL_ALIAS and term in _haystack(item):
                return subject  # 命中了别名行
            if term == subject:
                return subject
        return term

    def profile(self, subject: str) -> list[dict]:
        """某主体的全部事实，按关系名排序。这就是「你了解我什么」的正确答法。"""
        subject = self.resolve(subject)
        items = [it for it in self._read() if it.get("subject") == subject]
        return sorted(items, key=lambda it: (it.get("relation", ""), it.get("ts", "")))

    def search(self, query: str = "", limit: int = 5) -> list[dict]:
        items = self._read()
        if not items:
            return []
        query = _clean(query).casefold()
        if not query:  # 空查询 = 看最近的
            return items[-limit:][::-1]

        # 查询里出现别名时，把对应主体也算作检索词，这样 "dad" 也能命中 vin 的事实
        terms = _terms(query)  # jieba 分词后再检索
        extra = {self.resolve(t) for t in terms}
        terms = list(dict.fromkeys(terms + [t for t in extra if t]))

        scored: list[tuple[float, dict]] = []
        for item in items:
            haystack = _haystack(item)
            score = 0.0
            if query in haystack:  # 整串命中给高分
                score += 10
            for term in terms:
                if term in haystack:  # 分词后命中整词
                    score += 3
            if score > 0:
                # 结构化条目略微加权：同分时优先给出可拼接的事实，而不是散文
                score += 0.5 if item.get("subject") else 0.0
                scored.append((score, item))

        scored.sort(key=lambda pair: (pair[0], pair[1].get("ts", "")), reverse=True)
        return [item for _, item in scored[:limit]]


def format_notes(items: list[dict]) -> str:
    """结构化条目显示成 subject.relation = value，自由条目原样显示。"""
    if not items:
        return "(没有找到相关记忆)"
    lines = []
    for item in items:
        ts = item.get("ts", "?")
        subject = item.get("subject")
        relation = item.get("relation")
        if subject and relation:
            head = f"{subject}.{relation}"
            if item.get("value"):
                head += f" = {item['value']}"
            text = item.get("text", "")
            if text and text not in head:
                head += f"   # {text}"
            lines.append(f"[{ts}] {head}")
        else:
            lines.append(f"[{ts}] {item.get('text', '')}")
    return "\n".join(lines)
