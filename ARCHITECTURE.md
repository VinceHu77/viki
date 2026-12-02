# Viki 项目架构与函数详解

> 目标：用一张 Mermaid 图讲清 7 个脚本的静态结构、依赖方向和运行时数据流，
> 然后逐个函数说明「它做什么、为什么这么写」。
>
> **第一次看这个项目，建议先读 [WALKTHROUGH.md](WALKTHROUGH.md)**：那里用四个真实请求
> （纯问答 / 工具调用 / 写文件 / 危险命令）把下面这张图里的模块和函数一步步串起来；
> 本篇适合当字典查。
>
> 生成时间：2026-11-13 · 对应代码：`viki/`（`__version__ = 0.2.0`）

> ⚠️ **2026-11-14 变更**：按要求移除了安全兜底并精简了代码
> （`tools.py` 522→367 行、`desktop.py` 462→430、`llm.py` 140→118、`harness.py` 243→229）。
> 下文涉及「路径围栏 / 隐私黑名单 / 覆盖保护 / 危险命令拦截 / 人工确认 / 重试 /
> 输出截断 / URL 白名单」的描述与函数行号**已与代码不一致，以代码为准**；
> 逐项差异见文末「附录 A」。
>
> ⚠️ **2026-11-16 二次精简**：又删掉一批防御性 `try/except`，并移除了
> `loop._trim_last_message`（单条超长消息不再截断）。函数表里的行号已整体漂移，
> 请按函数名搜索；差异见文末「附录 B」。

---

## 0. 一句话总览

Viki 是一个**只有终端界面**的桌面助理 agent。它的本质是一个 while 循环：

```
用户提问 → 拼 system + 历史 → 调模型 → 模型要调工具？ ──否──→ 输出答复
                                        └──是──→ 执行工具 → 结果回填历史 → 再调模型
```

代码分层严格单向：**入口(harness) → 循环(loop) → 模型(llm) / 工具(tools) → 能力(desktop) / 记忆(memory) → 配置(config)**，
下层永远不 import 上层。这条约束是整个项目能被读懂的关键。

---

## 1. 架构图（现状：tests 已移出）

```mermaid
flowchart TD
    USER["👤 用户<br/>终端任务文本 / 斜杠命令"]
    API["☁️ OpenAI 兼容接口<br/>DeepSeek · vLLM · Ollama · llama-server"]
    OS["🖥 Linux 桌面与系统<br/>xdg-open · gtk-launch · gio · notify-send<br/>wl-copy / xclip / xsel · /proc · /sys"]
    FS[("📁 文件系统<br/>家目录 · /tmp")]

    subgraph L1["① 入口层 · harness.py"]
        MAIN["main()<br/>总装，选择一次性任务或 REPL"]
        PARSE["parse_args()<br/>argparse + 配置优先级"]
        BUILD["build_agent()<br/>root · ChatClient · ToolRegistry · Agent"]
        TRACE["Tracer.__call__()<br/>只写 runs 轨迹，不打印"]
        REPL["repl()<br/>交互主循环"]
        CMD["handle_command()<br/>/new /history /tools /memory /status"]
        CLIP["clip()<br/>压成单行并截断"]
    end

    subgraph L2["② 循环层 · loop.py"]
        AGENT["Agent.run()<br/>多轮工具调用状态机"]
        SYSMSG["system_message()<br/>SYSTEM_PROMPT 占位符替换"]
        FIT["fit_context()<br/>按 token 预算丢弃最旧轮次"]
        TOK["estimate_tokens() · _message_tokens() · context_size()<br/>字符数粗估（不再用 tiktoken）"]
        AGENTMISC["reset() · load_history() · estimated_tokens() · _emit()"]
    end

    subgraph L3["③ 模型层 · llm.py"]
        CLIENT["ChatClient.__init__()<br/>URL · model · Key 发送策略"]
        CHAT["ChatClient.chat()<br/>组装 payload"]
        RETRY["_post_with_retry()<br/>429 / 5xx / 网络抖动 线性退避"]
        POST["_post()<br/>urllib POST + HTTP 错误归一化"]
        PARSEM["_parse()<br/>响应 → Completion"]
        DTO["ToolCall · Completion<br/>LLMError · _Retryable"]
    end

    subgraph L4["④ 工具层 · tools.py"]
        REG["ToolRegistry<br/>注册表 + 全部安全边界"]
        SCHEMA["schemas() · names() · add()<br/>给模型看的 JSON Schema"]
        CALL["call()<br/>解析参数 + 异常回填成字符串"]
        FENCE["_resolve() · _is_secret()<br/>路径围栏 + 隐私目录"]
        T_OPEN["_open<br/>打开应用 / 文件 / 网址"]
        T_FS["_search_files · _list_dir<br/>_read_file · _write_file"]
        T_SHELL["_run_shell · _confirm<br/>危险命令拦截 + 人工确认"]
        T_DESK["_clipboard · _notify · _system_status"]
        T_MEM["_remember · _recall<br/>_profile · _forget"]
        BUILTIN["_register_builtins()<br/>注册 13 个工具"]
    end

    subgraph L5["⑤ 能力层 · desktop.py"]
        D_APP["_parse_desktop_file() · _localized()<br/>list_apps() · find_apps()"]
        D_OPEN["open_target()<br/>open_url() · open_path() · launch_app() · _spawn()"]
        D_CLIP["clipboard_get() · clipboard_set()<br/>wl-paste → xclip → xsel → tkinter"]
        D_NOTIFY["notify()<br/>notify-send"]
        D_SYS["system_status()<br/>_os_name · _memory_line · _disk_line<br/>_battery_line · _network_line"]
        D_HELP["_read() · _human_bytes() · _duration()<br/>系统状态格式化辅助"]
        D_ERR["DesktopError · DesktopApp"]
    end

    subgraph L6["⑥ 记忆层 · memory.py"]
        SESSION["Session<br/>create() · latest() · save() · load()"]
        NOTES["Notes<br/>add() · all() · search()"]
        FMT["format_notes()"]
    end

    subgraph L7["⑦ 配置层 · config.py"]
        CONST["APP_DIR · DATA_DIR · SESSIONS_DIR<br/>NOTES_PATH · TRACES_DIR · DEFAULT_*"]
        CFGKEY["resolve_api_key()<br/>只读环境变量"]
        CFGDIRS["ensure_data_dirs()"]
    end

    subgraph L8["⑧ 运行时产物"]
        TRACEF[("runs/run-*.jsonl<br/>每次请求 / 响应 / 工具事件")]
        SESSF[("data/sessions/*.jsonl<br/>增量追加 + 每 50 条压缩")]
        NOTESF[("data/notes.jsonl<br/>追加式长期记忆")]
    end

    USER -->|"单次任务"| MAIN
    USER -->|"REPL 输入"| REPL
    MAIN --> PARSE
    MAIN --> BUILD
    MAIN -->|"交互模式"| REPL
    MAIN -->|"创建 / 恢复会话"| SESSION
    BUILD --> CLIENT
    BUILD --> REG
    BUILD --> AGENT
    BUILD --> TRACE
    BUILD --> CFGKEY
    MAIN -->|"一次性任务"| AGENT
    REPL --> CMD
    REPL -->|"普通输入"| AGENT
    REPL -->|"每轮结束保存"| SESSION
    CMD --> CLIP
    TRACE --> TRACEF
    AGENT --> SYSMSG
    AGENT --> FIT
    AGENT --> AGENTMISC
    AGENT -->|"on_event"| TRACE
    FIT --> TOK
    AGENT -->|"tools.schemas()"| SCHEMA
    SCHEMA --> REG
    FIT -->|"裁剪后的 messages"| CHAT
    CHAT --> RETRY
    RETRY --> POST
    POST -->|"HTTPS"| API
    CHAT --> PARSEM
    PARSEM --> DTO
    DTO -.->|"tool_calls"| AGENT
    AGENT -->|"tools.call(name, args)"| CALL
    CALL --> FENCE
    CALL --> T_OPEN
    CALL --> T_FS
    CALL --> T_SHELL
    CALL --> T_DESK
    CALL --> T_MEM
    BUILTIN -.->|"填充 _tools"| REG
    T_OPEN --> D_OPEN
    T_OPEN --> D_APP
    T_DESK --> D_CLIP
    T_DESK --> D_NOTIFY
    T_DESK --> D_SYS
    T_SHELL -->|"subprocess"| OS
    T_FS -->|"受围栏约束的读写"| FS
    FENCE -.->|"越界 / 隐私一律返回错误"| CALL
    D_OPEN --> OS
    D_CLIP --> OS
    D_NOTIFY --> OS
    D_SYS --> OS
    D_OPEN --> FS
    T_MEM --> NOTES
    NOTES --> NOTESF
    NOTES --> FMT
    SESSION --> SESSF
    SESSION --> CFGDIRS
    CLIENT -.-> CFGKEY

    classDef entry fill:#e8f2ff,stroke:#3b7dd8,color:#12345a
    classDef core fill:#eafaf0,stroke:#2f9e63,color:#123a26
    classDef model fill:#fff4e5,stroke:#d98324,color:#4a2c05
    classDef tool fill:#f3ecff,stroke:#7a4ddb,color:#2c1a52
    classDef desk fill:#ffeef2,stroke:#d94a6a,color:#4a1020
    classDef data fill:#f1f3f5,stroke:#7b8794,color:#23282d

    class MAIN,PARSE,BUILD,TRACE,REPL,CMD,CLIP entry
    class AGENT,SYSMSG,FIT,TOK,AGENTMISC core
    class CLIENT,CHAT,RETRY,POST,PARSEM,DTO model
    class REG,SCHEMA,CALL,FENCE,T_OPEN,T_FS,T_SHELL,T_DESK,T_MEM,BUILTIN tool
    class D_APP,D_OPEN,D_CLIP,D_NOTIFY,D_SYS,D_HELP,D_ERR desk
    class TRACEF,SESSF,NOTESF,CONST,CFGKEY,CFGDIRS data
```

