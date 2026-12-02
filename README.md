# Viki — 桌面助理智能体（最小 harness 改造版）

在原有 4 文件最小 harness 的基础上，把它从「编码 agent」改造成一个**能操作桌面的基础助理**：
多轮对话、打开应用/文件/网址、搜文件、读写文本、剪贴板、通知、系统状态、长期记忆。
功能保持克制，没有语音、GUI、定时任务和插件系统。

```
模型只会「说」。harness 的全部工作，是决定它说完之后发生什么。

  user ──▶ system prompt + 历史 ──▶ LLM ──┬─ 无 tool_calls ──▶ 最终答复
                                          └─ 有 tool_calls ──▶ 执行工具
                                                              └─ 结果回填 ──▶ 再问 LLM
```

## 快速开始

```bash
cd ~/DSH/viki
source ~/myvenv/bin/activate         # 需要 jieba
pip install -r requirements.txt      # 首次安装依赖（目前只有 jieba）
export DEEPSEEK_API_KEY=sk-...       # 建议写进 ~/.bashrc

python3 harness.py                   # 交互模式（多轮对话）
python3 harness.py "打开 Downloads"  # 一次性任务
python3 harness.py --continue        # 接着上一次会话聊
```

代码只依赖 Python 标准库加一个第三方库：`jieba`（记忆检索分词）。
第一次 `recall` 会加载 jieba 词典，约 0.3 秒；token 用量直接用模型服务返回的 `usage`，不在本地计数。

默认连接 `https://api.deepseek.com`，模型 `deepseek-flash`。换成本地
llama-server / vLLM / Ollama 只要改 base_url：

```bash
python3 harness.py --base-url http://127.0.0.1:8080/v1 --model qwen-local
```

## 交互命令

| 命令 | 作用 |
| --- | --- |
| `/new` | 清空上下文，开新会话 |
| `/history [n]` | 看最近 n 条对话 |
| `/tools` | 列出工具 |
| `/memory [关键词]` | 查看长期记忆 |
| `/status` | 模型、根目录、上下文用量、本次会话 token 与估算费用 |
| `/exit` | 退出 |

回答是流式打印的；输入支持多行（首行之后继续输入，**空行提交**）。
Ctrl-C 没有兜底：会直接抛 `KeyboardInterrupt` 中断进程，也不会补 tool 占位。
模型/网络出错时会打印 `[harness] 本轮失败…` 并回到提示符，不退出。

## 工具（13 个）

| 工具 | 能力 | 备注 |
| --- | --- | --- |
| `open` | 打开应用 / 文件 / 文件夹 / 网址 | 先判断 URL，再判断路径，最后找应用 |
| `search_files` | 按文件名搜索 | 跳过隐藏目录/缓存 |
| `list_dir` | 列目录 | 目录优先排序 |
| `read_file` | 读文本（带行号） | 任意路径，可用 offset/limit 分段 |
| `write_file` | 写/覆盖文本 | 直接覆盖，父目录自动创建 |
| `run_shell` | 执行命令 | 直接执行，无确认 |
| `clipboard` | 读/写剪贴板 | wl-copy → xclip → xsel → tkinter 依次回退 |
| `notify` | 桌面通知 | notify-send |
| `system_status` | 时间/负载/内存/磁盘/电池/网络 | 纯读 /proc 和 sysfs |
| `remember` / `recall` | 长期记忆 | JSONL + jieba 分词检索，不引向量库 |
| `profile` | 按主体取事实 | 精确匹配 subject，支持 `relation` 过滤和 `limit` |
| `forget` | 删除记忆 | 按 subject 或 subject.relation 删，不可恢复 |

工具可以直接读写任意路径。原来的路径围栏、隐私目录黑名单、
覆盖保护、危险命令拦截、shell 人工确认都已在 2026-11-14 移除；
`--root` 现在只作为相对路径的基准和 shell 的工作目录。

## 结构

