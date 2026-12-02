"""Viki 桌面助理 —— 基于最小 agent harness 改造。

    python3 harness.py "帮我把 Downloads 里最新的 PDF 打开"
    python3 harness.py                    # 交互式 REPL（多轮对话）
    python3 harness.py --continue         # 接着上次的会话聊

只依赖 Python 标准库。默认连接 DeepSeek，也可指向任何 OpenAI 兼容服务。
"""
from __future__ import annotations  # 新式类型注解

import argparse  # 命令行参数
import json  # trace 事件序列化
import sys  # 退出码
import time  # 时间戳
from pathlib import Path  # 路径

from config import (  # 默认值与配置读取
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    TRACES_DIR,
)
from llm import ChatClient  # 模型客户端
from loop import Agent  # 核心状态机
from memory import Session, format_notes  # 会话与长期记忆
from tools import ToolRegistry  # 工具注册表

__version__ = "0.2.0"  # --version 用


def clip(text: str, n: int) -> str:
    text = " ".join(str(text).split())  # 把所有空白压成单个空格，避免换行刷屏
    return text if len(text) <= n else text[: n - 1] + "…"  # 超长就截断并加省略号


class Tracer:
    def __init__(self, trace_path: Path | None):
        self.trace_path = trace_path  # 为 None 表示不写 trace

    def __call__(self, event: dict) -> None:
        if self.trace_path:  # 写 trace
            with self.trace_path.open("a", encoding="utf-8") as fh:  # 追加一行 trace
                fh.write(json.dumps({"t": time.strftime("%H:%M:%S"), **event}, ensure_ascii=False) + "\n")  # 一行一个事件


def _stream(text: str) -> None:
    """流式回调：来一段打印一段，不换行。"""
    print(text, end="", flush=True)


def _capture(agent: Agent, text: str) -> None:
    """跑完一轮后自动抽取长期记忆；失败只说一句，不影响会话。"""
    try:
        agent.capture(text)
    except Exception as exc:  # 抽取是附加动作，坏了不该影响主流程
        print(f"[记忆] 抽取失败：{type(exc).__name__}: {exc}")


def read_task() -> str:
    """读一条任务：首行之后继续读到空行，方便粘贴多行文本。"""
    first = input("\nVin> ")  # 首行
    if not first.strip():  # 直接回车 = 跳过
        return ""
    if first.strip().startswith("/"):  # 斜杠命令保持单行
        return first.strip()
    lines = [first]  # 已读到的行
    while True:
        more = input("... ")  # 续行提示
        if not more.strip():  # 空行提交
            break
        lines.append(more)
    return "\n".join(lines).strip()  # 多行拼成一条消息


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="viki",
        description="Viki 桌面助理：能操作你桌面的最小 agent。",
    )
    p.add_argument("task", nargs="*", help="一次性任务；留空进入交互模式")  # 位置参数
    p.add_argument("--base-url", default=DEFAULT_BASE_URL)  # 默认 DeepSeek，可用参数覆盖
    p.add_argument("--model", default=DEFAULT_MODEL)  # 默认 deepseek-flash
    p.add_argument("--root", default="~", help="相对路径的基准目录（也是 shell 工作目录），默认家目录")
    p.add_argument("--max-turns", type=int, default=20, help="单次任务最多几轮工具调用")
    p.add_argument("--context-tokens", type=int, default=16000, help="上下文裁剪预算(token)")
    p.add_argument("--trace-dir", type=Path, default=TRACES_DIR, help="JSONL 轨迹目录")
    p.add_argument("--continue", dest="resume", action="store_true", help="恢复最近的会话")  # 布尔开关
    p.add_argument("--no-session", action="store_true", help="不保存会话历史")
    p.add_argument("--version", action="version", version=f"viki {__version__}")  # 打印版本后退出
    return p.parse_args()  # 解析并返回


def build_agent(args: argparse.Namespace) -> Agent:
    root = Path(args.root).expanduser().resolve()  # 展开 ~ 并转绝对路径
    if not root.is_dir():  # 根目录必须存在
        sys.exit(f"根目录不存在：{root}")  # 根目录必须存在

    args.trace_dir.mkdir(parents=True, exist_ok=True)  # 确保 trace 目录存在
    trace_path: Path | None = args.trace_dir / time.strftime("run-%Y%m%d-%H%M%S.jsonl")  # 本次运行一个文件
    client = ChatClient(args.base_url, args.model)  # 建模型客户端

    tools = ToolRegistry(root)  # 建工具表，root 是相对路径基准
    agent = Agent(  # 装配 agent
        client,  # 客户端
        tools,  # 工具表
        max_turns=args.max_turns,  # 轮数上限
        context_tokens=args.context_tokens,  # 上下文预算
        on_event=Tracer(trace_path),  # 只写 trace，不打印
    )
    return agent  # 返回装配好的 agent


