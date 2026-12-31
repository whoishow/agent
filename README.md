# DeepSeek Agent

一个 Web + 终端双界面的 AI 编程助手：核心只有一个 `agent.py`，只用 Python 标准库，直接调用 DeepSeek 的流式接口，让模型在你自己的工作目录里读代码、查资料、改文件、跑测试。浏览器工作台在 `web.py` 与 `web_ui.html`，同样零第三方依赖。

设计出发点是：不装框架、不装依赖、不改环境，扔进任意目录就能跑。Windows、Linux、macOS、Termux 用同一份源码。

## 特性

- 单文件、零依赖，仅用 Python 标准库，无需 `pip install`
- Web 工作台：多会话侧栏、流式回复、工具卡片、审批卡片、文件预览、后台任务、模型/权限/设置面板、深色/浅色主题、手机响应式布局
- 本地 Web 服务：随机访问令牌、仅监听 127.0.0.1、SQLite 会话存储、SSE 断线重放、危险操作浏览器内确认
- 三种权限模式：只读分析、工作区可写、完全访问；可写模式越出工作区或删除前会请求批准
- 自主编程循环：读取、搜索、精准编辑、运行检查、根据结果继续修正
- 项目指令：自动读取 `AGENTS.md`；技能：按需加载 `.agent/skills/<名称>/SKILL.md`
- 只读子代理：把独立调查交给隔离上下文，拿回带文件位置的结论，不污染主会话
- 后台任务：服务器、监听器、长测试可放后台，支持查看输出和结束进程树
- 文件写入原子化，自动备份、可连续撤销；保留原文件的 LF/CRLF 与 UTF-8 BOM
- 完整会话持久化：重启后保留工具调用轨迹，同时按预算分级压缩
- 凭据文件对全部工具一致拒绝；危险命令先拦截、再询问
- 流式输出，Markdown、代码块和 diff 在终端里渲染
- 记住项目约定与跨项目的用户偏好
- 自动识别终端能力：旧式控制台自动降级为纯 ASCII 界面，现代终端保留鲸鱼横幅
- 针对终端宽度、编码、颜色、Shell 和进程树处理做了跨平台适配

## 环境要求

- Python 3.9 及以上（开发与自检环境为 3.13）
- 能访问 `https://api.deepseek.com`，或配置自己的兼容网关
- 终端能显示中文；不支持盲文或制表符字形的旧控制台会自动使用纯文本界面
- Windows 10 以上终端支持 ANSI 颜色；没有 ANSI 支持时颜色和光标状态行自动关闭，也可用 `NO_COLOR=1` 手动关闭
- Web 工作台需要现代浏览器（Chrome / Edge / Firefox / Safari），不加载任何外部 CDN 或在线字体

## 安装

```sh
git clone <仓库地址> deepseek-agent
cd deepseek-agent
```

没有其他步骤，也不需要虚拟环境。程序运行后会在当前工作目录创建 `.agent/`，在程序目录创建 `.agent_user/`。

## 配置 API Key

优先读环境变量 `DEEPSEEK_API_KEY`，其次读脚本目录下的 `key.txt`。交互式启动时若两处都没有，会尝试打开浏览器并提示粘贴。

Windows PowerShell：

```powershell
$env:DEEPSEEK_API_KEY = "sk-xxxxxxxx"
py -3 agent.py
```

Windows CMD：

```bat
set DEEPSEEK_API_KEY=sk-xxxxxxxx
py -3 agent.py
```

Linux / macOS / Termux：

```sh
export DEEPSEEK_API_KEY=sk-xxxxxxxx
python3 agent.py
```

也可以写入 `key.txt`：

```sh
# Linux / macOS / Termux
printf 'sk-xxxxxxxx' > key.txt
chmod 600 key.txt
```

```powershell
# Windows：建议用环境变量；若落盘，至少放在仅当前用户可访问的目录
Set-Content -Path .\key.txt -Value 'sk-xxxxxxxx' -Encoding ascii
```

POSIX 系统上 `key.txt` 权限过宽时会给出警告。Windows 上不会自动修改 NTFS 权限，请自行保护该文件。

## 用法

直接启动，默认进入 Web 工作台（Windows 把 `python3` 换成 `py -3` 或 `python`）：