### 怎么读这张图

| 维度 | 含义 |
| --- | --- |
| 实线箭头 | 运行时的调用 / 数据流向 |
| 虚线箭头 | 依赖或「失败回填」这类反向通路 |
| 自上而下 | 控制流：用户 → 入口 → 循环 → 模型/工具 → 系统 |
| 中间那一圈循环 | `Agent.run` 与 `ChatClient` / `ToolRegistry` 构成的闭环，是 agent 的全部魔法所在 |
| `data/` `runs/` | 纯运行时产物，删掉不影响启动 |

**一条最重要的设计线**：`tools.py` 是唯一同时面向「模型」和「操作系统」的层。
它向上输出 JSON Schema（模型看得懂），向下调用 `desktop.py` 和 `pathlib`（机器执行得了），
所有越权判断都集中在这里，因此审计安全只需要看这一个文件。

---

## 2. 一次任务的生命周期

以 `python3 harness.py "现在几点"` 为例：

1. `main()` → `parse_args()` 读 CLI 与默认值，得到 base_url、model、root、预算等；API Key 由 `DEEPSEEK_API_KEY` 环境变量提供。
2. `build_agent()`：校验根目录 → 建 `runs/run-*.jsonl` 路径 → `ChatClient` → `ToolRegistry` → `Agent`，并把 `Tracer` 挂成 `on_event`。
3. `Agent.run("现在几点")`：把用户消息 append 进 `history`，进入最多 20 轮的循环。
4. 每轮先 `system_message()` 渲染系统提示（操作系统、家目录、当前时间）；`run()` 启动时还会用任务查一次长期记忆（最多 3 条）附在 system 末尾，然后 `fit_context()` 按 16000 token 预算裁剪历史并落 trace。
5. `ChatClient.chat()` 带 13 个工具的 schema 发 HTTP 请求。
6. 响应解析成 `Completion`。若 `tool_calls` 非空，assistant 消息（含 tool_calls）入库，然后逐个 `tools.call()`。
7. `tools.call()` 校验参数 JSON → 执行 → 任何异常都变成 `[error] ...` 字符串；结果 append 成 `role=tool`。
8. 回到第 4 步。没有 `tool_calls` 时返回 content，`finish_reason == "length"` 会附加截断警告。
9. `repl()` 把 `agent.history` 交给 `Session.save()` 增量写盘；一次性模式下直接打印并结束。
10. 全程 `Tracer` 把 request / response / tools_start / tool 四类事件写进 `runs/`；终端流式打印最终答复。

---

## 3. 逐文件函数详解

### 3.1 `config.py` — 唯一知道「东西放哪、Key 从哪来」的地方

模块级常量（导入时求值，不做磁盘写）：

| 名称 | 值 / 含义 |
| --- | --- |
| `APP_DIR` | `Path(__file__).parent`，即 `viki/` |
| `DATA_DIR` | 默认 `viki/data`，可被环境变量 `VIKI_DATA_DIR` 覆盖（测试靠它隔离） |
| `SESSIONS_DIR` | `data/sessions` |
| `NOTES_PATH` | `data/notes.jsonl` |
| `TRACES_DIR` | `viki/runs` |
| `DEFAULT_BASE_URL` / `DEFAULT_MODEL` | `https://api.deepseek.com` / `deepseek-flash` |

| 行 | 函数 | 作用与关键逻辑 |
| --- | --- | --- |
| 26 | `resolve_api_key()` | 从环境变量 `DEEPSEEK_API_KEY` 读 Key，返回字符串；没设置时返回 `""`（请求会得到 401）。 |
| 40 | `ensure_data_dirs()` | 按需 `mkdir` 出 `DATA_DIR` 与 `SESSIONS_DIR`。**刻意不在 import 时建目录**，避免只跑单测也污染磁盘。 |

> 设计要点：整个项目只有这里做 I/O 配置，其他模块都是「用完即弃」的函数调用，
> 所以测试里只要改 `VIKI_DATA_DIR` 就能完全隔离用户数据。

---

### 3.2 `llm.py` — 一个 130 行的 OpenAI 兼容客户端

| 行 | 名称 | 作用与关键逻辑 |
| --- | --- | --- |
| 19 | `LLMError(RuntimeError)` | 终态错误：4xx、响应格式异常、重试耗尽。上层只认这一个异常类型。 |
| 23 | `_Retryable(Exception)` | 内部信号：429 / 500 / 502 / 503 / 504 / 网络抖动。**不会泄漏到模块外**。 |
| 28 | `ToolCall` (dataclass) | `id`、`name`、`arguments`（**原始 JSON 字符串**）。故意不在这里解析：解析失败要让模型自己看到错误并重试，而不是在传输层崩掉。 |
| 35 | `Completion` (dataclass) | `content`、`tool_calls`、`finish_reason`、`usage`。把不同厂商的响应差异收敛成这一个结构。 |
| 43 | `ChatClient.__init__` | 拼出 `url = base_url + "/chat/completions"`；默认 `timeout=180`；调 `resolve_api_key()` 拿 Key。有 Key 就加 `Authorization` 头（不再区分 base_url）。 |
| 65 | `chat(..., stream=False, on_text=None)` | 组 payload；有 tools 时补 `tool_choice: "auto"`；`stream=True` 时走 SSE，文本片段实时回调 `on_text`。 |
| 80 | `_post_with_retry(payload)` | 最多 `retries+1` 次。捕获 `_Retryable` 与 `URLError`/`TimeoutError`/`ConnectionError`，每次失败 `sleep(1.5 * 第几次)` 线性退避；耗尽后抛 `LLMError("无法连接模型服务 …")`。 **只重试临时性错误**，4xx 直接失败。 |
| 93 | `_post(payload)` | `urllib.request` 发 POST，`json.dumps(..., ensure_ascii=False)` 保留中文。`HTTPError` 读前 800 字节正文：可重试码转 `_Retryable`，其余转 `LLMError`。响应不是 JSON 也归为 `LLMError`。 |
| 114 | `_parse(data)` (staticmethod) | `choices[0].message` 取内容，越界/类型错 → `LLMError("响应格式异常")`。遍历 `tool_calls`：`arguments` 若是对象就序列化成字符串（少数实现会直接给 dict）；`id` 缺失时补 `call_{i}`。`content` 做 `strip()`。 |

