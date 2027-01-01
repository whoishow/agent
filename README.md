# DeepSeek Agent

一个能直接在你电脑上干活的 AI 编程助手，有网页界面也有终端界面

你告诉它要做什么，它就会自己读文件、搜代码、改代码、跑命令、跑测试，然后根据结果继续改

只用 Python 自带的功能，不用安装任何第三方库，下载下来就能跑，Windows、Linux、macOS、手机 Termux 都行

## 它是什么

- 一个文件就是主程序 `agent.py`，网页界面是 `web.py` 加 `web_ui.html`
- 默认打开网页工作台，也可以选终端交互模式
- 能读写你当前目录里的文件，动手前会自动备份，可以撤销
- 危险命令会先拦下来问你，三种权限模式自己选
- 会话、记忆、任务都能存下来，关掉再开还在

## 需要什么

- Python 3.9 或更新版本，开发环境是 3.13
- 能上网访问 `https://api.deepseek.com`，或者你自己的兼容接口
- 网页界面用较新的浏览器，Chrome、Edge、Firefox、Safari 都可以
- 不加载任何外部字体、CDN，断网只用模型接口

## 下载

```sh
git clone https://github.com/whoishow/agent.git
cd agent
```

没有别的步骤，不用建虚拟环境

运行后会在当前工作目录生成 `.agent/`，在程序目录生成 `.agent_user/`，都是存记忆和会话用的

## 填 API Key

两种方式，任选一种

方式一，用环境变量

```sh
export DEEPSEEK_API_KEY=sk-xxxxxxxx     # Linux / macOS / Termux
python3 agent.py
```

```powershell
$env:DEEPSEEK_API_KEY = "sk-xxxxxxxx"   # Windows PowerShell
py -3 agent.py
```

```bat
set DEEPSEEK_API_KEY=sk-xxxxxxxx       # Windows CMD
py -3 agent.py
```

方式二，写进程序目录的 `key.txt`

```sh
printf 'sk-xxxxxxxx' > key.txt
chmod 600 key.txt
```

Windows 上建议用环境变量，如果一定要写文件，请放到只有自己能访问的目录

两处都没有填的话，交互启动时会自动打开浏览器让你粘贴

## 怎么用

```sh
python3 agent.py                                # 打开网页工作台，默认就是这个
python3 agent.py --cli                          # 终端交互模式
python3 agent.py "看看这个目录的代码有什么问题"      # 一次性跑完就退出
```

Windows 上把 `python3` 换成 `py -3` 或 `python`

手机 Termux 第一次用：

```sh
pkg install python
termux-setup-storage    # 只有要访问手机共享存储时才需要
python3 agent.py
```

运行中按 `Ctrl+C` 停止当前任务，闲着的时候按 `Ctrl+C` 退出

退出码：0 成功，1 失败，130 是用户中断

## 网页工作台

`python3 agent.py` 启动后，终端会打印地址，默认是 `http://127.0.0.1:2000/`，端口被占用会自动换下一个，同时自动打开浏览器

能做的事：

- 左边是会话列表，可以新建、搜索、改名、删除，新建时选工作目录、模型和权限
- 对话区边生成边显示，代码块、表格、工具调用都能展开看细节
- 危险操作会在对话里弹卡片，点允许或者拒绝才继续
- 右边能浏览当前项目的文件，图片和 Markdown 可以预览，`.env`、`key.txt` 这类密钥文件会被藏起来
- 能看后台任务、结束任务
- 设置里改默认模型、默认权限、默认目录、温度、命令超时，还能填 API Key
- 深色浅色主题切换，手机上会自动变成抽屉式布局
- 快捷键：`Ctrl/⌘ + K` 搜会话，`Enter` 发送，`Shift + Enter` 换行，`Esc` 关弹窗

同一个时间只跑一个任务，可以排队，排队不会丢

## 三种权限

| 模式 | 读取搜索 | 写入、删除、跑命令 | 适合谁 |
| --- | --- | --- | --- |
| `read-only` 只读 | 允许 | 全部拒绝 | 只想让它看看、出方案 |
| `workspace-write` 工作区可写 | 允许 | 工作目录内允许，删除和目录外操作要你确认 | 想稳一点的日常使用 |
| `full-access` 完全访问（默认） | 允许 | 全部直接执行，不再确认 | 信任的项目、自己的本机 |

网页里顶部可以给当前会话单独换权限，默认值在设置里改

## 安全