```sh
python3 agent.py                                 # Web 工作台（默认）
python3 agent.py --cli                           # 终端交互模式
python3 agent.py "帮我看看这个目录下的代码有什么问题"   # 一次性任务
python3 agent.py --port 9000 --no-open           # Web：指定端口，不自动打开浏览器
```

Termux 首次使用：

```sh
pkg install python
termux-setup-storage   # 仅当需要访问手机共享存储时
python3 agent.py
```

退出码：`0` 成功、`1` 失败或未执行、`130` 用户中断。

任务进行中按 `Ctrl+C` 发停止信号并回滚本轮上下文；空闲时按 `Ctrl+C` 退出并返回 `130`。文件已经落盘的修改不会因为上下文回滚而消失。

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | API Key，优先于 `key.txt` |
| `DEEPSEEK_API_URL` | `https://api.deepseek.com/chat/completions` | 接口地址，可指向代理或自建网关 |
| `DEEPSEEK_MODEL` | `deepseek-flash` | 模型名 |
| `DEEPSEEK_TEMPERATURE` | `0.2` | 采样温度，范围 0–2 |
| `DEEPSEEK_TIMEOUT` | `120` | 单次接口超时，单位秒 |
| `AGENT_CWD` | 启动目录 | 初始工作目录 |
| `AGENT_SHELL` | `1` | 设为 `0` 禁用 shell 和后台任务工具 |
| `AGENT_SHELL_TIMEOUT` | `120` | 前台命令超时，单位秒 |
| `AGENT_CONFIRM` | `1` | 交互终端中危险命令是否询问确认 |
| `AGENT_MAX_ROUNDS` | `24` | 单次任务最多工具调用轮数 |
| `AGENT_SUBAGENT_ROUNDS` | `8` | 子代理默认最多工具轮数，范围 1–16 |
| `AGENT_CTX_BUDGET` | `90000` | 上下文预算，单位字符（约 3 字符/token 的保守估算） |
| `AGENT_TURN_TOOL_CHARS` | `24000` | 单轮工具输出合计上限，单位字符 |
| `AGENT_PRICE_IN` | `2.0` | 输入价格，元每百万 token，用于花费估算 |
| `AGENT_PRICE_OUT` | `8.0` | 输出价格，元每百万 token，用于花费估算 |
| `AGENT_READ_CACHE` | `1` | 设为 `0` 关闭读取缓存 |
| `AGENT_SSRF_ALLOW` | `0` | 设为 `1` 允许 `fetch` 访问内网地址 |
| `AGENT_COLOR` | 自动 | 设为 `1` 即使输出被重定向也保留颜色；非终端默认无色 |
| `AGENT_GLYPHS` | `auto` | `ascii` 强制纯文本界面；`unicode` 强制鲸鱼横幅和 Unicode 制表符；`auto` 按终端自动选择 |
| `AGENT_ENCODING` | UTF-8 输出 | 当输出被旧式管道/重定向接收时可设成 `gbk` 等编码；设置后同时用于标准输入、输出、错误 |
| `AGENT_NO_PAUSE` | `0` | Windows 下设为 `1` 禁止退出前“按回车退出” |
| `AGENT_WEB_HOST` | `127.0.0.1` | Web 监听地址；改成 `0.0.0.0` 时必须使用带令牌的完整地址 |
| `AGENT_WEB_PORT` | `2000` | Web 监听端口（被占用时自动加一顺延） |
| `AGENT_WEB_HOME` | 程序目录 `.agent_user/web` | Web 会话数据库目录 |
| `AGENT_WEB_TOKEN` | 每次启动随机生成 | Web 访问令牌；也可以用 `--token` 固定 |
| `AGENT_WEB_NO_OPEN` | `0` | 设为 `1` 时启动 Web 不自动打开浏览器 |
| `NO_COLOR` | 未设置 | 设置后一律关闭彩色输出 |

数值环境变量写错时会回退默认值，不会在启动阶段直接崩溃。

### 内置命令

自然语言和斜杠命令都能用；短句会被直接识别，长句交给模型。