> 为什么不用 `openai` SDK：项目只依赖标准库（外加 jieba 做中文分词），
> 把 base_url 指向本机 llama-server 时也不用装模型厂商的 SDK。

---

### 3.3 `loop.py` — agent 状态机与上下文预算

**`SYSTEM_PROMPT`（24–44 行）**：注入 `{os_name}` `{root}` `{now}` 三个占位符，
用「你是谁 / 能做什么 / 工作原则」三段式约束模型行为。其中三条很关键：
事实类问题必须用工具确认、工具返回 `[error]` 时先读懂再换做法、受保护路径被拒绝是预期行为不要绕过。

| 行 | 函数 | 作用与关键逻辑 |
| --- | --- | --- |
| 47 | `estimate_tokens(text)` | 用 `cl100k_base` 精确计数；空串直接 0；`disallowed_special=()` 让用户粘贴的特殊控制串（如 endoftext 标记）不会被当成特殊 token 抛错。 |
| 54 | `_message_tokens(message)` | 单条消息估算：固定 4 token 协议开销 + 所有字段（非字符串字段先 `json.dumps`）的 token 和。这样 tool_calls 也被计入。 |
| 63 | `context_size(messages)` | 全部消息之和 + 2，用于「这一版上下文能不能装下」的判断。 |
| 67 | `fit_context(system, history, budget_tokens)` | **全项目最容易写错的一段**。先复制历史，够用就直接返回；否则① 剥掉开头孤立的 `tool` 消息（服务端会 400）；② 循环找第一条 `assistant`，连同它后面连续的 `tool` 消息整段丢弃，重复到装得下——以「轮」为单位丢，而不是逐条丢，保证 tool_call 与 tool_result 不被拆散。单条消息本身超预算时**不截断**，原样发出。 |
| 121 | `class Agent` | 持有 client / tools / 配置 / history / last_error，是唯一有状态的对象。 |
| 122 | `Agent.__init__` | 默认 `max_turns=20`、`context_tokens=16000`、`on_event=None`；`history` 跨多次 `run()` 保留，这是「多轮对话」的全部实现。 |
| 141 | `reset()` | 清空 history（`/new` 用）。 |
| 144 | `load_history(messages)` | 恢复会话时过滤掉 system 等非法角色，只留 user/assistant/tool。 |
| 147 | `estimated_tokens()` | 当前 system + history 的 token 数，给 `/status` 展示。 |
| 150 | `system_message()` | 每轮**重新生成**系统提示，因此时间永远是最新的、根目录永远是实际围栏根。 |
| 158 | `run(task, on_text=None)` | 核心循环：append user → **按任务预取 3 条记忆**拼进 system → 每轮裁剪上下文、调模型（有 `on_text` 就走流式）、累计 token、执行 tool_calls；无 tool_calls 时返回答复；轮数耗尽返回提示。 |
| 223 | `_emit(kind, **data)` | 唯一的事件出口，`Tracer` 通过它拿到结构化事件。没有回调时是空操作。 |

---

### 3.4 `tools.py` — 注册表 + 安全边界（最该精读的文件）

**常量与规则表**

| 名称 | 含义 |
| --- | --- |
| `MAX_OUTPUT = 8000` | 单个工具结果回填给模型的最大字符数，防止一次 `ls` 撑爆上下文 |
| `MAX_READ_BYTES = 2_000_000` | 超过 2MB 不整文件读 |
| `MAX_WRITE_CHARS = 1_000_000` | 单次写入上限 |
| `SEARCH_SECONDS = 6.0` | 文件搜索时间闸门 |
| `SECRET_DIRS` | 相对家目录的敏感目录片段：`.ssh`、`.gnupg`、`.aws`、`.kube`、`.password-store`、keyrings、gh、浏览器配置等 |
| `SECRET_FILES` | 敏感文件名：私钥、`.netrc`、`.git-credentials`、`.pgpass`、keyring 等 |
| `_DANGEROUS` | 7 条正则：删 `/`、删家目录、`mkfs`、`dd of=/dev/`、关机重启、fork bomb、`chmod 777 /` |
| `SKIP_DIRS` | 搜索时跳过的 `node_modules`、`__pycache__`、`venv`、`site-packages`、`dist`、`build` |