- 默认只监听本机 `127.0.0.1`，局域网里别的设备访问不到
- 接口都要访问令牌，每次启动随机生成，本机页面自动带上
- 如果手动开了 `--host 0.0.0.0`，必须用启动时打印的带 `?token=…` 的完整地址
- 密钥类文件对读写、搜索、删除、shell 命令一律拒绝，包括 `key.txt`、`.env`、`id_rsa`、`.git-credentials` 等
- 跑命令时子进程拿不到 API Key，`env` 也看不到
- 危险命令会拦截：删整盘删家目录、格式化、关机、下载后直接执行、`dd` 写设备、`git push --force` 等
- 交互时会告诉你这条命令干什么、为什么被拦，输 `y` 才执行
- 它是给本机一个人用的工具，没有多用户账号系统，别直接暴露到公网

## 平时可能会用的话

中文自然语言或者斜杠命令都行

| 你说 | 它做什么 |
| --- | --- |
| `退出` `/exit` | 退出 |
| `停止` `/stop` | 停下当前任务 |
| `帮助` `/help` | 看帮助 |
| `当前目录` `/cwd` | 看现在在哪个目录 |
| `切到 ../other` `/cd ../other` | 换工作目录 |
| `撤销` `/undo` | 撤销上一次文件修改 |
| `花了多少` `/cost` | 看调用次数和花了多少钱 |
| `重置` `/reset` | 清空当前对话，记忆还在 |
| `余额` `/balance` | 查账户余额 |
| `/model deepseek-chat` | 换模型 |
| `/file 路径` | 用 Markdown 渲染看文件 |

## 常用设置

这些都是环境变量，写错会用默认值，不会崩

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | API Key，优先于 `key.txt` |
| `DEEPSEEK_MODEL` | `deepseek-flash` | 模型名 |
| `DEEPSEEK_API_URL` | DeepSeek 官方地址 | 换成自己的接口 |
| `DEEPSEEK_TIMEOUT` | `120` | 单次请求超时，秒 |
| `AGENT_CWD` | 启动目录 | 起始工作目录 |
| `AGENT_MAX_ROUNDS` | `24` | 一次任务最多几轮工具调用 |
| `AGENT_SHELL_TIMEOUT` | `120` | 命令超时，秒 |
| `AGENT_WEB_HOST` | `127.0.0.1` | 网页监听地址 |
| `AGENT_WEB_PORT` | `2000` | 网页监听端口 |
| `AGENT_WEB_NO_OPEN` | `0` | 设成 1 就不自动开浏览器 |
| `NO_COLOR` | 未设置 | 设了就关闭彩色输出 |

更多变量在 `agent.py` 开头能找到，都有注释

## 文件放哪

```text
你的项目/.agent/          项目自己的东西
├── memory.json          记住的项目约定
├── summary.md           项目概况
├── tasks.json           任务清单
├── skills/              项目技能
├── sessions/            会话记录
├── backups/             文件备份，撤销用
└── config.json          配置

程序目录/.agent_user/     跟着程序走，跨项目通用
├── AGENTS.md            你的个人规则
├── skills/              通用技能
├── memory.json          记住你的偏好
└── summary.md           你的长期偏好

程序目录/.agent_user/web/ 网页会话数据库
```

## 自检

仓库带两组离线测试，不联网，几秒跑完

```sh
python3 test_agent.py
python3 test_web.py
```

现在 `test_agent.py` 61 项、`test_web.py` 14 项，全部通过

## 目录结构

```text
agent.py          主程序，单文件，零第三方依赖
web.py            网页服务、会话存储、任务队列、权限检查
web_ui.html       网页界面，无外部依赖
test_agent.py     核心功能自检
test_web.py       网页接口自检
bdiff.py          改完代码看改动
gsave.py          改完代码提交一版
key.txt           可选，API Key，不会传到仓库
```

## 已知限制

- 要联网，效果取决于模型和自己的接口
- 命令检查是按规则拦的，绕弯的写法拦不住，重要操作还是自己看一眼
- 密钥保护是按文件名和路径判断的，别把密钥写进普通文件
- 只支持文字，不能看图
- 同一时间只跑一个任务，要并行就多开几个程序
- 后台命令只在程序运行期间存在，程序退出就没了
- Windows 上 `key.txt` 的权限不会自动收紧，建议用环境变量
- `AGENTS.md` 和技能内容会被当成指令，只放自己信任的内容

## 一起改

欢迎提 issue 和 pull request，改完先跑一遍测试
