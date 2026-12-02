"""循环层：harness 的核心状态机。

模型只会「说」（生成 token）。这一层的全部工作，是决定它说完之后发生什么：

    拼上下文（system + 历史） -> 调模型
        ├─ 没有 tool_calls -> 这就是最终答复，本轮结束（历史保留，可继续聊）
        └─ 有   tool_calls -> 依次执行 -> 结果作为 role=tool 追加 -> 再调模型

外加三件让循环「能跑完」的事：上下文预算、轮数上限、中断兜底。
"""
from __future__ import annotations  # 允许 ChatClient | None 这类新式注解

import json  # 把非字符串字段序列化后估算 token
import platform  # 取操作系统名
from datetime import datetime  # 系统提示里的当前时间
from typing import Callable  # 事件回调的类型

from config import PRICE_INPUT_PER_M, PRICE_OUTPUT_PER_M  # 费用估算单价
from llm import ChatClient  # 模型客户端
from memory import format_notes  # 预取记忆时排版
from tools import ToolRegistry  # 工具注册表

SYSTEM_PROMPT = """
我是vin，你是 Viki，运行在用户桌面上的个人助理。你不只是聊天，你可以通过工具操作这台电脑。
当前环境：{os_name}，主目录 {root}，现在是 {now}。
你能做的事：
- 打开应用 / 文件 / 文件夹 / 网址（open）
- 搜索、查看、创建和修改文本文件（search_files / list_dir / read_file / write_file）
- 查看系统状态：时间、内存、磁盘、电池、网络（system_status）
- 读写剪贴板、发送桌面通知（clipboard / notify）
- 记住、按主体查看、删除用户的长期偏好（remember / recall / profile / forget）
- 执行 shell 命令（run_shell）

记忆约定：
- 长期记忆只在调用 remember 时写入，聊天记录本身不会自动变成记忆。所以宁可多记，不要漏记。
- 只要用户透露了关于他自己的稳定信息，就主动 remember，不需要等他说「记住」：
  · 身份与称呼：名字、昵称、年龄、生日、所在地
  · 偏好：喜欢/讨厌、习惯、风格、作息
  · 人际关系：家人、朋友、同事，以及他们的昵称和指代
  · 计划与日程：考试、旅行、截止日期、周期安排
  · 工作与学习：职业、项目、常用工具、技能
  · 长期要求：「以后都…」「每次…」这类
- 一条事实一条记忆；一句话里有多个事实就调用多次 remember。
- 尽量填 subject / relation / value：
  「我生日 7 月 7 日」→ remember(text="生日 7 月 7 日", subject="vin", relation="birthday", value="07-07")
  「编辑器用 VSCode」→ remember(text="编辑器用 VSCode", subject="vin", relation="editor", value="VSCode")
  「kin 是我朋友，MBTI 是 ISTJ」→ 两次 remember：subject="kin" relation="alias" value="朋友"；subject="kin" relation="mbti" value="ISTJ"
- subject 优先用具体的人或项目名；指代不清时用 "vin" 代表用户本人。
- 写入前拿不准是否已存在，先 recall 同一关键词；同 (subject, relation) 会覆盖旧值。
- 不要记：闲聊、情绪、一次性的临时信息、你推测出来的内容。
- 不要为了确认而打断用户；记完在回答里用一句话带过即可。
- 用户提到你不认识的人名、缩写或昵称，先 recall 查记忆，再决定是否追问。
- 删除记忆（forget）之前，先用 profile 确认要删哪一条。

工作原则：
- 先判断是否需要工具。纯知识问答、闲聊，直接回答，不要调用工具。
- 时间、文件内容、系统状态这类事实，必须用工具确认，不要凭空编造。
- 只做用户要求的事；目标有歧义时先用一句话确认，不要擅自扩大范围。
- 修改文件、执行命令之前，先说明你准备做什么。
- 工具返回 [error] 时先读懂原因，再换一种做法，不要重复同一个失败调用。
- 用中文回答，简洁，先给结论；不要复述工具调用过程。
"""


CAPTURE_PROMPT = """从用户这句话里提取值得长期记住的事实。
只输出 JSON 数组，不要解释，不要代码块。每项包含四个字段：
{"text": "完整的一句话", "subject": "主体，用户本人用 vin", "relation": "字段名，如 birthday/habit/job", "value": "取值"}
没有可记的就输出 []。
不要提取：问题、寒暄、情绪、一次性的临时信息、你推测出来的内容。
示例输入：我生日 7 月 7 日
示例输出：[{"text": "生日 7 月 7 日", "subject": "vin", "relation": "birthday", "value": "07-07"}]
"""


def estimate_tokens(text: str) -> int:
    """粗略估算 token：中文按 1 字 1 个，其余按 4 字符 1 个。只用于上下文裁剪。"""
    if not text:  # 空串
        return 0
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff")  # 中日韩字符
    return cjk + (len(text) - cjk) // 4 + 1  # 其余字符按 4:1 估


def _message_tokens(message: dict) -> int:
    """单条消息的 token 数（含固定协议开销）。"""
    total = 4  # 每条消息有约 4 token 的角色/分隔开销
    for value in message.values():  # 把每个字段都算进去
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)  # 非字符串先序列化
        total += estimate_tokens(text)  # 累加
    return total  # 累加


