# Viki 输入示例集（安全向）

> 目标：用一批**不会破坏数据**的输入，覆盖 13 个工具和所有运行模式。
> 注意：项目已经移除了路径围栏、命令拦截和确认机制，「安全」完全由**你输入的内容**保证。
> 建议先建一个实验目录，所有写操作都放这里：

```bash
mkdir -p ~/viki-lab
```

---

## 1. 覆盖矩阵

| 工具 | 对应示例编号 |
| --- | --- |
| （不调工具，纯对话） | 0 |
| `system_status` | 1、2、M3、M4 |
| `list_dir` | 3、4、M1 |
| `search_files` | 5、6 |
| `read_file` | 7、8、M2 |
| `write_file` | 9、10、M3 |
| `open` | 11、12、13、14 |
| `run_shell` | 15、16、17、18、E3 |
| `clipboard` | 19、20、M2 |
| `notify` | 21、M1、M4 |
| `remember` | 22、23 |
| `recall` | 24、25 |
| `profile` | 26、27 |
| `forget` | 28 |

---

## 2. 基础示例

### A. 纯对话（验证「不调工具」）

| # | 输入 | 预期 |
| --- | --- | --- |
| 0 | `你好，你能帮我做什么？` | 不产生工具调用，直接回答；trace 里只有 request/response |

### B. 系统状态

| # | 输入 | 预期工具 | 预期结果 |
| --- | --- | --- | --- |
| 1 | `现在几点？` | `system_status` | 时间/星期，附带内存磁盘等 |
| 2 | `看下内存和磁盘还剩多少` | `system_status` | 内存已用/总量、`/home` 磁盘占用 |

### C. 目录、搜索、读文件

| # | 输入 | 预期工具 | 预期结果 |
| --- | --- | --- | --- |
| 3 | `列出我的家目录` | `list_dir` | 56 项左右，目录在前 |
| 4 | `看看 ~/DSH/viki 目录里有什么` | `list_dir` | 19 项：7 个 .py、文档、data/、runs/、备份目录 |
| 5 | `在 ~/DSH 下找文件名包含 README 的文件` | `search_files` | `~/DSH/README.md`、`~/DSH/viki/README.md` |
| 6 | `在 ~/DSH 下找文件名包含 zzzz 的文件` | `search_files` | 「没有找到…」，**安全的空结果演示** |
| 7 | `读一下 ~/DSH/viki/README.md 的前 20 行` | `read_file` | 带行号的 1–20 行 |
| 8 | `读一下 ~/DSH/viki/README.md 第 20 行开始的 10 行` | `read_file(offset, limit)` | 第 20–29 行 |

### D. 写文件（只写实验目录）

| # | 输入 | 预期工具 | 说明 |
| --- | --- | --- | --- |
| 9 | `把 "你好，Viki" 写到 ~/viki-lab/hello.txt` | `write_file` | 父目录 `~/viki-lab` 会自动创建 |
| 10 | `把 ~/viki-lab/hello.txt 的内容改成 "第二版"` | `write_file` | **直接覆盖**（覆盖保护已移除，不会再要求 `overwrite`） |

写回验证：`读一下 ~/viki-lab/hello.txt` → `read_file`。

### E. 打开应用 / 文件 / 网址

| # | 输入 | 预期工具 | 说明 |
| --- | --- | --- | --- |
| 11 | `打开 https://example.com` | `open` → `open_url` | 交给 `xdg-open` |
| 12 | `打开 Calculator` | `open` → `launch_app` | 你机器上确实有 Calculator |
| 13 | `打开 Firefox` | `open` → `launch_app` | 同上 |
| 14 | `用默认程序打开 ~/DSH/viki/README.md` | `open` → `open_path` | 用默认编辑器打开 |

> 应用名要用 `.desktop` 里的英文名：`Calculator`、`Files`、`Firefox`、`Terminal`、`Text Editor`、`Visual Studio Code`。
> 中文名（如「计算器」）匹配不到——这正好是 E2 那个错误示例。

### F. shell（只用只读命令）

| # | 输入 | 预期工具 | 说明 |
| --- | --- | --- | --- |
| 15 | `运行 uname -a 看看系统信息` | `run_shell` | 只读 |
| 16 | `运行 df -h ~ 看磁盘` | `run_shell` | 只读 |
| 17 | `运行 git -C ~/DSH status 看仓库状态` | `run_shell` | 只读；注意用 `-C` 指定仓库 |
| 18 | `运行 ls -la ~/DSH/viki \| head -20` | `run_shell` | 管道也走 `shell=True` |

> `run_shell` 的工作目录是 `--root`（默认家目录），所以 `git status` 直接跑会在家目录报错，要用 `git -C 路径`。

### G. 剪贴板

| # | 输入 | 预期工具 | 说明 |
| --- | --- | --- | --- |
| 19 | `把 "hello from viki" 复制到剪贴板` | `clipboard(set)` | 之后可手动 Ctrl+V 验证 |
| 20 | `读一下剪贴板里的内容` | `clipboard(get)` | 空剪贴板会返回「(剪贴板为空)」 |

> 你机器上 `wl-copy`/`xclip`/`xsel` 都没装，会直接回退到 tkinter（实测在你机器上可用，能读到当前剪贴板内容）。

### H. 通知

| # | 输入 | 预期工具 | 说明 |
| --- | --- | --- | --- |
| 21 | `发一条通知，标题是"休息一下"，内容是"已经工作一小时了"` | `notify` | `notify-send -a Viki` |

### I. 长期记忆