| 行 | 函数 | 作用与关键逻辑 |
| --- | --- | --- |
| 69 | `_clip(text, limit)` | 通用截断，超出时附「原长 N 字符」，让模型知道被截了。 |
| 75 | `_display_path(path)` | 家目录内显示成 `~/xxx`，短且不暴露用户名；`ValueError` 时回退绝对路径。 |
| 84 | `Tool` (dataclass) | `name` / `description` / `parameters`(JSON Schema) / `fn`。加新工具只需要造一个这个。 |
| 92 | `ToolRegistry.__init__` | 解析 `root`（默认家目录）；记录 `allow_shell` / `ask` / `allow_dangerous`；`_roots = [root, /tmp]`——**/tmp 永远可写**，方便临时文件；`_notes` 延迟创建；最后 `_register_builtins()`。 |
| 111 | `notes` (property) | 第一次访问才 `Notes()`，避免「只想问时间」也去建 `data/` 目录。 |
| 118 | `schemas()` | 生成 `[{type:function, function:{name, description, parameters}}]`，每次请求都随 payload 发出。 |
| 131 | `names()` | 工具名列表，`/tools` 和错误提示用。 |
| 134 | `add(tool)` | 按 name 覆盖式注册。 |
| 139 | `call(name, raw_args)` | **模型的唯一入口**。未知工具 → 带可用列表的 `[error]`；字符串参数 `json.loads`，坏 JSON → 把收到的前 300 字符回传；非 dict → 报错；然后 `tool.fn(**args)`，并分别捕获 `TypeError`（参数不匹配）、`PermissionError`（越界/隐私）、`DesktopError`（桌面失败）、`Exception`（兜底）——**所有异常都变成字符串而不是抛出**，这是「模型能自纠」的前提。最后统一 `_clip`。 |
| 170 | `_register_builtins()` | 注册 13 个工具：`open`、`search_files`、`list_dir`、`read_file`、`write_file`、`run_shell`、`clipboard`、`notify`、`system_status`、`remember`、`recall`、`profile`、`forget`。描述全部用英文写（模型对英文工具描述更稳），参数尽量标 `enum`。 |
| 230 | `_resolve(path)` | `expanduser` → 相对路径按 `root` 拼接 → `resolve()`（展开 `..` 和软链接）。已经没有路径围栏。 |
| 336 | `_is_secret(target)` | 文件名命中 `SECRET_FILES` 直接 True；否则把相对家目录的路径**按片段**做子序列匹配，这样 `.config/google-chrome/Default` 这种多段规则也能命中，且不会误伤 `my.ssh.notes`。 |
| 352 | `_open(target)` | 先按「根目录下的相对路径」试一次（让「打开 Downloads」能命中 `~/Downloads`），存在则过围栏后 `desktop.open_path`，否则交给 `desktop.open_target`（URL/应用名/PATH 可执行文件）。 |
| 363 | `_search_files(query, path=".", limit=20)` | `casefold` 不区分大小写；`limit` 夹在 1–100；`os.walk` 带 `onerror` 静默（权限不足的目录直接跳过）；每层剪掉隐藏目录与 `SKIP_DIRS`；6 秒 deadline 到点置 `timed_out`；结果附「达到上限 / 搜索超时」提示，让模型知道结果可能不全。 |
| 397 | `_list_dir(path=".")` | 排序时目录优先（`e.is_file()` 作第一键）；最多列 200 项并提示剩余数量；目录加 `/`、软链接加 `->`、文件带字节数（`stat` 失败就省略）。 |
| 419 | `_read_file(path, offset=1, limit=400)` | 存在性 / 是否目录 / 2MB 上限检查；先读前 4KB 查 `\0` 判定二进制；`errors="replace"` 容忍非 UTF-8；行号右对齐宽度 5；`offset`/`limit` 都做了夹取（`limit` 上限 2000）；未读完时提示下一个 `offset`。 |
| 442 | `_write_file(path, content, overwrite=False)` | 目录拒绝；1M 字符上限；**覆盖保护**：已存在且未带 `overwrite=true` 时返回「先 read_file 确认」，这是防模型幻觉式覆盖的核心机制；父目录自动 `mkdir`；返回「已写入/已覆盖 + 字符数 + 行数」。 |
| 459 | `_run_shell(command, timeout=30)` | `allow_shell` 关闭直接拒绝；逐条匹配 `_DANGEROUS`（`allow_dangerous` 为 True 才放行）；`ask` 为 True 时 `_confirm()` 人工确认，拒绝则回填；`timeout` 夹在 1–300；`subprocess.run(shell=True, cwd=root)`；超时把已产生的部分输出一起回填；结果统一成 `[exit N]` + stdout + `[stderr]`。 |
| 491 | `_clipboard(action, text="")` | `get` 返回「字符数 + 内容」，空则「(剪贴板为空)」；`set` 要求非空 text；其他 action 报错。 |
| 502 | `_notify(title, message, urgency)` | 转调 `desktop.notify`，只做类型强转。 |
| 505 | `_system_status()` | 转调 `desktop.system_status`。 |
| 377 | `_remember(text, subject, relation, value)` | 写一条记忆：有 subject+relation 时同键覆盖，否则追加；返回当前条数。 |
| 383 | `_recall(query="", limit=5)` | 调 `Notes.search`（jieba 分词检索），用 `format_notes` 排版。 |
| 387 | `_profile(subject, relation="", limit=20)` | 调 `Notes.profile()` 取主体事实；可按 `relation` 过滤（同义词会规范化）、用 `limit` 截断（0=全部）；截断时末尾附总数。 |
| 395 | `_forget(subject="", relation="")` | 调 `Notes.forget()` 删除匹配条目；两个参数都为空时返回 `[error]`。 |
| 517 | `_confirm(command)` | `input()` 显示完整命令，只接受 `y/yes`；`EOFError`/`KeyboardInterrupt` 视为拒绝（安全默认）。 |

> 安全模型一句话：**这不是沙箱，是安全带**。路径围栏 + 隐私目录 + 覆盖保护 + 命令拦截 + 人工确认
> 能拦手滑，拦不住蓄意绕过（比如 `python -c "open('/etc/passwd')"`）。

---

### 3.5 `desktop.py` — 把「桌面动作」做成纯函数

这一层不接触 LLM、不做路径围栏，失败统一抛 `DesktopError`，由 `tools.py` 决定怎么回填。

| 行 | 函数 | 作用与关键逻辑 |
| --- | --- | --- |
| 25 | `APP_DIRS` | 4 个 `.desktop` 搜索目录：用户级、系统级、Flatpak、Snap。 |
| 38 | `DesktopError(RuntimeError)` | 缺工具 / 无图形会话 / 目标不存在。 |
| 42 | `DesktopApp` (frozen dataclass) | `name`、`app_id`（文件名）、`path`。frozen 是为了能安全进缓存。 |
| 55 | `_APP_CACHE` | 进程级应用列表缓存，避免每次 `open` 都全盘扫 `.desktop`。 |
| 58 | `_parse_desktop_file(path)` | 手写 INI 解析，只认 `[Desktop Entry]` 段，注释/空行跳过，`=` 只切一次，**重复键取第一次**（与 GLib 行为一致，`configparser` 做不到）。读不到返回 None。 |
| 80 | `_localized(data, base)` | 按 `Name[zh_CN]` → `Name[zh]` → `Name` 取本地化名。 |
| 88 | `list_apps()` | 遍历 `APP_DIRS`，过滤非 `Application`、`NoDisplay=true`、`Hidden=true`、无 `Exec`、`TryExec` 不存在（`/` 是特例放行）的条目；按文件名去重（后面的目录覆盖前面的）；按名称排序后写缓存。 |
| 123 | `find_apps(query, limit=5)` | 四段式匹配：整串包含 → 前缀 → 子串 → `difflib` 模糊匹配（cutoff 0.6）。匹配字段是名称、`app_id`、去掉 `.desktop` 的 `app_id`，所以 `nautilus`、`org.gnome.Nautilus` 都能命中。 |
| 150 | `_spawn(argv)` | `Popen` 三路 `DEVNULL` + `start_new_session=True`：**脱离父进程会话**，viki 退出后打开的 GUI 应用继续活着。 |
| 160 | `launch_app(app)` | 优先 `gtk-launch app_id`，失败再 `gio launch <path>`，都失败抛带 stderr 的 `DesktopError`。 |
| 178 | `open_path(path)` | 存在性检查 + `xdg-open` 拉起默认程序。 |
| 189 | `open_url(url)` | **scheme 白名单**只有 `http/https/mailto`，防 `file://`、`javascript:` 之类的意外打开。 |
| 201 | `open_target(target)` | 统一入口，判定顺序：URL 正则 → 路径存在（`open_path`）→ 应用（唯一则启动，多个则报「请更精确」）→ `shutil.which` 可执行文件 → 找不到报错。这个顺序很重要：先文件后应用，避免同名应用抢走路径。 |
| 233 | `_run(cmd, text=None, timeout=5)` | `subprocess.run` 的薄封装，统一 `capture_output/text`。 |
| 237 | `_tk_root()` | tkinter 兜底后端：`ImportError` / `TclError` 都转成 `DesktopError` 并给可操作提示（装 wl-clipboard 或 xclip）。 |
| 250 | `clipboard_get()` | 依次尝试 `wl-paste --no-newline` → `xclip -o` → `xsel -o`（用 `shutil.which` 判断存在），任一返回码 0 即采用；全失败回退 tkinter；仍失败抛错。 |
| 273 | `clipboard_set(text)` | 同上的写入链 `wl-copy` → `xclip` → `xsel` → tkinter（`clipboard_clear` + `append` + `update`）。 |
| 304 | `notify(title, message, urgency="normal")` | `notify-send -a Viki -u <urgency>`；urgency 不在白名单时回落 normal；标题截 120、正文截 2000。 |
| 319 | `_read(path)` | 读 `/proc`、`/sys` 的通用小工具，失败返回空串（这类文件随时可能读不到）。 |
| 326 | `_human_bytes(num)` | 人类可读字节，B/KB 取整、其余保留一位小数。 |
| 334 | `_duration(seconds)` | 秒 → 「N 天 N 小时」/「N 小时 N 分钟」/「N 分钟」。 |
| 346 | `_os_name()` | 从 `/etc/os-release` 的 `PRETTY_NAME` 取发行版名，失败回退 `platform.system()`。 |
| 353 | `_memory_line()` | 解析 `/proc/meminfo`（kB），用 `MemAvailable`（无则 `MemFree`）算已用；有 swap 时追加交换分区行。 |
| 373 | `_disk_line()` | `shutil.disk_usage(home)`，统计的是 `/home` 所在分区。 |
| 384 | `_battery_line()` | 遍历 `/sys/class/power_supply/BAT*`，拼「容量% 状态」，无电池返回 None（台式机不显示这行）。 |
| 398 | `_network_line()` | 从 `/proc/net/route` 找默认路由（目的 `00000000` 且 `RTF_UP`），再读 `/sys/class/net/<if>/operstate` 判断是否 `up`。 |
| 416 | `system_status()` | 汇总：时间/时区/星期、主机名+发行版+桌面环境+会话类型、uptime+负载、内存、磁盘、电池、网络。每段拿不到就跳过，**任何一项缺失都不影响整体**。 |

