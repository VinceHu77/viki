# Viki 新手导读：跟着四个请求走一遍

> 配套 [ARCHITECTURE.md](ARCHITECTURE.md)。那篇讲**静态结构**（谁和谁相连），这篇讲**动态流程**（一次输入如何穿过整张图）。
> 每个例子都给三样东西：**时序图**（谁调谁）、**函数栈**（文件 → 函数，按调用顺序）、**数据快照**（消息数组实际长什么样）。
> 新手上手只要顺着例 1 → 例 2 → 例 3 读一遍，再回头看架构图。

---

## 0. 先认识三个容器

整份代码只有三种「存放数据的地方」，看懂它们就懂了一半：

| 容器 | 是什么 | 谁创建 | 活多久 |
| --- | --- | --- | --- |
| `window`（局部变量） | 本次请求真正发给模型的 messages 数组 | `loop.fit_context()` 每轮现拼 | 一次 HTTP 请求 |
| `agent.history` | 跨轮对话状态，**不含 system** | `build_agent()` 时创建空列表 | 整个进程/会话 |
| `runs/*.jsonl`、`data/sessions/*.jsonl` | 事后可读的旁路记录 | `Tracer` / `Session.save` | 永久 |

一条关键区别：**system 消息不在 history 里**。它由 `system_message()` 每轮重新生成（因为「现在几点」这类时间必须最新），所以 history 里只有 user / assistant / tool 三种角色。

---

## 1. 例 1：纯问答「你好呀」——最短闭环

### 1.1 时序图

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant R as repl
    participant A as Agent.run
    participant C as ChatClient
    participant S as Session

    U->>R: 输入「你好呀」
    R->>A: run("你好呀")
    A->>A: history.append(user)
    A->>A: system_message + fit_context
    A->>C: chat(window, tools)
    C-->>A: Completion(content, 无 tool_calls)
    A->>A: history.append(assistant)
    A-->>R: 返回 content
    R->>R: print("Viki> ...")
    R->>S: save(agent.history)
```

### 1.2 函数栈（按真实调用顺序）

| # | 位置 | 函数 | 做了什么 |
| --- | --- | --- | --- |
| 1 | `harness.py` | `main()` | 判断无 `task` 参数 → 进入交互模式 |
| 2 | `harness.py` | `parse_args()` | 读 CLI 与默认值（Key 由环境变量提供） |
| 3 | `harness.py` | `build_agent()` | 建 `ChatClient`、`ToolRegistry`、`Agent`，挂 `Tracer` |
| 4 | `harness.py` | `repl()` | `input()` 拿到「你好呀」，确认不以 `/` 开头 |
| 5 | `loop.py` | `Agent.run()` | append user，进入 `for turn in 1..20` |
| 6 | `loop.py` | `system_message()` | 把 `{os_name}` `{root}` `{now}` 替换成真实值 |
| 7 | `loop.py` | `fit_context()` | 2 条消息远没超 16000 token，原样返回 |
| 8 | `llm.py` | `ChatClient.chat()` | 组 payload（带 13 个工具 schema） |
| 9 | `llm.py` | `_post_with_retry()` → `_post()` | HTTP POST，成功即返回 |
| 10 | `llm.py` | `_parse()` | 转成 `Completion`，`tool_calls` 为空 |
| 11 | `loop.py` | `Agent.run()` | 无 tool_calls → 直接 return content |
| 12 | `harness.py` | `repl()` | 流式打印答复（`on_text`），`Session.save()` 落盘，再调 `agent.capture()` 抽取记忆 |

### 1.3 数据快照

发给模型的 `window`（2 条）：

```json
[
  {"role": "system", "content": "你是 Viki，运行在用户桌面上的个人助理…当前环境：Linux，主目录 /home/vince，现在是 …"},
  {"role": "user",   "content": "你好呀"}
]
```

调用结束后 `agent.history`（2 条，**没有 system**）：

```json
[
  {"role": "user",      "content": "你好呀"},
  {"role": "assistant", "content": "你好！有什么可以帮你的？"}
]
```

### 1.4 点亮了架构图的哪几块

① 入口 → ② 循环 → ③ 模型 → ⑧ 会话落盘。**④ 工具、⑤ 桌面、⑥ 记忆完全没参与**——模型判断「纯闲聊不需要工具」，`run()` 在 `if not completion.tool_calls` 处就返回了。

---

## 2. 例 2：查记忆「你知道我是谁吗」——一次完整工具往返

这个例子用的是你机器上 `runs/run-20261114-085838.jsonl` 的**真实数据**。

### 2.1 时序图

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent.run
    participant C as ChatClient
    participant T as ToolRegistry
    participant N as Notes
    participant P as Tracer

    A->>P: emit request（2 条）
    A->>C: 第 1 次 chat
    C-->>A: content 为空 + tool_calls=[recall]
    A->>A: history.append(assistant + tool_calls)
    A->>P: emit tools_start
    A->>T: call("recall", "{}")
    T->>N: notes.search("", limit=5)
    N-->>T: 最近 5 条记忆
    T-->>A: "[2026-11-14 08:52] …"
    A->>A: history.append(tool)
    A->>P: emit tool
    A->>C: 第 2 次 chat（4 条）
    C-->>A: 最终答复
    A->>P: emit response
```

