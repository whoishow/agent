# DeepSeek Agent

一个单文件的终端 AI 编程助手，只有一个 `agent.py`，只用 Python 标准库，直接调用 DeepSeek 的流式接口，让模型在你自己的工作目录里读写文件、跑命令、查资料

设计的出发点是：不装框架、不装依赖、不改环境，扔进任意目录就能跑，Windows、Linux、macOS、Termux 都一样

## 特性

- 单文件、零依赖，仅用 Python 标准库，无需 pip install
- 流式输出，Markdown 与代码块在终端里直接渲染
- 完整的文件工具链：读、写、追加、替换、按行改、套用 unified diff、列目录、树形、glob、grep
- 所有写操作自动备份，支持一句话回滚
- 项目记忆与用户记忆分开存放，跨对话保留上下文
- 危险命令先拦后问，凭据文件对全部工具一致拒绝
- 上下文超预算时分级压缩：先压单轮工具结果，再压旧历史
- 嵌套任务清单，长任务可以拆解、跟踪、续做
- 后台查询余额，任务结束给出本次耗时与花费估算
- 适配 Termux，手机上可用

## 环境要求

- Python 3.9 及以上（开发环境为 3.14）
- 能访问 `https://api.deepseek.com`
- 终端支持 ANSI 颜色（Windows 需要 Windows 10 或更高的终端）

## 安装

```sh
git clone <仓库地址> deepseek-agent
cd deepseek-agent
```

没有其他步骤，也不需要虚拟环境

## 配置 API Key

两种方式任选其一

1 环境变量

```sh
export DEEPSEEK_API_KEY=sk-xxxxxxxx
```

2 程序目录下的 `key.txt`（权限 600，首次交互输入时也可以自动写入）

```sh
printf 'sk-xxxxxxxx' > key.txt
chmod 600 key.txt
```

优先级为环境变量高于 `key.txt`，文件权限过宽时启动会给一条警告

## 用法

交互模式

```sh
python3 agent.py
```

一次性任务，办完退出

```sh
python3 agent.py 帮我看看这个目录下的代码有什么问题
```

退出码：`0` 成功、`1` 失败或未执行、`130` 用户中断

任务进行中按 `Ctrl+C` 发停止信号，空闲时按 `Ctrl+C` 退出

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | API Key，优先于 `key.txt` |
| `DEEPSEEK_API_URL` | `https://api.deepseek.com/chat/completions` | 接口地址，可指向代理或自建网关 |
| `DEEPSEEK_MODEL` | `deepseek-flash` | 模型名 |
| `DEEPSEEK_TEMPERATURE` | `0.2` | 采样温度 |
| `DEEPSEEK_TIMEOUT` | `120` | 单次接口超时，单位秒 |
| `AGENT_CWD` | 启动目录 | 初始工作目录 |
| `AGENT_SHELL` | `1` | 设为 `0` 禁用 shell 工具 |
| `AGENT_SHELL_TIMEOUT` | `120` | 单条命令超时，单位秒 |
| `AGENT_CONFIRM` | `1` | 危险命令是否弹确认 |
| `AGENT_MAX_ROUNDS` | `24` | 单次任务最多工具调用轮数 |
| `AGENT_MAX_TOKENS` | `4096` | 单次回复的最大 token |
| `AGENT_CTX_BUDGET` | `90000` | 上下文预算，单位字符 |
| `AGENT_TURN_TOOL_CHARS` | `24000` | 单轮工具输出合计上限，单位字符 |
| `AGENT_PRICE_IN` | `2.0` | 输入价格，元每百万 token，用于花费估算 |
| `AGENT_PRICE_OUT` | `8.0` | 输出价格，元每百万 token，用于花费估算 |
| `AGENT_READ_CACHE` | `1` | 设为 `0` 关闭读取缓存 |
| `AGENT_SSRF_ALLOW` | `0` | 设为 `1` 允许 fetch 访问内网地址 |
| `NO_COLOR` | 未设置 | 设置后关闭彩色输出 |

### 内置命令

自然语言和斜杠命令都能用，短句会被直接识别，长句交给模型

| 说法 | 作用 |
| --- | --- |
| `退出` `再见` `/exit` | 退出程序 |
| `停止` `别做了` `/stop` | 停止当前任务 |
| `帮助` `能做什么` `/help` | 显示帮助 |
| `我在哪` `当前目录` `/cwd` | 显示工作目录与项目记忆位置 |
| `切到 ../other` `/cd ../other` | 切换工作目录，同时切换项目记忆 |
| `撤销` `/undo` | 回滚最近一次文件备份 |
| `花了多少` `/cost` | 显示调用次数、输入输出量与累计花费 |
| `重置` `/reset` | 清空当前会话，记忆不受影响 |
| `余额` `还有多少钱` `/balance` | 查询账户余额 |
| `换模型到 deepseek-chat` `/model deepseek-chat` | 切换模型并写入 `.agent/config.json` |
| `/md <文本>` | 把文本当 Markdown 渲染到终端 |
| `/file 路径` | 把文件当 Markdown 渲染查看 |