---

### 3.6 `memory.py` — 短期会话 + 长期笔记

| 行 | 名称 | 作用与关键逻辑 |
| --- | --- | --- |
| 17 | `_STOPWORDS` / `_terms()` / `_SYNONYMS` | 停用词表 + jieba 分词；`_SYNONYMS` 把「习惯/喝/编辑器」映射成 `habit/drink/editor`，查询词与规范词一起参与检索。 |
| — | `canon_relation(value)` | 把「习惯」和 `habit` 统一成同一个关系名，`profile(relation=…)` 和 `forget` 都走它。 |
| 24 | `Session` | 一个 JSONL 会话文件 = 一段对话，每行一条 OpenAI 格式 message。 |
| 27 | `Session.__init__` | 只存路径，不读不写。 |
| 31 | `id` (property) | 文件名去后缀，如 `20261113-151122`，给 `/status` 和恢复提示用。 |
| 35 | `create()` | 按 `%Y%m%d-%H%M%S` 生成文件名，**同秒冲突时追加 `-2`、`-3`**，`touch` 建空文件。 |
| 47 | `latest()` | 按 mtime 倒序取第一个 `*.jsonl`，目录不存在或为空返回 None。 |
| 53 | `save(messages)` | **增量追加**：只写 `messages[_written:]`；每 50 条新增或消息回退时调 `_rewrite()` 整份压缩（`.tmp` + 原子替换）。写盘量 O(n) 摊还。 |
| 62 | `load()` | 逐行 `json.loads`，坏行跳过，只收有 `role` 的 dict；文件读失败返回空列表。 |
| 84 | `Notes` | 长期记忆，一个追加式 JSONL。 |
| 87 | `Notes.__init__` | 记路径并**立即**建父目录（与 `ToolRegistry` 的延迟策略相反，因为实例化即意味着要用）。 |
| 91 | `add(text)` | 空白压缩、非空校验、`ts` 到分钟、正文截 2000 字符、追加一行，返回总条数。 |
| 100 | `all()` | 读全部合法条目，坏行跳过。 |
| 114 | `search(query="", limit=5)` | 空 query 返回最近 `limit` 条（倒序）。否则用 **jieba** 对 query 分词（`cut_for_search`，过滤单字/虚词），别名先解析成主体名；打分：整串命中 +10、整词命中 +3；只保留分数 > 0 的，按（分数, 时间）倒序取前 limit。 |
| 142 | `format_notes(items)` | 拼成 `[时间] 内容` 多行，空列表给「(没有找到相关记忆)」。 |

> 为什么不用向量库：条目通常只有几十条，jieba 分词 + 关键词打分已经够用，
> 引入 embedding 会带来依赖、延迟和「为什么它没搜到」的不可解释性。

---

### 3.7 `harness.py` — CLI 外壳

| 行 | 函数 | 作用与关键逻辑 |
| --- | --- | --- |
| 33 | `clip(text, n)` | 先把所有空白压成单个空格，再截断加 `…`；现在只被 `/history` 用来截断消息。 |
| 38 | `class Tracer` | 事件消费者，只负责写 trace 文件。 |
| 41 | `Tracer.__init__` | 接收 trace 路径（可为 None，表示不落盘）。 |
| 44 | `Tracer.__call__(event)` | 把每个事件追加一行带 `HH:MM:SS` 的 JSON 到 `runs/`；**不向终端输出**。 |
| 61 | `parse_args()` | 建 parser：`base_url` / `model` 默认取常量，可用 `--base-url` / `--model` 覆盖；API Key 不在这里解析，统一走 `config.resolve_api_key()`。 |
| 91 | `build_agent(args)` | 根目录 `expanduser().resolve()` 并校验是目录（否则 `sys.exit`）；建 trace 目录；构造 `ChatClient`、`ToolRegistry`、`Agent` 并挂 `Tracer`。**这是全项目唯一的装配点**，依赖注入都在这里完成。 |
| 124 | `handle_command(line, agent, session)` | 解析斜杠命令，返回 `(是否退出, 当前会话)`。`/new` 会 `agent.reset()` 并新建 Session；`/history [n]` 默认 6 条、非法数字回落 6、assistant 的工具调用会显示成「[调用 x、y]」；`/tools` 列工具；`/memory [kw]` 走 `notes.search`；`/status` 显示模型、根目录、token 用量、消息数、shell 与确认状态；未知命令给提示。 |
| 180 | `repl(agent, session)` | 主循环：`read_task()` 读一条任务（多行，空行提交）；`/` 开头走 `handle_command`；否则 `agent.run(on_text=_stream)` 流式打印；出错回滚并继续；成功后 `session.save(agent.history)`。 |
| 210 | `main()` | 总装：无 task 即交互模式；`ask` 未指定时等于交互模式；交互模式下按需 `Session.latest()` + `agent.load_history()` 恢复，或 `Session.create()`；一次性模式把 `" ".join(args.task)` 交给 agent，若 `last_error` 非空则 `sys.exit(1)`（供脚本/CI 判断失败）。 |

---

### 3.8 `tests/` 已移出（备份在 `.backup-tests/`）

原来那三层测试（`mock_llm.py` 68 行、`test_core.py` 262 行、`test_e2e_mock.py` 99 行）
已整体移到 `.backup-tests/`。生产代码从不 import 它们，所以**删除不影响任何运行时行为**，
架构图里只少了「⑨ 测试」这一纵向切片。

| 维度 | 删除前 | 删除后 |
| --- | --- | --- |
| 回归防线 | 22 个单测 + 3 个端到端 | 无，改 `tools.py` 的安全规则只能手工验证 |
| 假模型 | `mock_llm.py` 可零成本跑通整链路 | 只能真调 API（花钱、要 Key、要网络） |
| 架构图 | ⑨ 子图 + 3 节点 + 4 条边 | 只剩 ①–⑧ 八个横向层 |

想恢复（例如改完 `tools.py` 想回归）：

```bash
cd ~/DSH/viki && cp -r .backup-tests tests
source ~/myvenv/bin/activate
python3 -m unittest discover -s tests -v
```

没有测试之后，至少手工跑这段冒烟（不花钱、不联网）：

```bash
source ~/myvenv/bin/activate
cd ~/DSH/viki
python3 - <<'PY'
from pathlib import Path
from tools import ToolRegistry
reg = ToolRegistry(Path.home())
print(reg.call("system_status", "{}"))                     # 期望：时间/内存/磁盘/网络
print(reg.call("read_file", '{"path":"~/.ssh/id_rsa"}'))   # 期望：[error] 隐私目录
print(reg.call("run_shell", '{"command":"rm -rf ~"}'))     # 期望：[error] 命令被拦截
PY
```