| 说法 | 作用 |
| --- | --- |
| `退出` `再见` `/exit` | 退出程序 |
| `停止` `别做了` `/stop` | 停止当前任务 |
| `帮助` `能做什么` `/help` | 显示帮助 |
| `我在哪` `当前目录` `/cwd` | 显示工作目录与项目记忆位置 |
| `切到 ../other` `/cd ../other` | 切换工作目录，同时切换项目记忆与配置 |
| `撤销` `/undo` | 回滚最近一次文件备份 |
| `花了多少` `/cost` | 显示调用次数、输入输出量与累计花费 |
| `重置` `/reset` | 清空当前会话，记忆不受影响 |
| `导出记忆` `/export [md\|json] [project\|user]` | 把项目与用户两层记忆及摘要写到工作目录 |
| `余额` `还有多少钱` `/balance` | 查询账户余额 |
| `换模型到 deepseek-chat` `/model deepseek-chat` | 切换模型并写入 `.agent/config.json` |
| `/md <文本>` | 把文本当 Markdown 渲染到终端 |
| `/file 路径` | 把文件当 Markdown 渲染查看（凭据文件拒绝） |

## Web 工作台

`python3 agent.py` 默认就是启动 Web 工作台（Windows 把 `python3` 换成 `py -3` 或 `python`）：

```sh
python3 agent.py
# 或指定端口、不自动打开浏览器
python3 agent.py --port 9000 --no-open
```

启动后终端会打印本机地址（默认 `http://127.0.0.1:2000/`；端口被占用会自动顺延到下一个空闲端口并打印实际地址），并自动尝试打开默认浏览器。Web 和终端读取同一份 `key.txt` / `DEEPSEEK_API_KEY`，共享同一套工具、项目记忆、技能、子代理、备份与撤销记录。Web 会话另有独立的 SQLite 数据库，默认在程序目录 `.agent_user/web/agent_web.sqlite3`。

### 界面功能

- **左侧会话栏**：新建会话（选择工作目录、模型、权限）、会话搜索、重命名、删除；运行中的会话有绿色状态点
- **对话区**：SSE 流式输出；Markdown 标题、列表、引用、表格、链接、代码块与复制按钮；工具调用显示为可展开卡片，参数和完整结果都能查看
- **审批卡片**：危险 shell 命令、删除操作、工作区外写入、工作区外命令会暂停任务，在对话里显示命令、原因和参数，选择“允许一次”或“拒绝”后才继续
- **工作区文件**：右侧抽屉浏览当前会话目录，支持返回上级、Markdown 渲染预览、代码/文本预览、常见图片预览；`.env`、`key.txt` 等凭据文件被隐藏并拒绝预览
- **后台任务**：查看 agent 启动的 shell 后台任务、输出、PID、运行时间，并可结束任务树
- **设置**：默认模型、默认权限、默认工作目录、最大轮数、最大 token、温度、命令超时，以及 API Key 设置（写入 `key.txt`，已配置的 Key 不会回显）
- **会话级选择**：顶部模型与权限选择器只作用于当前会话，运行时锁定；默认值在“设置”中修改
- **主题与手机**：深色/浅色切换并记住偏好；宽度小于 860px 时侧栏变为抽屉，小于 580px 时占满屏宽
- **快捷键**：`Ctrl/⌘ + K` 搜索会话，`Enter` 发送，`Shift + Enter` 换行，`Esc` 关闭弹窗/抽屉/侧栏

### 权限与任务队列

| 模式 | 文件读取/搜索/网络 | 写入、删除、shell | 使用场景 |
| --- | --- | --- | --- |
| `read-only` 只读分析 | 允许 | 全部拒绝 | 只想让模型阅读、调查、给方案 |
| `workspace-write` 工作区可写（默认） | 允许 | 工作区内允许；删除与工作区外路径弹审批 | 日常编程；最安全的默认选择 |
| `full-access` 完全访问 | 允许 | 文件路径不再弹审批；危险 shell 命令仍会确认 | 信任的本地项目与高级操作 |

后台任务使用一个串行队列：可以在多个会话里排队，但同一时刻只执行一个任务。这避免了当前单进程 agent 的全局工作目录、模型和网络状态互相踩踏；不是多任务并行执行。运行中的任务可以点击发送按钮右侧的停止方块，停止信号在当前模型/工具步骤结束后生效。