### 2.2 函数栈

| # | 位置 | 函数 | 关键点 |
| --- | --- | --- | --- |
| 1 | `loop.py` | `fit_context()` | 裁剪后得到 2 条窗口 |
| 2 | `loop.py` | `tools.schemas()` | 13 个工具的 JSON Schema 随请求发出 |
| 3 | `llm.py` | `chat()` | 第一次请求 |
| 4 | `loop.py` | `Agent.run()` | 把 assistant 消息按 OpenAI 格式补上 `tool_calls` 再入库 |
| 5 | `loop.py` | `tools.call()` | 参数 `"{}"` → `json.loads` → `kwargs={}` |
| 6 | `tools.py` | `notes` 属性 | 第一次访问，懒加载 `Notes()` |
| 7 | `memory.py` | `Notes.search()` | 空 query → 返回最近 5 条（倒序） |
| 8 | `tools.py` | `_clip()` | 结果超 8000 字符才截断 |
| 9 | `loop.py` | `Agent.run()` | append `{"role":"tool","tool_call_id":"call_00_SWr48…",…}` |
| 10 | `loop.py` | `fit_context()` | 现在 4 条，再次裁剪 |
| 11 | `llm.py` | `chat()` | 第二次请求，这次带了工具结果 |
| 12 | `loop.py` | `Agent.run()` | 无新 tool_calls → 返回最终答复 |

### 2.3 数据快照（真实）

**第 1 次请求**：2 条 → 模型回 `tool_calls`：

```json
{"role": "assistant", "content": "", "tool_calls": [
  {"id": "call_00_SWr48…", "type": "function",
   "function": {"name": "recall", "arguments": "{}"}}]}
```

**第 2 次请求**：变成 4 条，最后一条是工具结果：

```json
[
  {"role": "system",    "content": "你是 Viki…"},
  {"role": "user",      "content": "你知道我是谁吗，记得我喜欢谁吗"},
  {"role": "assistant", "content": "", "tool_calls": [ …recall… ]},
  {"role": "tool",      "tool_call_id": "call_00_SWr48…",
   "content": "[2026-11-14 08:52] 用户喜欢 \"kin\"…\n[2026-11-12 19:41] 用户是 Vince…"}
]
```

### 2.4 这个例子教了什么

- **一次用户提问不一定只调一次模型**：有工具就至少两次（1 次决定调什么 + 1 次消化结果）。
- `tool_call_id` 是 assistant 的 `tool_calls[i].id` 与 tool 消息之间的**唯一纽带**，断了两边，服务端会 400。
- `run()` 进来时会先用任务查一次记忆（最多 3 条）拼进 system，所以模型即使不主动 `recall`，也能看到相关内容。
- 工具结果不是「返回值」而是**下一条消息**——这是整个 agent 设计的地基。

---

## 3. 例 3：文件不存在——错误也是数据

用户说「看看 `readme.txt` 写了什么」，但仓库里其实叫 `README.md`。模型猜错一次，吃到 `[error]`，然后自己列目录、换成正确文件。

### 3.1 函数栈（三次模型往返）

| 轮次 | 模型动作 | 进入的代码 | 回填内容 |
| --- | --- | --- | --- |
| 1 | `read_file(path="readme.txt")` | `tools.py` `_read_file()` → `_resolve()` | `[error] 文件不存在：readme.txt` |
| 2 | `list_dir(path=".")` | `tools.py` `_list_dir()` | 目录清单，里面有 `README.md` |
| 3 | `read_file(path="README.md")` | `_read_file()` | 带行号的内容 |

真实输出（在 `~/DSH/viki` 下跑的）：

```
1) 猜错文件名：[error] 文件不存在：readme.txt
2) 列目录：[~/DSH/viki 共 17 项] … README.md  (7.5 KB) …
3) 读对文件：[~/DSH/viki/README.md 第 1-3 行，共 183 行]（未读完，可用 offset=4 继续）
```

### 3.2 关键设计

`tools.call()`（`tools.py`）把工具函数的返回值 `str()` 之后原样交给模型；
而 `_read_file()` 自己把「文件不存在」写成了 `[error] …` 文案。

**错误没有中断循环，而是变成了模型下一轮的输入**。所以「猜错文件名 → 列目录 → 重读」不是提示词里的礼貌建议，而是代码用 `[error]` 引导出来的一步。

### 3.3 数据快照（history 会越来越长）

```
turn1: [user]
turn2: [user, assistant(tool_calls), tool([error])]
turn3: […, assistant(tool_calls), tool(目录清单)]
turn4: […, assistant(tool_calls), tool(文件内容), assistant(最终答复)]
```

`fit_context()` 会在每轮开头决定要不要丢掉最旧的几轮——丢的时候以 assistant 为界整段丢，所以不会出现「有 tool 结果、没有对应 assistant」的非法结构。

---

## 4. 例 4：run_shell——现在真的只是「执行」