---

## 4. 数据与状态

| 路径 | 谁写 | 何时写 | 能否删除 |
| --- | --- | --- | --- |
| `data/sessions/*.jsonl` | `Session.save` | REPL 每轮结束后追加新消息 | 能，`--no-session` 可关 |
| `data/notes.jsonl` | `Notes.add` | 模型调用 `remember` 时追加 | 能 |
| `runs/run-*.jsonl` | `Tracer.__call__` | 每次 `request/response/tool` 事件追加一行 | 能，`--trace-dir` 可改 |

内存里的状态只在 `Agent.history` 一处：它既是「多轮对话」的载体，也是「会话落盘」的源数据。
**没有数据库、没有全局注册中心、没有后台线程**。

---

## 5. 现状核查（与 README 不一致的地方）

这些不是架构问题，而是会影响「一上手就能跑」的事实：

1. ~~`loop.py` 把 tiktoken 放在模块导入期，且没有回退。~~
   **已解决（2026-11-30）**：tiktoken 已移除，上下文预算改用字符数粗估，
   token 用量以服务端返回的 `usage` 为准，见附录 J。
2. **README 里的 `--doctor` 和 `--set-key` 在 `parse_args()` 中并不存在。**
   对应的 `desktop.which_summary()`、`config.save_config()`、`config.TOKENIZER_CACHE`
   都已在精简中删除。
3. **`tests/` 已移出，没有任何自动化回归。** 22 个单测 + 3 个 e2e 都在 `.backup-tests/`，
   改 `tools.py` 的安全规则（路径围栏、危险命令、覆盖保护）只能靠 3.8 节的手工冒烟。
4. **API Key 只从环境变量 `DEEPSEEK_API_KEY` 读取**，不再有落盘文件；
   记得别把它写进代码、脚本或 shell 历史里，也不要把 `export` 命令提交到仓库。
5. **没有 `requirements.txt` / `pyproject.toml`**，唯一的第三方依赖 `jieba` 只写在 README 里。
6. `desktop.py:35` 的 `_NAME_KEYS` 未被使用（`_localized()` 用的是 f-string 版本）。
7. `.backup-20261112/`（改造前 4 文件原版）与 `.backup-tests/`（已移出的测试）
   都是历史存档，不参与任何 import。

---

## 6. 如果要继续改造

| 目标 | 落点 |
| --- | --- |
| 加一个工具 | `tools.py::_register_builtins()` + 一个 `_xxx()` 方法（见 README 第 144 行示例） |
| 换模型 / 换服务 | 改 `--base-url` / `--model`，`llm.py` 不动 |
| 加摘要式上下文压缩 | `loop.py::fit_context()`，把「整段丢弃」换成「丢之前先摘要」 |
| 加 GUI / 托盘 | 新增一层 `ui/`，复用 `Agent` + `on_event`，不要让 UI 直接调 `tools` |
| 加沙箱 | 现在 `_run_shell` 只是正则安全带，真正的沙箱要在 `subprocess` 层（bubblewrap / nsjail） |
| 让记忆可检索得更好 | 已用 jieba + 同义词表；下一步可考虑 BM25 或向量 |

---

## 附录 A：安全兜底移除记录（2026-11-14）

备份：`.backup-guards-20261114/`（改动前的 7 个脚本 + README）。

### A.1 删除的护栏

| 位置 | 原来 | 现在 |
| --- | --- | --- |
| `tools._resolve()` | 只允许 `--root` 与 `/tmp`，越界报错 | 任意路径，`~` 与相对路径仍会展开 |
| `tools._is_secret()` | `~/.ssh`、`.gnupg`、`.aws`、浏览器配置等一律拒绝 | 函数与黑名单已删除，可正常访问 |
| `tools._resolve()` | `config.json` 精确禁读 | 已删除，**API Key 可被工具读到** |
| `tools._write_file()` | 已存在文件必须 `overwrite=true` | 直接覆盖；`overwrite` 参数已从 schema 移除 |
| `tools._run_shell()` | `_DANGEROUS` 7 条正则拦截 | 全部删除，命令直接执行 |
| `tools._confirm()` | `--ask` / `--no-ask` 人工确认 | 函数与两个开关已删除 |
| `harness.parse_args()` | `--no-shell` / `--allow-dangerous` | 两个开关已删除 |
| `desktop.open_url()` | 只允许 `http/https/mailto` | 任意 scheme 直接交给 `xdg-open` |
| `llm._post_with_retry()` | 429/5xx/网络抖动重试 2 次 | 单次请求；保留 `LLMError` 归一化 |
| `llm._send_key` | 只对 deepseek.com 发 Key | 只要配置了 Key 就发送，**换第三方 base_url 注意** |
| `tools._clip()` | 工具结果截断到 8000 字符 | 已删除，结果原样回填 |
| `tools._read_file()` | >2MB 拒绝、`\0` 判二进制 | 都可读，`errors="replace"` |
| `tools._write_file()` | 单次 1M 字符上限 | 已删除 |
| `tools._search_files()` | 6 秒 deadline、limit≤100 | 已删除，只保留 `limit` |
| `tools._list_dir()` | 最多 200 项 | 全量列出 |
| `desktop.which_summary()` / `_tk_available()` / `_NAME_KEYS` | 给 `--doctor` 用的死代码 | 已删除 |

### A.2 保留的兜底（与循环强耦合，删了会坏）

| 保留项 | 删掉会怎样 |
| --- | --- |
| `fit_context()` | 长对话超预算，服务端直接 400（单条超长消息不再截断） |
| `max_turns` | 模型反复调工具时无限循环烧钱 |
| Ctrl-C 时的 `tool_call_id` 占位补齐 | 下一次请求消息结构非法，会话作废 |
| `call()` 的 `except Exception → "[error] …"` | 工具一报错整个进程就退出，模型无法自纠 |
| `LLMError` 归一化 | 网络/HTTP 错误直接 traceback |

### A.3 恢复方式

```bash
cd ~/DSH/viki
cp .backup-guards-20261114/tools.py .        # 只恢复工具层
# 或全部恢复
cp .backup-guards-20261114/{config,llm,loop,memory,tools,desktop,harness}.py .
```

---

## 附录 B：第二轮精简记录（2026-11-16）

总行数 1579 → 1468。原则：**只删「防御意外」的 catch，保留「行为本身」的 catch**。

### B.1 删掉的 try/except

| 位置 | 原来捕获 | 现在 |
| --- | --- | --- |
| `config.load_config()` | `OSError` / `JSONDecodeError` | 文件不存在返回 `{}`，JSON 损坏直接抛 |
| `config.save_config()` | `OSError` | 函数整体删除（本来就没人调用） |
| `llm._post()` | `HTTPError` / `JSONDecodeError` / `URLError` | 原样抛出，由 `Agent.run()` 的 `except Exception` 统一转成提示 |
| `llm._parse()` | `KeyError` / `IndexError` / `TypeError` | 直接索引 |
| `llm.LLMError` | 异常类本身 | 删除（不再需要中间层） |
| `loop._trim_last_message()` | 超长消息二分截断 | 函数删除，`fit_context()` 直接返回可能超预算的窗口 |
| `tools._display_path()` | `ValueError` | 改用 `Path.is_relative_to()` |
| `tools._list_dir()` | 单条 `stat` 的 `OSError` | 直接 `stat` |
| `desktop._parse_desktop_file()` | 读文件 `OSError` | 直接读 |
| `desktop._disk_line()` | `shutil.disk_usage` 的 `OSError` | 直接调用 |
| `desktop._network_line()` | `int(hex, 16)` 的 `ValueError` | 直接转换 |
| `desktop.system_status()` | uptime 的 `ValueError` / `OSError` | 直接转换 |
| `memory.Session.load()` | 文件 `OSError` + 行 `JSONDecodeError` | 坏文件直接抛 |
| `memory.Notes.all()` | 同上 | 同上 |
| `memory.Notes.add()` | 空文本 `ValueError` | 允许写入空记忆 |
| `harness.Tracer.__call__()` | trace 写入失败 | 写失败直接抛 |
| `harness.build_agent()` | trace 目录 `OSError`、`LLMError` | 直接建目录；客户端不再抛配置异常 |
| `harness.handle_command()` | `/history` 的 `ValueError` | 用 `str.isdigit()` 判断 |
| `harness.repl()` | 会话保存 `OSError` | 直接 `save()` |