### 访问安全

- 默认只监听 `127.0.0.1`，不会暴露到局域网
- API 与 SSE 都校验随机访问令牌；本机页面会自动注入，不把令牌放在可见 URL 中
- 如果显式使用 `--host 0.0.0.0`，根页面不会无令牌开放；必须使用启动时打印的带 `?token=…` 的完整地址
- 响应带 CSP、`X-Frame-Options: DENY`、`nosniff`、`no-referrer`；接口默认不返回跨域头
- 写操作要求 `Content-Type: application/json` 与令牌；文件接口只允许会话工作目录内的路径，并做真实路径与凭据检查
- 它面向本机单用户；令牌不是多用户账号系统，公开部署前应放在反向代理和 TLS 后面

## 自主工作能力

### 项目指令 `AGENTS.md`

每次启动或切换工作目录后，会读取：

- 用户级：程序目录 `.agent_user/AGENTS.md`
- 项目级：从当前工作目录逐级向上直到磁盘根，找到的所有 `AGENTS.md`（上级的在前，当前目录的优先级更高）

指令总长度截到 12000 字符，会进入系统提示词。任何一层指令文件发生变化，系统提示词缓存自动失效，不需要重启。

```markdown
# AGENTS.md

- 修改后运行 `python -m unittest`
- 不要改动 `vendor/` 目录
- 提交信息使用中文
```

这是你主动提供的项目规则，模型会按它工作；不要把不可信来源的内容放进这里。

### 技能

技能是放在固定目录里的 `SKILL.md`，启动时只把名称和简介放进系统提示词，模型判断相关后再调用 `skill` 工具读取全文，避免一次性塞满上下文。

```text
<工作目录>/.agent/skills/<名称>/SKILL.md     项目技能
<程序目录>/.agent_user/skills/<名称>/SKILL.md 用户技能
```

同名时项目技能覆盖用户技能。文件格式：

```markdown
---
name: release-check
description: 发布前检查版本号、测试与变更日志
---

# 发布检查

1. 运行 `python3 test_agent.py`
2. 核对 `agent.py` 中的 `AGENT_VERSION` 与 README
3. 总结尚未验证的事项
```

技能正文可以引用同目录下的资源；加载时工具会返回技能的基础目录。项目没有内置技能，全部由你按需要添加。

### 只读子代理 `subagent`

当一项调查很独立、输出会很长时，主代理可以把任务交给隔离子代理：

- 独立的消息上下文，只有任务完成后的报告回到主会话
- 只能使用 `read` `list` `tree` `glob` `grep` `file_diff` `fetch` `now` `skill`
- 不能写文件、删除、执行 shell、修改记忆/任务，也不能继续派生子代理
- `max_rounds` 默认取 `AGENT_SUBAGENT_ROUNDS`，限制在 1–16
- 子代理消耗的 token 计入本次任务总用量
- 当前为同步调用：主代理等待报告，不会并行运行多个子代理

### 后台任务

前台 shell 有超时，不适合开发服务器、文件监听或长测试。让模型使用 `shell` 的 `background: true`，或者在交互中明确要求把某条命令放后台。模型可以调用：

| 工具 | 作用 |
| --- | --- |
| `shell` + `background=true` | 启动后台命令，返回 `bg-N` 作业编号和进程号 |
| `job_output(job_id, wait, tail)` | 查看状态和最近输出；`wait` 最多等 30 秒，`tail` 最多 8000 字符 |
| `job_list` | 列出当前进程里的后台作业 |
| `job_kill(job_id)` | 结束作业及其子进程树 |

后台输出保留最近约 24000 字符。作业只存在于当前 agent 进程，agent 退出时会自动结束，不跨重启保留。Unix 用独立进程组结束整棵树，Windows 用 `taskkill /T`。

## 工具能力

模型可以调用下列工具，每个工具都返回结构化结果，异常统一转成可读错误，不会中断会话。