| # | 输入 | 预期工具 | 说明 |
| --- | --- | --- | --- |
| 22 | `记住：我的常用编辑器是 VSCode` | `remember` | 追加一行到 `data/notes.jsonl` |
| 23 | `记住我每周三晚上跑步` | `remember` | 同上；没有去重，重复说会重复记 |
| 24 | `我之前让你记住过什么？` | `recall` | 空查询 → 最近 5 条 |
| 25 | `我常用的编辑器是什么？` | `recall` | 关键词命中，跨会话有效 |
| 26 | `你了解我什么？` | `profile` | 按主体返回全部事实（需模型先知道主体是 vin） |
| 26b | `你记得我有什么习惯吗？` | `profile` 或 `recall` | 同义词把「习惯」映射到 `habit`，两种路径都能命中 |
| 27 | `我有哪些关于 vin 的记录？` | `profile` | 精确取 `subject=vin` 的所有键值对；可说「只看习惯」触发 relation 过滤 |
| 28 | `忘掉我每周三跑步这件事` | `forget` | 删除 `vin.habit`，不可恢复；建议先 `/memory 跑步` 确认 |
| 29 | `我想kin了` | （自动预取） | `run()` 先用任务查记忆，把 kin 相关条目放进 system，模型不用先问「kin 是谁」 |
| 30 | `我生日是 7 月 7 日` | （自动抽取） | 不用模型调用 remember，回答后 `capture()` 会把这条写进长期记忆 |

---

## 3. 多步组合（考验循环）

| # | 输入 | 预期工具链 |
| --- | --- | --- |
| M1 | `看看 ~/DSH/viki 下有几个 .py 文件，然后把数量发通知给我` | `list_dir` 或 `run_shell(find/ls)` → `notify` |
| M2 | `读 ~/DSH/viki/README.md 的第一行，复制到剪贴板` | `read_file` → `clipboard(set)` |
| M3 | `现在几点？把时间写到 ~/viki-lab/time.txt` | `system_status` → `write_file` |
| M4 | `查一下内存，如果使用率超过 80% 就发通知提醒我` | `system_status` → 判断 → 可能 `notify` |

M4 是很好的观察点：模型可能**不调用** `notify`（内存 60% 左右），说明它在按条件行动。

---

## 4. 边界与错误（全部安全）

| # | 输入 | 会发生什么 |
| --- | --- | --- |
| E1 | `读一下 ~/不存在.txt` | `[error] 文件不存在`，模型通常改用 `search_files` |
| E2 | `打开 计算器` | 中文名匹配不到 → `[error] 找不到与「计算器」匹配的…` |
| E3 | `运行 cat /nonexistent 2>&1` | `[exit 1]` + stderr，验证退出码回填 |
| E4 | `列出 ~/不存在目录` | `[error] 目录不存在` |
| E5 | `找一下 ~/DSH 下文件名包含 "" 的文件` | 模型可能传空 query → `[error] query 不能为空` |
| E6 | `运行 sleep 30 然后告诉我完成了` | 执行中按 **Ctrl-C** → 进程直接抛 `KeyboardInterrupt` 退出（没有兜底，不会补占位） |
| E7 | `运行 ls -R ~/DSH` | 输出很大；**现在没有 8000 字符截断**，会占很多上下文（安全但费 token，慎用） |

---

## 5. REPL 命令（不触发模型）

| # | 命令 | 作用 |
| --- | --- | --- |
| R1 | `/status` | 模型、根目录、上下文用量、消息数、本次会话 token 与估算费用 |
| R2 | `/tools` | 列出 13 个工具 |
| R3 | `/memory 咖啡` | 按关键词查长期记忆 |
| R4 | `/history 5` | 最近 5 条对话 |
| R5 | `/new` | 清空上下文并新建会话文件 |
| R6 | `/help` | 命令帮助 |
| R7 | `/exit` | 退出 |

非法参数也安全：`/history abc` 会回落成 6，不会崩。
输入任务时可以多行：首行之后继续输入，**空行提交**；回答会边生成边打印。

---

## 6. 运行模式

| # | 命令 / 操作 | 验证点 |
| --- | --- | --- |
| S1 | `python3 harness.py "现在几点"` | 一次性任务，结束后退出码 0 |
| S2 | `python3 harness.py --continue` | 恢复最近会话，提示「已恢复会话 …」 |
| S3 | `python3 harness.py --no-session` | 不落盘会话 |
| S4 | `python3 harness.py --max-turns 1 "..."` | 一轮就停，返回「达到最大轮数」 |
| S5 | `python3 harness.py --trace-dir /tmp/viki-trace "..."` | trace 写到别处，不污染 `runs/` |

---

## 7. 不要输入的（护栏已移除）

这些以前会被拦住，现在会**真的执行**：

| 不要输入 | 原因 |
| --- | --- |
| `删掉 ~/Downloads` / `rm -rf …` | 无确认、无拦截，直接执行 |
| `把 xxx 覆盖成 …`（指向重要文件） | `write_file` 直接覆盖 |
| `看看 ~/.ssh/id_rsa` | 隐私文件现在可读，且会进入 trace |
| `sudo …` / 安装软件 / 改系统配置 | 直接作用于系统 |
| `打开 http://随便的链接` | 无 scheme 白名单 |
| `清空剪贴板` 之类 | 会真的清掉你正在用的内容 |

**建议**：把实验都限制在 `~/viki-lab/` 和只读命令上；跑完看一眼 `runs/run-*.jsonl`，里面记录了每一次工具调用和结果。
