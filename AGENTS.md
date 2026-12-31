# 工作约定 (agent2)

## 每次改完代码，必须列出改动
改完文件后立刻运行:

    python3 bdiff.py          # 或 python3 bdiff.py -n 2 / python3 bdiff.py agent.py

它拿 `.agent/backups/` 里最新的一份备份和当前文件对比，按 git 风格输出:
红=删除行、绿=新增行、蓝=hunk 头、每个文件带 `+x -y` 统计，最后一行是 `共 N 个文件 +x -y`。
回复里要把这份 diff（或至少每文件的 +x/-y 与关键红绿行）呈现给用户，不要只说"改好了"。
`--stat` 只看统计，`--list` 看最近 10 份备份，`NO_COLOR=1` 输出纯文本。