def context_size(messages: list[dict]) -> int:
    return sum(_message_tokens(m) for m in messages) + 2  # 所有消息之和 + 回复预留


def fit_context(system: dict, history: list[dict], budget_tokens: int) -> list[dict]:
    """按 token 预算裁剪历史，以 assistant 为界整段丢弃。

    不能留下孤立的 tool 消息（服务端会 400），也必须保留最后一条消息。
    单条消息本身超预算时不截断，原样发出。
    """
    body = [dict(m) for m in history]  # 复制一份，别改到原历史
    sizes = [_message_tokens(m) for m in body]  # 每条消息的 token，只算这一次
    total = _message_tokens(system) + sum(sizes) + 2  # 整个窗口的 token

    if total <= budget_tokens:  # 装得下就直接用
        return [system] + body

    while body and body[0].get("role") == "tool":  # 开头的 tool 没有配对的 assistant，必须剥掉
        total -= sizes.pop(0)  # 减掉它的 token
        body.pop(0)

    while body and len(body) > 1 and total > budget_tokens:  # 还超就继续丢最旧的轮次
        idx = next((i for i, m in enumerate(body) if m.get("role") == "assistant"), None)  # 找第一条 assistant
        if idx is None:  # 没有 assistant（全是 user/tool），只能丢第一条
            total -= sizes.pop(0)  # 减掉这条
            body.pop(0)
            continue
        end = idx + 1  # 从 assistant 后一位开始
        while end < len(body) and body[end].get("role") == "tool":  # 连同它后面的 tool 结果一起丢
            end += 1
        if end >= len(body):  # 已经到末尾，再丢就没有上下文了
            break
        total -= sum(sizes[:end])  # 整段丢掉的 token
        body = body[end:]  # 整段丢弃
        sizes = sizes[end:]

    return [system] + body  # 兜底：可能仍超预算，交给服务端裁决


