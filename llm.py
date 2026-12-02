"""模型层：一个最小的 OpenAI 兼容 chat client（只用标准库）。

不绑定具体服务：把 base_url 换成 DeepSeek / vLLM / Ollama / llama-server，
上层 harness 一行都不用改。

API Key 只从环境变量 DEEPSEEK_API_KEY 读，见 config.resolve_api_key()。
"""
from __future__ import annotations  # 允许 Path | None 这类新式类型注解

import json  # 组装请求体、解析响应
import urllib.request  # 只用标准库发 HTTP POST
from dataclasses import dataclass, field  # 两个轻量数据结构

from config import resolve_api_key  # Key 的读取封在 config 里


@dataclass
class ToolCall:
    id: str  # 服务端给的调用 id，回填 tool 消息时要原样带回
    name: str  # 工具名，对应 ToolRegistry 里注册的名字
    arguments: str  # 原始 JSON 字符串。故意不在这里解析：解析失败要能回传给模型自纠。


@dataclass
class Completion:
    content: str  # 模型说的话（可能为空，比如只返回工具调用时）
    tool_calls: list[ToolCall] = field(default_factory=list)  # 要执行的工具，可为空
    finish_reason: str = ""  # stop / length / tool_calls
    usage: dict = field(default_factory=dict)  # prompt/completion token 统计


class ChatClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        timeout: float = 180,  # 单次请求超时，秒
    ):
        self.base_url = base_url.rstrip("/")  # 去掉结尾斜杠，避免拼出双斜杠
        self.url = self.base_url + "/chat/completions"  # OpenAI 兼容的固定路径
        self.model = model  # 请求里要带的模型名
        self.timeout = timeout  # 传给 urlopen
        self.api_key = resolve_api_key()  # 只从环境变量读

    def chat(self, messages, tools=None, *, temperature: float = 0.3, max_tokens: int = 8192,
             stream: bool = False, on_text=None) -> Completion:
        payload = {  # 组装 OpenAI 兼容的请求体
            "model": self.model,  # 模型名
            "messages": messages,  # system + 历史 + 本轮
            "temperature": temperature,  # 0.3 偏稳定
            "max_tokens": max_tokens,  # 单次输出上限
        }
        if tools:  # 有工具才带 tools 字段
            payload["tools"] = tools  # 工具 JSON Schema 列表
            payload["tool_choice"] = "auto"  # 让模型自己决定是否调用

        if stream:  # 流式：边收边把文本片段交给回调
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}  # 让服务端把 usage 一起发回来
            return self._parse_stream(payload, on_text)

        return self._parse(self._post(payload))  # 非流式：一次拿到完整 JSON

    # ---- 传输 ----

    def _post(self, payload) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")  # 保留中文，转成字节
        headers = {"Content-Type": "application/json"}  # 标准 JSON 头
        if self.api_key:  # 有 key 才加认证头
            headers["Authorization"] = f"Bearer {self.api_key}"  # 有 key 才加认证头

        request = urllib.request.Request(self.url, data=body, headers=headers)  # 构造请求
        with urllib.request.urlopen(request, timeout=self.timeout) as resp:  # 发出去，异常直接抛给上层
            return json.loads(resp.read())  # 响应体是 JSON

    def _parse_stream(self, payload, on_text=None) -> Completion:
        """读 SSE：逐行解析 data:，文本立刻回调，工具调用按 index 拼起来。"""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")  # 请求体
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}  # 要 SSE
        if self.api_key:  # 有 key 才加认证头
            headers["Authorization"] = f"Bearer {self.api_key}"

        request = urllib.request.Request(self.url, data=body, headers=headers)  # 构造请求
        content: list[str] = []  # 累积正文
        calls: dict[int, dict] = {}  # index -> {id, name, arguments}
        finish = ""  # 结束原因
        usage: dict = {}  # token 用量

        with urllib.request.urlopen(request, timeout=self.timeout) as resp:  # 建立连接
            if "json" in resp.headers.get_content_type():  # 服务端没按 SSE 返回：退回普通解析
                return self._parse(json.loads(resp.read()))
            for raw in resp:  # 逐行读
                line = raw.decode("utf-8", errors="replace").strip()  # 一行一个事件
                if not line.startswith("data:"):  # 空行/注释跳过
                    continue
                data = line[5:].strip()  # 去掉 "data:"
                if data == "[DONE]":  # 结束标记
                    break
                chunk = json.loads(data)  # 一个增量包
                usage = chunk.get("usage") or usage  # 最后一个包通常带 usage
                for choice in chunk.get("choices") or []:  # 通常只有一个
                    delta = choice.get("delta") or {}  # 增量内容
                    piece = delta.get("content") or ""  # 文本片段
                    if piece:
                        content.append(piece)  # 累积
                        if on_text:  # 实时打印
                            on_text(piece)
                    for tc in delta.get("tool_calls") or []:  # 工具调用也是分片来的
                        slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):  # id 只来一次
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}  # 名字和参数
                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
                    if choice.get("finish_reason"):  # stop / tool_calls / length
                        finish = choice["finish_reason"]

        tool_calls = [  # 按 index 顺序还原
            ToolCall(id=v["id"] or f"call_{i}", name=v["name"], arguments=v["arguments"] or "{}")
            for i, v in sorted(calls.items())
        ]
        return Completion("".join(content).strip(), tool_calls, finish, usage)  # 与普通响应同构

    # ---- 归一化 ----

    @staticmethod
    def _parse(data) -> Completion:
        choice = data["choices"][0]  # 取第一个候选
        msg = choice["message"]  # 里面的 message 才是模型输出

        calls: list[ToolCall] = []  # 收集工具调用
        for i, raw in enumerate(msg.get("tool_calls") or []):  # 可能没有 tool_calls
            fn = raw.get("function") or {}  # 工具名和参数在 function 字段里
            args = fn.get("arguments")  # 参数是 JSON 字符串
            if not isinstance(args, str):  # 少数实现会直接给对象
                args = json.dumps(args or {}, ensure_ascii=False)  # 统一成字符串
            calls.append(  # 逐个转成 ToolCall
                ToolCall(
                    id=raw.get("id") or f"call_{i}",  # 没有 id 就补一个
                    name=fn.get("name") or "",  # 工具名
                    arguments=args,  # 原始参数字符串
                )
            )

        return Completion(  # 收敛成统一结构
            content=(msg.get("content") or "").strip(),  # 去掉首尾空白
            tool_calls=calls,  # 工具调用列表
            finish_reason=choice.get("finish_reason") or "",  # 结束原因
            usage=data.get("usage") or {},  # token 用量
        )