def handle_command(line: str, agent: Agent, session: Session | None) -> tuple[bool, Session | None]:
    """返回 (是否退出 REPL, 当前会话)。"""
    command, _, rest = line.partition(" ")  # 以第一个空格切成命令和参数
    command = command.casefold()  # 统一小写，/EXIT 也能用

    if command in ("/exit", "/quit", "/q"):  # 退出
        return True, session  # 退出 REPL
    if command in ("/help", "/h", "/?"):  # 帮助
        print("""命令：
/new            开始新会话（清空上下文）
/history [n]    查看最近 n 条对话（默认 6）
/tools          列出可用工具
/memory [关键词] 查看长期记忆
/status         当前配置与上下文用量
/help           显示本帮助
/exit           退出
其余输入都会作为任务交给 Viki。""")
    elif command == "/new":  # 开新会话
        agent.reset()  # 清空上下文
        if session is not None:  # 有会话落盘就换一个新文件
            session = Session.create()  # 换新会话文件
            print(f"已开始新会话：{session.id}")  # 提示新会话 id
        else:
            print("已清空上下文。")  # 没有落盘就只清上下文
    elif command == "/history":  # 看最近几条
        limit = max(1, int(rest.strip())) if rest.strip().isdigit() else 6  # 数字才用，否则默认 6
        recent = agent.history[-limit:]  # 取最后 limit 条
        if not recent:  # 还没有对话
            print("(还没有对话)")  # 还没有对话
        for msg in recent:  # 逐条打印
            role = {"user": "vin", "assistant": "Viki", "tool": "工具"}.get(msg.get("role"), msg.get("role"))  # 角色中文名
            content = clip(msg.get("content") or "", 160)  # 正文截断
            if msg.get("role") == "assistant" and msg.get("tool_calls"):  # assistant 调用了工具
                calls = "、".join(c["function"]["name"] for c in msg["tool_calls"])  # 工具名列表
                content = (content + f" [调用 {calls}]").strip()  # 附上工具名
            print(f"  {role}: {content}")  # 打印一条
    elif command == "/tools":  # 列工具
        print("可用工具：\n  " + "\n  ".join(agent.tools.names()))  # 工具名列表
    elif command == "/memory":  # 查长期记忆
        items = agent.tools.notes.search(rest.strip(), limit=10)  # 最多 10 条
        print(format_notes(items))  # 格式化输出
    elif command == "/status":  # 当前状态
        print(f"model   {agent.client.model}（{agent.client.base_url}）")  # 模型信息
        print(f"根目录   {agent.tools.root}")  # 根目录
        print(f"上下文   约 {agent.estimated_tokens()} / {agent.context_tokens} tokens")  # token 用量
        print(f"会话     {len(agent.history)} 条消息" + (f" · {session.id}" if session else ""))
        print(f"用量     输入 {agent.usage['prompt']} / 输出 {agent.usage['completion']} tokens"
              f" · 约 ¥{agent.estimated_cost():.4f}")  # 消息数 + 会话 id
    else:  # 不认识的命令
        print(f"未知命令 {command}，输入 /help 查看。")  # 未知命令
    return False, session  # 不退出


def repl(agent: Agent, session: Session | None) -> None:
    print("\nViki：输入任务开始（多行输入，空行提交）；/help 查看命令，/exit 退出。")  # 使用提示
    while True:  # 主循环
        line = read_task()  # 读一条任务（命令单行）
        if not line:  # 空输入跳过
            continue

        if line.startswith("/"):  # 斜杠命令
            should_exit, session = handle_command(line, agent, session)  # 交给命令处理器
            if should_exit:  # /exit
                break  # 退出
            continue  # 继续循环

        print("\nViki> ", end="", flush=True)  # 先打印前缀，回答会流式接在后面
        snapshot = list(agent.history)  # 出错时回滚到本轮开始前，避免半截消息污染后续请求
        try:  # 整个 REPL 只留这一层：网络/工具异常不该毁掉会话
            agent.run(line, on_text=_stream)
        except Exception as exc:  # 只兜 Exception，Ctrl-C 仍然直接退出
            agent.history = snapshot  # 回滚未完成的这一轮
            print(f"\n[harness] 本轮失败：{type(exc).__name__}: {exc}")  # 打印后继续循环
            continue

        print()  # 流式输出收尾换行
        print(agent.turn_usage_line())  # 服务端返回的本轮用量
        if session is not None:  # 有会话就落盘
            session.save(agent.history)  # 落盘
        _capture(agent, line)  # 自动把这一轮里的稳定事实写进长期记忆


def main() -> None:
    args = parse_args()  # 解析参数

    interactive = not args.task  # 没有位置参数就是交互模式
    agent = build_agent(args)  # 装配

    session: Session | None = None  # 交互模式才有会话
    if interactive and not args.no_session:  # 需要保存会话
        if args.resume:  # --continue
            session = Session.latest()  # 找最近一个
            if session is not None:  # 恢复上下文
                history = session.load()  # 读回来
                agent.load_history(history)  # 恢复上下文
                print(f"已恢复会话 {session.id}（{len(history)} 条消息）")  # 提示恢复结果
        if session is None:  # 没有可恢复的就新建
            session = Session.create()  # 新建会话文件

    if not interactive:  # 一次性任务
        task = " ".join(args.task)  # 参数拼成一句话
        agent.run(task, on_text=_stream)  # 流式打印回答
        print()  # 收尾换行
        print(agent.turn_usage_line())  # 服务端返回的本轮用量
        _capture(agent, task)  # 一次性任务也顺手记一笔
        return  # 结束

    repl(agent, session)  # 进入交互模式


if __name__ == "__main__":  # 脚本入口
    main()  # 脚本入口