### B.2 保留的 try/except（行为，不是防御）

> **2026-11-17 更新：这些也全部删除了，见附录 E。**

| 位置 | 保留原因 |
| --- | --- |
| `harness.repl()` | `input()` 的 `EOFError/KeyboardInterrupt` = 退出 REPL；`agent.run()` 的 `KeyboardInterrupt` = 中断当前任务 |
| `harness.main()` | 一次性任务按 Ctrl-C 时打印「已中断」而不是 traceback |
| `loop.run()` ×2 | 请求阶段 Ctrl-C → 立即返回；工具执行阶段 Ctrl-C → 给未执行的 `tool_call_id` 补占位（否则会话结构非法） |
| `loop.run()` 的 `except Exception` | 模型不可达/响应异常 → `[harness] 模型调用失败：…`，并设置 `last_error` 让退出码为 1 |
| `tools.call()` | JSON 坏、工具内部异常 → `[error] …` 回填，模型才能自纠 |
| `tools._run_shell()` | `TimeoutExpired` → 返回已产生的部分输出 |
| `desktop.clipboard_*()` / `_tk_root()` | 多后端回退链本身（wl → xclip → xsel → tk） |
| `desktop._read()` | `/proc`、`/sys` 条目可能不存在，读不到返回空串 |

### B.3 行为变化

1. **单条超长消息不再截断**：粘贴 2 万字时整个窗口可能超过 `--context-tokens`，由服务端决定报错或接受。
2. **`config.json` 损坏**：启动直接 `JSONDecodeError`（原来是静默用默认值）。
3. **会话/笔记文件损坏**：`--continue` 或 `recall` 会抛异常（原来跳过坏行）。
4. **模型服务不可达**：仍是一条友好提示 + `exit 1`，只是文案由底层异常决定。

---

## 附录 C：历史遗留清理与逐行注释（2026-11-16）

### C.1 删掉的历史遗留

| 位置 | 内容 | 原因 |
| --- | --- | --- |
| `config.py` | `TOKENIZER_CACHE` 常量 | 定义了但从未被引用 |
| `config.py` | `save_config()` | 上一轮已无调用方，本轮删除 |
| `llm.py` | `self.key_source` | 只赋值、从不读取 |
| `desktop.py` | `DesktopApp.exec` / `.terminal` 字段 | 只写入、从不读取（启动用 `app_id`/`path`） |
| `desktop.py` | `list_apps(force=False)` 的 `force` 参数 | 从未传过；缓存保留 |
| `loop.py` | 未使用的 `import os`、`from pathlib import Path` | 死导入 |

### C.2 注释风格

每个脚本的**每条可执行语句**都在行尾带中文注释（`# …`），说明这一行在做什么、为什么这么做。
以下三类行没有行尾注释，因为它们本身就是说明或纯结构：

1. 模块/函数文档字符串；
2. `def` / `class` / `@decorator` 声明行（紧随其后的 docstring 已解释）；
3. JSON Schema 里的字面量与多行字符串（如 `"type": "object"`、`SYSTEM_PROMPT` 正文）。

按可执行语句统计，注释覆盖率：config 90%、desktop 93%、memory 89%、llm 85%、harness 84%、loop 77%、tools 72%
（tools 的缺口主要是 13 个工具 schema 的字面量行）。

---

## 附录 D：API Key 只走 config.json（2026-11-16）

> **2026-11-30 更新：改成只读环境变量 `DEEPSEEK_API_KEY`，见附录 K。**

| 维度 | 之前 | 现在 |
| --- | --- | --- |
| 读取顺序 | 显式参数 > `VIKI_API_KEY` > `DEEPSEEK_API_KEY` > `config.json` | **只读 `config.json`** |
| 返回值 | `(key, 来源)` 元组，用于 `/status` 展示来源 | `str`，没配置时 `""` |
| 参数 | `resolve_api_key(explicit=None)` | 无参数 |
| 注入 | `ChatClient(api_key=...)` 可传 | 参数已删除，只接受 base_url / model |

连带改动：`llm.ChatClient.__init__` 直接 `self.api_key = resolve_api_key()`；
README「配置」一节、架构图的 `CFGKEY` 节点与 config 函数表已同步。

注意：`config.json` 现在是 Key 的唯一来源，换机器时要手动带上；
它已在 `.gitignore` 中，**不要提交**。

---

## 附录 E：删除全部 try/except（2026-11-17）

> **2026-11-19 更新：`harness.repl()` 恢复了一层边界兜底，见附录 F。**

按「保证不出错」的前提，`grep -c except *.py` 现在全部为 0。

### E.1 删掉的位置

| 文件 | 原来捕获 | 现在 |
| --- | --- | --- |
| `tools.call()` | `JSONDecodeError` + 任意工具异常 → `[error] …` | 参数坏或工具抛异常时直接向上抛，进程会带 traceback 退出 |
| `tools._run_shell()` | `TimeoutExpired` → 返回部分输出 | 命令超时直接抛 |
| `loop.Agent.run()` | `KeyboardInterrupt` ×2、`Exception` → 提示文案 | 不再拦截；`last_error` 字段一并删除 |
| `harness.repl()` | `EOFError`/`KeyboardInterrupt` 退出、`KeyboardInterrupt` 兜底 | 直接 `input()`；Ctrl-D / Ctrl-C 都会抛 |
| `harness.main()` | 一次性任务的 `KeyboardInterrupt` | 删除 |
| `desktop._tk_root()` | `ImportError` / `TclError` | 直接 import、直接 `Tk()` |
| `desktop.clipboard_get/set()` | 后端失败跳过、tk 读写失败 | 任一后端抛异常就中断 |
| `desktop._read()` | `OSError` → `""` | 读不到 `/proc`、`/sys` 条目会抛 |

顺带删除：事件消费者里不可达的 `interrupted` 分支（已经没有任何地方 emit 它）。

### E.2 行为变化

1. **按 Ctrl-C**：直接 traceback 退出；不会再有 `[已中断]`，也不会补 `[用户中断，未执行]` 占位。
2. **Ctrl-D / 管道读完**：REPL 抛 `EOFError` 退出。
3. **模型服务不可达 / 返回异常 JSON**：traceback，不再有 `[harness] 模型调用失败：…`。
4. **模型给了坏参数（非 JSON）**：`json.JSONDecodeError` 直接抛出（这以前会被回填给模型自纠）。
5. **工具内部异常**（如权限不足）：直接抛出，`role=tool` 的结果不会产生，历史可能留下「有 tool_calls 没 tool 结果」的状态。
6. **`desktop._read()` 读不到文件**：`system_status` 会整体失败（以前只是少一行）。
7. **`harness.main()`**：一次性任务不再有失败退出码 1 的逻辑（`last_error` 已删除）。

### E.3 恢复

```bash
cd ~/DSH/viki && cp .backup-noexcept-20261117/*.py .
```

---