工作目录可以随时切换，用自然语言说一句就行，项目记忆会跟着换到新目录的 `.agent/`

## 工具能力

模型可以调用下列工具，每个工具都会返回结构化结果，异常统一转成可读错误，不会中断会话

| 分类 | 工具 |
| --- | --- |
| 读取 | `read` `list` `tree` `glob` `grep` `file_diff` |
| 写入 | `write` `append` `patch` `edit_lines` `apply_patch` `mkdir` `move` `delete` |
| 执行 | `shell` `now` |
| 网络 | `fetch`（带 SSRF 防护，超时与体积受限） |
| 呈现 | `render`（Markdown 转成终端彩色文本，可写文件） |
| 记忆 | `remember` `recall` `forget` `memory_list` `summary` |
| 任务 | `task_add` `task_list` `task_update` |

说明

- `read` 支持 offset、limit、force，文件未变动时返回缓存提示，避免重复读取
- `patch` 要求待替换片段唯一命中，`apply_patch` 会严格校验上下文行
- 每次写入前自动备份到 `.agent/backups/`，最多保留 300 份
- `shell` 按段解析命令，`rm`、`find` 删除、`xargs rm`、`chmod -R 777` 等按目标目录判定，超出工作目录和临时目录就拦下来先问一句

## 记忆与工作目录

工作目录下有 `.agent/`，程序目录下有 `.agent_user/`，两者用途不同

```
<工作目录>/.agent/
├── memory.json      项目记忆条目
├── summary.md       项目概括
├── tasks.json       任务清单
├── sessions/        会话快照
├── history.jsonl    输入与回复历史，超过 8MB 自动轮转
├── backups/         文件备份与索引
├── config.json      运行期配置
└── agent.pid        进程号

<程序目录>/.agent_user/
├── memory.json      用户记忆条目，跨项目生效
└── summary.md       用户画像与长期偏好
```

- 项目记忆跟着工作目录走，换目录就换一整套
- 用户记忆跟着程序走，适合记偏好、习惯、跨项目的约定
- 系统提示词会在记忆变化时自动失效重算，不需要重启

## 安全性

- 凭据文件（`key.txt` 等）对读写、删除、shell 一并拒绝，并会解析符号链接，防止 `ln -s` 绕过
- 子进程环境变量中的 API Key 在启动命令前被剔除，`printenv` 拿不到
- 危险命令拦截：整盘删除、格式化、关机、下载后直接执行、`dd` 写设备、fork 炸弹等
- 按段结构化判定命令，管道和命令替换会切开分别检查，`xargs rm`、`find -delete`、`chmod -R 777` 在越出工作目录时拦截
- 非交互模式遇到危险命令直接拒绝，不会静默执行
- `fetch` 会先解析 DNS，逐个 IP 判断是否属于内网、回环、链路本地，重定向走同一套检查
- 所有 JSON 与文本写入都是原子写，写入失败不会留下半截文件
- 配置文件损坏时先改名为 `.corrupt` 留证，不会被下一次写入清空

## 上下文与成本控制

- 会话按轮切分，超过 12 轮自动丢弃最旧的工具往返，只保留用户消息与助手结论
- 早期轮次的工具结果截断到 180 字符，工具参数同步瘦身
- 超出预算时对半压缩最旧的工具结果，再不够就丢整组
- 同一轮内重复调用同参数工具达到 3 次会收到提醒，避免死循环
- 任务结束后打印耗时、输入输出 token 与花费估算，价格可用环境变量改写

## 备份与撤销

- 写文件前先把原文件复制到 `.agent/backups/`，索引记在 `index.json`
- 删除目录前整体备份，可完整还原
- 执行 `撤销` 或 `/undo` 时回滚最近一次备份，并删除索引条目
- 历史保存 300 份，超出时淘汰最旧的

## 自检

仓库带一个不联网的纯函数测试，秒级跑完

```sh
python3 test_agent.py
```

覆盖：危险命令拦截与放行、SSRF 拒绝清单、意图解析、凭据路径与符号链接、损坏 JSON 的保留、临时目录判定

## 目录结构

```
.
├── agent.py         主程序，单文件
├── test_agent.py    纯函数自检
├── key.txt          API Key（可选，权限 600）
├── README.md
├── .agent/          项目记忆与运行期数据
└── .agent_user/     用户记忆，跨项目
```

## 已知限制

- 需要联网，模型能力取决于所选模型
- 静态的命令检查挡不住刻意构造的间接写法，例如把路径拆进 `$(echo ...)` 或做编码后再读取，敏感操作仍应人工确认
- `fetch` 的 DNS 校验与真实连接之间理论上存在重绑定窗口
- 余额查询固定指向 `api.deepseek.com`，更换 `DEEPSEEK_API_URL` 后余额信息可能不准
- 不支持多模态输入，只处理文本
- 会话快照只保留用户与助手的纯文本，工具调用细节不会跨进程恢复

## 参与

欢迎提 issue 和 pull request，改动 `agent.py` 后请先跑 `python3 test_agent.py`，并在描述里说明改了哪部分、怎么验证的