| 分类 | 工具 |
| --- | --- |
| 读取 | `read` `list` `tree` `glob` `grep` `file_diff` |
| 写入 | `write` `append` `patch` `edit_lines` `edit` `apply_patch` `mkdir` `move` `delete` |
| 执行 | `shell` `job_output` `job_list` `job_kill` `now` |
| 网络 | `fetch`（带 SSRF 防护，超时与体积受限） |
| 呈现 | `render`（Markdown 转成终端彩色文本，可写文件） |
| 记忆 | `remember` `recall` `forget` `memory_list` `summary` |
| 任务 | `task_add` `task_list` `task_update` |
| 扩展 | `skill` `subagent` |

说明：

- `read` 支持 `offset`、`limit`、`force`；文件未变动时返回缓存提示，避免重复读入
- `patch` 要求待替换片段唯一命中；`apply_patch` 严格校验 unified diff 的上下文与行数
- `write` 是整文件覆盖；局部修改优先用 `patch`/`edit`/`apply_patch`
- `grep` 的 `glob` 支持 `*.py`、`**/*.py` 之类的通配；`fetch` 的 `max` 控制返回文本长度
- 模型给出不合法的工具 JSON 参数时不会执行该工具，而是把错误回传给模型让它重试
- 模型回复达到内置的 4096 token 上限被截断时会明确报错，不会把半截内容当成功结果（该上限不可配置）

## 文件写入与跨平台行为

- `write`、`patch`、`edit`、`edit_lines`、`apply_patch`、`append`、`render(to_file)`、`delete` 在修改前自动备份
- `patch`/`edit`/`edit_lines`/`apply_patch`/`append` 会识别并保留原文件的换行风格（LF、CRLF、CR）和 UTF-8 BOM
- 全量 `write` 按给定内容原样写入；不会因为运行在 Windows 上就偷偷把 LF 换成 CRLF
- 原子写使用目标目录内的唯一临时文件，写完 `fsync` 后替换；失败会清理临时文件，不会留下半截目标
- 替换已有文件时保留其权限位（例如脚本的可执行位）
- `mkdir`、`move` 不进入撤销栈；`move` 可以直接再用一次 `move` 移回
- Windows 优先使用 `pwsh`（PowerShell 7），没有则用系统 `powershell`；Linux/Termux 使用 `sh`，Termux 优先 `$PREFIX/bin/sh`
- 所有平台都强制子进程使用 UTF-8 输出；重定向日志默认是纯文本

## 终端乱码与编码兼容

程序会根据终端能力自动选择界面，不需要手动改代码：

- **普通控制台/管道/日志**：默认使用安全界面。横幅只有 ASCII 分隔线和正常中文；输入提示是 `agent [目录]` 加 `> `；代码块用 `+ - |` 画边框；不再输出盲文鲸鱼、`✦`、`⏱`、`╭─`、`❯` 等依赖特殊字体的装饰字符。
- **现代终端**：Windows Terminal（有 `WT_SESSION`）、VS Code / WezTerm / ConEmu 等，以及 Linux、macOS、Termux 的 UTF-8 终端，继续显示完整鲸鱼横幅、彩色 Markdown 和精细的计时行。
- **手动覆盖**：`AGENT_GLYPHS=ascii` 强制安全界面；`AGENT_GLYPHS=unicode` 强制完整界面（即使输出被重定向）。
- **自动降级条件**：非 TTY、输出编码不是 UTF-8、`TERM` 为 `dumb` / `linux`、或旧式 Windows 控制台没有现代终端标记。`TERM=xterm*` 的 Windows 终端（如 Git Bash / mintty）按现代终端处理。

Windows 上还有两处专门处理：

- 交互式控制台启动时把控制台代码页临时切到 UTF-8（65001），退出时恢复原值；这避免父终端按 GBK 解码 UTF-8 输出造成乱码。
- 通过 Windows API 确认 `SetConsoleMode` 真正开启了 VT 处理。旧控制台若设置失败，不再强行输出 ANSI 颜色，而且 `_status_draw` / `_status_clear` 不会写出 `ESC[K` 这类在旧控制台里显示成乱码的擦行控制序列。

PowerShell 5.1 里把输出重定向到文件或管道时，PowerShell 可能仍按 GBK 解释子进程字节。这时可以显式指定与接收端一致的编码：

```powershell
$env:AGENT_ENCODING = "gbk"
py -3 agent.py "检查这个项目" > result.log
```