## 附录 F：REPL 兜底与两处性能优化（2026-11-19）

### F.1 REPL 边界恢复一层 try/except

`harness.repl()` 只包住 `agent.run(line)` 一处：

```python
snapshot = list(agent.history)      # 出错时回滚到本轮开始前
try:
    answer = agent.run(line)
except Exception as exc:            # 只兜 Exception，Ctrl-C 仍然直接退出
    agent.history = snapshot        # 丢掉半截这一轮
    print(f"[harness] 本轮失败：{type(exc).__name__}: {exc}")
    continue
```

回滚是为了避免「assistant 带 tool_calls、却没有 tool 结果」的半截历史被下一轮发出去。

### F.2 fit_context 去掉 O(n²) token 计算

原来每丢一轮就 `context_size()` 全量重新编码。现在进函数时算一次
`sizes = [_message_tokens(m) for m in body]`，维护 `total`，丢块时做减法。

实测（60 条历史、预算 1500）：`encode` 调用 **1652 → 142**（约 11.6 倍）；
随机 200 组输入与旧实现输出完全一致。

### F.3 Session.save 改为增量追加

| 维度 | 之前 | 现在 |
| --- | --- | --- |
| 每轮写盘 | 整份重写 O(n) | 追加 `messages[_written:]`，摊还 O(1) |
| 压缩 | 无 | 每 50 条新增（或消息回退）整份 `_rewrite()` 一次 |
| 恢复 | `load()` 全量读 | `load()` 读完全量后把 `_written` 对齐，续聊不会重复追加 |
| 原子性 | 每轮 `.tmp` + replace | 只在压缩/回退时做 |

---

## 附录 G：流式输出、多行输入与费用估算（2026-11-19）

### G.1 流式输出（SSE，无新依赖）

`llm.ChatClient` 新增 `stream=True, on_text=回调`：`_parse_stream()` 用 `urllib` 直接读
`data:` 行，文本片段立刻回调；工具调用按 `index` 累积 `id/name/arguments` 后还原成 `ToolCall`。
若服务端返回的其实是普通 JSON（`Content-Type: application/json`），自动退回 `_parse()`。

`Agent.run(task, on_text=None)` 把回调透传给 `chat()`；`harness._stream()` 负责 `print(..., end="", flush=True)`。

### G.2 多行输入

`harness.read_task()`：首行读入后，若以 `/` 开头按命令处理；否则继续读，直到**空行**提交。
续行提示是 `... `。

### G.3 费用估算

| 位置 | 内容 |
| --- | --- |
| `config.PRICE_INPUT_PER_M` / `PRICE_OUTPUT_PER_M` | 单价（元/百万 token），按实际服务改 |
| `Agent._add_usage()` | 优先用服务端 `usage`，缺失时用 `context_size` / `estimate_tokens` 本地估算 |
| `Agent.estimated_cost()` | 输入×单价 + 输出×单价 |
| `/status` | 显示 `输入 N / 输出 M tokens · 约 ¥X`，`/new` 时归零 |

> 流式请求会带 `stream_options.include_usage`，DeepSeek 等兼容服务会额外发一个带 `usage` 的包。

---

## 附录 H：按任务预取记忆（2026-11-20）

### H.1 问题

用户说「我想 kin 了」，`recall("我想kin了")` 其实能命中 3 条笔记，但模型没调用工具，
直接回答「没看懂 kin 是啥」——**能力在，但没被触发**。

### H.2 做法

`Agent.run()` 在进入循环前先查一次记忆：

```python
memory = self._memory_context(task)      # Notes.search(task, limit=3)
...
system = self.system_message()
if memory:
    system["content"] += "\n\n可能相关的长期记忆（供参考，不要生硬复述）：\n" + memory
```

- 最多 3 条，避免灌上下文；
- 只注入 system，**不写进 history**，多轮里不会越积越多；
- 检索不到就完全不注入，无关闲聊不受影响；
- 同时系统提示加了一条：遇到不认识的人名/缩写/昵称，先 `recall` 再追问。

### H.3 效果

| 输入 | 行为 |
| --- | --- |
| `我想kin了` | system 里带上 `kin.mbti = ISTJ` 等条目，模型直接理解 |
| `你好呀` | 检索为空，不注入 |
| 模型仍主动 `recall` | 不冲突，结果照常回填 |

---

## 附录 I：每轮自动抽取长期记忆（2026-11-20）

`Agent.capture(text)` 用 `CAPTURE_PROMPT` 做一次独立、无工具的轻量调用，
要求模型只输出 JSON 数组；`harness._capture()` 在 `agent.run()` 成功后调用，REPL 与一次性任务都生效。

| 细节 | 做法 |
| --- | --- |
| 触发 | 每轮成功后（含一次性任务）；失败只打印一句，不影响会话 |
| 解析 | 取第一个 `[` 到最后一个 `]`，容忍代码块和前后说明；解析失败返回 0 |
| 写入 | `notes.add(text, subject, relation, value)`；同键覆盖、完全重复跳过 |
| 用量 | 抽取调用的 token 也计入 `agent.usage`，`/status` 能看到 |
| 成本 | 每个任务多一次短调用（`max_tokens=400`，无工具） |

示例：用户说「我生日是 7 月 7 日」，`data/notes.jsonl` 会多一条：

```json
{"subject": "vin", "relation": "birthday", "value": "07-07", "text": "生日 7 月 7 日"}
```

---

## 附录 J：去掉 tiktoken，改用服务端 usage（2026-11-30）

### J.1 变化

| 维度 | 之前 | 现在 |
| --- | --- | --- |
| 计数方式 | tiktoken `cl100k_base` 精确编码 | 字符粗估：中文 1 字≈1 token，其余 4 字符≈1 token |
| 依赖 | 需要 tiktoken + 词表 | 无，启动不再加载/下载词表 |
| 用量来源 | `usage` 可选，缺失时本地估算 | 直接用服务端返回的 `usage` |
| 展示 | `/status` 看累计 | 每轮回答后多打印一行 `[usage]` |

### J.2 每轮输出

REPL 和一次性任务都会在回答之后打印：

```
[usage] prompt=840 completion=92 total=932 cache_hit=640
```

- `cache_hit` 优先取 DeepSeek 的 `prompt_cache_hit_tokens`，兼容 OpenAI 的
  `prompt_tokens_details.cached_tokens`，没有就是 0；
- 一轮里如果发生多次模型调用（工具往返），这一行是累加值；
- 自动记忆抽取的用量只计入 `/status` 的会话总量，不进这一行。

### J.3 代价

`fit_context()` 的预算从「精确 token」变成「字符粗估」：中文略保守、英文略宽松，
`--context-tokens` 的数值含义变粗，但裁剪逻辑本身没变。

---

## 附录 K：改用环境变量提供 API Key，删除 config.json（2026-11-30）

| 维度 | 之前 | 现在 |
| --- | --- | --- |
| Key 来源 | `config.json` 的 `api_key` | 环境变量 `DEEPSEEK_API_KEY` |
| 配置文件 | `viki/config.json`（600） | **删除**，项目里没有配置文件 |
| base_url / model | `config.json` + 环境变量 + CLI | 默认值 + `--base-url` / `--model` |
| 其他环境变量 | `VIKI_BASE_URL` / `LLAMA_BASE_URL` / `VIKI_MODEL` | 不再读取 |

`config.resolve_api_key()` 现在只有一行：

```python
return os.environ.get("DEEPSEEK_API_KEY", "").strip()
```

用法：

```bash
export DEEPSEEK_API_KEY=sk-...     # 建议写进 ~/.bashrc
python3 harness.py
```

如果没设置这个变量，请求会得到 401（服务端报 `Authentication Fails`）。