2026-11-14 移除了危险命令正则和人工确认之后，`_run_shell()` 只剩三件事：`subprocess.run`、超时处理、拼返回值。

### 4.1 函数栈（3 跳）

| # | 位置 | 函数 | 结果 |
| --- | --- | --- | --- |
| 1 | `tools.py` | `call()` | 解析参数 → 找到 `run_shell` |
| 2 | `tools.py` | `_run_shell()` | `subprocess.run(shell=True, cwd=root)` |
| 3 | `tools.py` | `call()` | `str(结果)` 原样回填 |

真实输出：

```
[exit 0]
hello
```

### 4.2 原来拦在这里的三道线（已删除）

| 输入 | 旧拦截点 | 现在的行为 |
| --- | --- | --- |
| `read_file /etc/passwd` | `_resolve()` 根目录判断 | 正常读取 |
| `list_dir ~/.ssh` | `_is_secret()` 片段匹配 | 正常列出 |
| `run_shell "rm -rf ~"` | `_DANGEROUS` 正则 | **会真的执行** |

### 4.3 代价与回退

模型的一次判断失误会直接落到系统上。API Key 现在只在环境变量里，不在任何文件中，工具读不到。
想恢复加固版：

```bash
cp .backup-guards-20261114/tools.py .
```

---

## 5. 例 5：非正常路径（新手最容易忽略）

### 5.1 工具执行到一半按了 Ctrl-C

`loop.py` 里**没有任何 `except`**，所以 Ctrl-C 会直接抛 `KeyboardInterrupt` 中断整个进程。
`harness.repl()` 有一层兜底，但它只兜 `Exception`（网络/工具错误），不兜 `KeyboardInterrupt`。

如果恰好断在工具执行中间，历史里会留下「assistant 带 tool_calls、却没有对应 tool 消息」的状态。
进程已经退出，这份历史不会立刻被发出；但用 `--continue` 恢复后，下一次请求可能因此 400。

想避免就一次只跑短任务，或者别在工具执行时按 Ctrl-C。

### 5.2 对话太长

`fit_context()`（`loop.py`）的实测数字：

```
裁剪前： 25 条 / 3932 tokens
裁剪后： 13 条 / 1976 tokens
保留角色： system, user, assistant, tool ×4, user(最后一条)
```

规则：够用就原样返回 → 剥掉开头孤立的 tool → 以 assistant 为界整段丢弃最旧轮次。单条消息本身超预算时不再截断，原样发出。

### 5.3 模型一直要调工具

`for turn in range(1, max_turns+1)`，默认 20 轮。耗尽后返回
`[harness] 达到最大轮数 20，任务未完成。最后输出：…`，而不是死循环。

---

## 6. 一张总表：各函数在一次 `run()` 里被调几次

| 函数 | 次数 | 说明 |
| --- | --- | --- |
| `system_message()` | 每轮 1 次 | 时间要最新，所以不能缓存 |
| `fit_context()` | 每轮 1 次 | 每轮都重新裁剪 |
| `ChatClient.chat()` | 1 + 工具轮数 | 无工具 = 1 次；一轮工具 = 2 次 |
| `ToolRegistry.call()` | 每个 tool_call 1 次 | 一条 assistant 可以带多个调用 |
| `Tracer.__call__()` | 每个事件 1 次 | 只写 trace，不打印 |
| `Session.save()` | 每次用户输入 1 次 | 增量追加，每 50 条压缩一次 |
| `Notes.add()` | 仅 `remember` 时 | 追加一行 |

---

## 7. 新手五问

**Q1：为什么 system 不放进 history？**
因为里面有时刻和根目录，缓存会过期；每轮重算一行代码的事，却能让「现在几点」永远正确。

**Q2：为什么 tool 消息必须紧跟在 assistant 后面？**
协议要求 `tool_call_id` 一一配对。`fit_context()` 以 assistant 为界丢弃，就是为了不拆散这对关系。

**Q3：为什么工具出错不抛异常？**
抛异常会终止循环，模型没机会纠正；变成 `[error]` 字符串后，模型能读到原因并换做法——例 3 的「列目录重试」就是这么发生的。

**Q4：会话是怎么落盘的？**
`Session.save()` 默认只追加本轮新消息（`messages[_written:]`），每 50 条或检测到消息回退时才整份压缩一次
（`.tmp` + `replace`）。这样长会话不会每轮重写整个文件。

**Q5：为什么 `open_path()` 用 `Popen`，`launch_app()` 用 `run()`？**
打开文件不需要知道结果，脱离父进程让应用活下去；启动应用需要拿到 stderr 回填给模型，所以必须等。

---

## 8. 建议的读码顺序

1. `harness.py` `main()` —— 看参数如何变成对象
2. `loop.py` `Agent.run()` —— 看循环骨架（**最重要，只有 60 行**）
3. `tools.py` `call()` —— 看错误如何变成数据
4. `tools.py` `_resolve()` —— 看安全边界
5. `desktop.py` `system_status()` —— 看一个具体工具怎么落地
6. `memory.py` `save()` —— 看状态怎么持久化

读完这 6 个函数，架构图上 51 个节点里 80% 的位置你都能猜出来。