class Agent:
    def __init__(
        self,  # 客户端
        client: ChatClient,  # 模型客户端
        tools: ToolRegistry,  # 工具注册表
        *,  # 关键字参数
        system_prompt: str = SYSTEM_PROMPT,  # 允许替换系统提示
        max_turns: int = 20,  # 单次任务最多几轮工具调用
        context_tokens: int = 16000,  # 上下文预算
        on_event: Callable[[dict], None] | None = None,  # 事件回调（打印/trace）
    ):
        self.client = client  # 保存客户端
        self.tools = tools  # 保存工具表
        self.system_prompt = system_prompt  # 保存提示模板
        self.max_turns = max_turns  # 保存轮数上限
        self.context_tokens = context_tokens  # 保存预算
        self.on_event = on_event  # 保存回调
        self.history: list[dict] = []  # 唯一的状态：跨轮对话历史（不含 system）
        self.usage = {"prompt": 0, "completion": 0, "total": 0, "cache_hit": 0}  # 本次会话累计
        self.turn_usage = {"prompt": 0, "completion": 0, "total": 0, "cache_hit": 0}  # 单轮累计

    def reset(self) -> None:
        self.history = []  # /new 用：清空上下文
        self.usage = {"prompt": 0, "completion": 0, "total": 0, "cache_hit": 0}  # 会话用量归零
        self.turn_usage = {"prompt": 0, "completion": 0, "total": 0, "cache_hit": 0}  # 单轮也归零

    def load_history(self, messages: list[dict]) -> None:
        self.history = [m for m in messages if m.get("role") in {"user", "assistant", "tool"}]  # 只恢复合法角色

    def estimated_tokens(self) -> int:
        return context_size([self.system_message()] + self.history)  # 给 /status 显示当前窗口

    def _memory_context(self, task: str) -> str:
        """按本轮任务预取相关记忆，拼进 system，减少「不知道就先问」的情况。"""
        hits = self.tools.notes.search(task, limit=3)  # 最多 3 条，控制 token
        return format_notes(hits) if hits else ""  # 没有命中就返回空

    def _add_usage(self, completion, window: list[dict], turn: bool = True) -> None:
        """累加服务端返回的 usage；没有就本地粗估。turn=False 表示只记会话、不记单轮。"""
        usage = completion.usage or {}  # 有的服务端不带 usage
        prompt = int(usage.get("prompt_tokens") or context_size(window))  # 输入
        completion_tokens = int(usage.get("completion_tokens") or estimate_tokens(completion.content))  # 输出
        total = int(usage.get("total_tokens") or prompt + completion_tokens)  # 合计
        cache = int(usage.get("prompt_cache_hit_tokens")  # DeepSeek 的缓存命中
                    or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")  # OpenAI 的写法
                    or 0)
        buckets = [self.usage, self.turn_usage] if turn else [self.usage]  # 抽取调用只记会话
        for bucket in buckets:
            bucket["prompt"] += prompt
            bucket["completion"] += completion_tokens
            bucket["total"] += total
            bucket["cache_hit"] += cache

    def turn_usage_line(self) -> str:
        """本轮结束后打印的一行服务端用量。"""
        u = self.turn_usage
        return f"[usage] prompt={u['prompt']} completion={u['completion']} total={u['total']} cache_hit={u['cache_hit']}"

    def estimated_cost(self) -> float:
        """按 config 里的单价估算本次会话费用（元）。"""
        return (self.usage["prompt"] / 1e6 * PRICE_INPUT_PER_M
                + self.usage["completion"] / 1e6 * PRICE_OUTPUT_PER_M)

    def system_message(self) -> dict:
        now = datetime.now().astimezone()  # 带时区的当前时间
        content = self.system_prompt  # 从模板开始
        content = content.replace("{os_name}", platform.system() or "Linux")  # 填操作系统
        content = content.replace("{root}", str(self.tools.root))  # 填根目录
        content = content.replace("{now}", now.strftime("%Y-%m-%d %H:%M %A"))  # 填当前时间
        return {"role": "system", "content": content}  # 返回 system 消息

    def run(self, task: str, on_text: Callable[[str], None] | None = None) -> str:
        task = str(task).strip()  # 规整输入
        if not task:  # 空任务直接返回
            return ""  # 空任务
        self.history.append({"role": "user", "content": task})  # 用户消息进历史
        self.turn_usage = {"prompt": 0, "completion": 0, "total": 0, "cache_hit": 0}  # 单轮用量从零开始
        memory = self._memory_context(task)  # 先查一次记忆，供本轮参考
        last_text = ""  # 记住最后一次模型输出，供轮数耗尽时返回

        for turn in range(1, self.max_turns + 1):  # 最多 max_turns 轮
            system = self.system_message()  # 基础系统提示
            if memory:  # 有相关记忆就附在 system 末尾（不写进 history）
                system["content"] += "\n\n可能相关的长期记忆（供参考，不要生硬复述）：\n" + memory
            window = fit_context(system, self.history, self.context_tokens)  # 本轮窗口
            self._emit("request", turn=turn, messages=window)  # 通知观察者：要发请求了

            completion = self.client.chat(  # 调模型；有回调就走流式
                window, tools=self.tools.schemas(),
                stream=on_text is not None, on_text=on_text,
            )
            self._add_usage(completion, window)  # 累计 token

            self._emit(  # 通知观察者：收到响应
                "response", turn=turn, content=completion.content, usage=completion.usage,
                tool_calls=[
                    {"id": c.id, "name": c.name, "arguments": c.arguments}
                    for c in completion.tool_calls  # 逐个工具调用
                ],
            )
            last_text = completion.content  # 记录本次文本

            assistant: dict = {"role": "assistant", "content": completion.content}  # 组装 assistant 消息
            if completion.tool_calls:  # 有工具调用就按 OpenAI 格式补字段
                assistant["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                    for call in completion.tool_calls  # 列表
                ]
            self.history.append(assistant)  # 入库

            if not completion.tool_calls:  # 没有工具调用 = 本轮结束
                if completion.finish_reason == "length":  # 输出被 max_tokens 截断
                    return (completion.content + "\n[harness] 输出达到 max_tokens 上限，可能被截断。").strip()  # 输出被截断
                return completion.content or "(模型没有返回内容)"  # 正常答复

            self._emit("tools_start", turn=turn)  # 通知观察者：开始执行工具
            for call in completion.tool_calls:  # 一条 assistant 可能带多个调用
                result = self.tools.call(call.name, call.arguments)  # 执行
                self._emit("tool", turn=turn, name=call.name, arguments=call.arguments, result=result)  # 通知观察者
                self.history.append({"role": "tool", "tool_call_id": call.id, "content": result})  # 结果入库

        return f"[harness] 达到最大轮数 {self.max_turns}，任务未完成。最后输出：\n{last_text}"  # 轮数耗尽

    def capture(self, text: str) -> int:
        """从用户这句话里抽取长期事实写进记忆，返回写入条数。"""
        messages = [  # 一次独立的轻量调用，不带工具
            {"role": "system", "content": CAPTURE_PROMPT},
            {"role": "user", "content": text},
        ]
        completion = self.client.chat(messages, temperature=0, max_tokens=400)  # 只要 JSON
        self._add_usage(completion, messages, turn=False)  # 抽取只算会话，不算单轮
        raw = completion.content.strip()  # 模型输出
        start, end = raw.find("["), raw.rfind("]")  # 容忍前后有说明文字或代码块
        if start < 0 or end <= start:  # 没有数组
            return 0
        try:  # 模型输出不保证是合法 JSON，坏了解析就当没抽到
            items = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            return 0
        count = 0  # 实际写入条数
        for item in items:  # 逐条落库
            if not isinstance(item, dict) or not item.get("text"):  # 跳过空条目
                continue
            self.tools.notes.add(
                str(item["text"]),
                subject=str(item.get("subject") or ""),
                relation=str(item.get("relation") or ""),
                value=str(item.get("value") or ""),
            )
            count += 1
        return count

    def _emit(self, kind: str, **data) -> None:
        if self.on_event:  # 没有回调就什么都不做
            self.on_event({"kind": kind, **data})  # 统一事件出口