```
viki/
├── harness.py      CLI / REPL / 命令 / 会话 / trace
├── loop.py         agent 状态机：多轮历史、上下文裁剪、轮数上限
├── llm.py          OpenAI 兼容客户端（错误归一化、Key 解析）
├── tools.py        工具注册表 + 13 个工具
├── desktop.py      桌面动作：应用发现/启动、剪贴板、通知、系统状态
├── memory.py       会话落盘（JSONL）+ 长期笔记
├── config.py       API Key / 模型 / 数据目录
├── .backup-tests/  已移出的 25 个测试（可恢复）
├── .backup-guards-20261114/  移除安全兜底前的代码备份
├── data/           运行时生成：sessions/、notes.jsonl
├── runs/           运行时生成：JSONL trace
└── .backup-20261112/  改造前的原始 4 个文件
```

## 配置

只需要一个环境变量：

```bash
export DEEPSEEK_API_KEY=sk-...      # 建议写进 ~/.bashrc
```

`base_url` / `model` 默认是 `https://api.deepseek.com` / `deepseek-flash`，
换服务时用 `--base-url` / `--model` 覆盖。项目里没有配置文件要维护。

费用估算的单价在 `config.py` 的 `PRICE_INPUT_PER_M` / `PRICE_OUTPUT_PER_M`（元/百万 token）。

## 数据与隐私

- 会话历史：`data/sessions/*.jsonl`，每轮只追加新消息，每 50 条压缩重写一次。
- 长期记忆：`data/notes.jsonl`，`remember` 追加、`recall` 检索；每轮按任务自动预取最多 3 条拼进 system，并在回答后自动抽取新事实写入（每轮多一次短调用）。
- trace：`runs/run-*.jsonl`，记录每次请求/响应/工具结果，方便排查；终端只显示最终答复，不再实时打印工具调用。
- 以上都可以直接删除，不影响程序运行；`--no-session` 可完全关闭会话落盘。

## 测试

`tests/` 已移到 `.backup-tests/`，仓库里没有自动化测试。需要回归时：

```bash
cd ~/DSH/viki && cp -r .backup-tests tests
source ~/myvenv/bin/activate
python3 -m unittest discover -s tests -v
```

不联网冒烟：

```bash
python3 - <<'PY'
from pathlib import Path
from tools import ToolRegistry
reg = ToolRegistry(Path.home())
print(reg.call("system_status", "{}"))
print(reg.call("run_shell", '{"command":"echo hi"}'))
PY
```

## 加一个工具

在 `tools.py` 的 `_register_builtins()` 里追加：

```python
self.add(Tool(
    "take_note", "Append a line to today's note file.",
    {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    self._take_note,
))
```

再写一个 `_take_note(self, text)` 方法即可——schema 会自动随请求发给模型。
耗时或危险的动作放到 `desktop.py`，让工具层只做参数/路径校验和错误回填。

## 已知限制（有意留白）

- 只有终端界面，没有托盘/GUI/全局快捷键。
- 没有屏幕理解（截图/OCR）、语音、日历、邮件。
- 上下文裁剪是"丢最旧轮次"，没有做摘要压缩。
- 剪贴板在 Wayland 下优先用 `wl-copy`；没装时回退到 tkinter（XWayland），
  进程退出后内容可能不被剪贴板管理器保留，装 `wl-clipboard` 更稳。
- 没有安全兜底：`run_shell` 无确认、读写不限目录，模型判断失误会直接作用于系统。

## 与原始最小 harness 的差异

| 维度 | 原版 | 现在 |
| --- | --- | --- |
| 定位 | 编码 agent | 桌面助理 |
| 对话 | 每次 `run()` 无状态 | 多轮历史 + 会话续聊 |
| 工具 | 文件 + shell | 桌面操作 + 文件 + shell + 记忆 |
| 上下文 | 依赖 tiktoken（缺失会崩） | 字符数粗估，token 用量以服务端 usage 为准 |
| Key | 硬编码在 llm.py | 环境变量 DEEPSEEK_API_KEY |
| 安全 | workspace 围栏 | 无围栏（2026-11-14 移除全部兜底） |
| 异常 | 无 | 只在 REPL 边界保留一层（2026-11-19） |