不设置 `AGENT_ENCODING` 时，输出默认 UTF-8；标准输入在重定向下保留解释器原本的编码，避免管道里的中文被误当成 UTF-8 解码。如果仍然看到乱码，先试 `$env:AGENT_GLYPHS="ascii"`；若只在重定向文件里乱码，再检查 `AGENT_ENCODING` 与读取该文件工具的编码是否一致。

## 安全性与平台细节

- 凭据文件对读取、写入、追加、补丁、diff、grep、删除、渲染与 shell 命令一致拒绝
- 默认拒绝的名称包括 `key.txt`、`.env`、`.env.local` 等 `.env.*`、`id_rsa`、`id_ed25519`、`id_ecdsa`、`id_dsa`、`.netrc`、`.npmrc`、`.pypirc`、`.git-credentials`、`credentials.json`、`secrets.json`
- `.env.example`、`.env.sample`、`.env.template`、`.env.dist`、`.env.defaults` 作为示例文件放行
- 文件工具同时检查请求路径、符号链接解析后的真实路径以及硬链接；shell 里出现同名凭据文件也会拒绝
- 子进程环境变量中的 API Key 会被剔除，`printenv` / `env` 拿不到
- 危险命令拦截：整盘/家目录删除、格式化、关机重启、下载后直接执行、`dd` 写设备、fork 炸弹、强制推送、`git clean -f`、PowerShell 的 `Remove-Item -Recurse`、`Stop-Computer`、`Format-Volume`、`Invoke-Expression` 等
- 按段结构化判定命令：管道、命令替换和换行会切开逐段检查；`xargs rm`、`find -delete`、`find -exec rm`、越出工作目录的递归删除和 `chmod -R 777` 先拦后问
- 交互终端里，危险命令会显示命令、目的和原因，输入 `y` 才执行；非交互模式直接拒绝，不会静默执行
- `fetch` 解析 DNS 后逐个 IP 判断回环、内网、链路本地、保留与多播地址，重定向走同一套检查；`AGENT_SSRF_ALLOW=1` 才会放开内网
- JSON 与文本写入都是原子写；配置文件损坏时先改名 `.corrupt` 留证
- 历史记录会在超过 8MB 时轮转为 `.1`；备份最多保留 300 份

## 记忆与工作目录

工作目录下有 `.agent/`，程序目录下有 `.agent_user/`，两者用途不同。

```text
<工作目录>/.agent/
├── memory.json      项目记忆条目
├── summary.md       项目概括
├── tasks.json       任务清单
├── skills/          可选：项目技能
├── sessions/        会话快照（含工具调用轨迹）
├── history.jsonl    输入与回复历史，超过 8MB 自动轮转
├── backups/         文件备份与索引
├── config.json      运行期配置
└── agent.pid        进程号

<程序目录>/.agent_user/
├── AGENTS.md        可选：跨项目用户指令
├── skills/          可选：用户技能
├── memory.json      用户记忆条目
└── summary.md       用户画像与长期偏好
```

- 项目记忆和项目技能跟着工作目录走，`切到 <目录>` 后换一整套
- 用户记忆、用户技能和用户指令跟着程序走，跨项目生效
- 系统提示词在记忆、指令或技能文件变化时自动失效重算，不需要重启

## 上下文与成本控制

- 会话按用户轮次切分，超过 12 轮自动丢弃最旧的工具往返，只保留用户消息与助手结论
- 早期轮次的工具结果截断到 180 字符，工具参数同步瘦身
- 超过字符预算 `AGENT_CTX_BUDGET` 时依次：对半压缩旧工具结果 → 从整轮边界丢弃最旧轮次 → 继续压缩最近的大文本；不会拆散工具调用与它的结果
- 同一轮内重复调用同参数工具达到 3 次会收到提醒，避免死循环
- 工具调用轮数用完时不硬停，会让模型基于已看到的内容给出结论和下一步
- 每次任务结束打印耗时、输入输出 token 与花费估算，价格可用环境变量改写
- 子代理消耗的 token 计入同一个用量统计

## 会话持久化

- 交互式主会话成功后，把消息（包括助手的工具调用和工具结果）原子写入 `.agent/sessions/main.json`
- 启动时自动恢复主会话；旧版只含用户/助手纯文本的快照也能兼容加载
- 加载和保存时都会校验工具调用配对：缺少结果的调用整组丢弃，悬空工具结果忽略，重复或缺失的调用 ID 会修复
- 最多存最近 120 条消息、约 32 万字符；只从整轮边界截断，工具输出单条最多保存 4000 字符
- `重置` / `/reset` 清空当前会话与磁盘快照；已落盘文件改动和记忆不受影响
- 一次性命令行任务不写入主会话快照

## 备份与撤销

- 修改前把原文件复制到 `.agent/backups/`，索引记在 `index.json`
- `append` 现在也会先备份，撤销后回到追加之前；`write`/`patch`/`edit` 同理
- 删除目录前整体备份，可完整还原
- 执行 `撤销` 或 `/undo` 时回滚最近一次备份并删除索引条目；连续执行可逐步回退
- 历史保存 300 份，超出时淘汰最旧的

## 自检

仓库带两组不联网的离线测试，通常几秒跑完：

```sh
python3 test_agent.py
# Windows
python -B test_agent.py
python3 test_web.py
# Windows
python -B test_web.py
```

覆盖：危险命令拦截与放行、SSRF 拒绝清单、意图解析、凭据文件名与工具级拒绝、CRLF/BOM 保留、原子写与撤销、坏 JSON 保留、临时目录判定、项目指令与技能发现、子代理只读限制与隔离、非法工具参数和截断处理、后台作业启动/输出/结束、完整会话恢复与上下文预算、流式与非流式接口解析、配置回退、无 Key 时的命令行退出、终端能力检测、纯文本降级界面与 GBK 可编码性、ANSI 关闭时的状态行。

Web 测试通过真实本机 HTTP 服务、SSE 流和脚本化模型，覆盖令牌认证、会话 CRUD、流式/工具事件、只读拦截、危险命令审批拒绝、文件路径越界与凭据保护、设置校验。

当前结果：`test_agent.py` 54 项、`test_web.py` 7 项，共 **61 项**，Termux (Android / Python 3.14) 实跑通过；个别符号链接相关用例在无权限环境下自动跳过。

## 目录结构

```text
.
├── agent.py         主程序，单文件，零第三方依赖
├── test_agent.py    离线自检（仅标准库）
├── web.py           本地 Web 服务、多会话存储、任务队列、权限守卫
├── web_ui.html      无外部依赖的 Web 工作台前端
├── test_web.py      Web HTTP/SSE 集成自检
├── key.txt          可选 API Key（POSIX 权限 600，建议优先环境变量）
├── README.md
├── .agent/          运行后生成：项目记忆、技能、会话、备份
└── .agent_user/     运行后生成：用户记忆、指令、技能
```

## 已知限制

- 需要联网，模型能力取决于所选模型与网关的兼容性
- 静态命令检查挡不住刻意构造的间接写法（例如把路径编码后再读取、通配符或脚本内部再执行）；重要操作仍应人工确认
- 凭据保护按路径和名称，不扫描普通文件内容里是否藏有密钥；不要把密钥写进普通文件
- `fetch` 的 DNS 校验与真实连接之间理论上存在重绑定窗口；高安全场景请关闭网络工具
- 余额查询固定指向 `api.deepseek.com`，更换 `DEEPSEEK_API_URL` 后余额信息可能不准
- 不支持多模态输入，只处理文本
- 子代理是同步、只读、单层的，不支持并行派发、子代理内写文件或继续嵌套
- Web 任务全局串行排队，不支持同一进程同时跑多个模型任务；需要并行请启动多个独立实例
- Web 是本地单用户工作台，没有账户体系、多租户或审计日志；不要直接暴露到公网
- 后台作业只存在于当前进程，agent 退出即结束；不支持跨进程接管
- Windows 上 `key.txt` 的 NTFS 权限不会自动收紧，建议用环境变量
- `AGENTS.md` 与技能内容会被当作工作指令，请只放自己信任的内容

## 参与

欢迎提 issue 和 pull request。改动 `agent.py` 后请先跑 `python3 test_agent.py`，并在描述里说明改了哪部分、在哪个平台怎么验证的。
