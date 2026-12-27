# agent router

面向国内所有人（懂不懂代码都能用）的免费开源多 AI 干活工作台：Windows 优先、全中文、默认接国内模型。

> 状态：开发中（已做到 T4 起停与守护）。功能按 `~/.hermes/plans/agent_router_任务与计划.md` 22 项推进。

## 它是什么

把四样东西按国内环境筛选、融合成一套：

- 我们现在的工作台：三栏网页界面、实时步骤条、token 用量与耗时、供应商切换、只读/放开开关
- Orca：多智能体并行、任务独立工作区、一句话分派汇总、diff 批注、定时任务
- Caveman：省 token 引擎（发给模型前压缩工具输出，原文可回查）、「原始人腔」说话档位（正常 / 简明 / 极简 / 文言文）
- Graphify：代码地图（本地解析，AI 查图比满仓库翻文件快）

## 目录结构

```
agent-router/
├── src/agent_router/
│   ├── __init__.py      版本号
│   ├── __main__.py      命令行入口
│   ├── config.py        配置读写（默认值、补齐、校验）
│   ├── db.py            SQLite 数据层
│   ├── runner.py        跨平台起子进程（不走 shell、进程组）
│   ├── procs.py         子进程登记表（退出时统一清理）
│   ├── lifecycle.py     单实例锁、自动换端口、运行时状态、信号清理
│   ├── logs.py          中文日志（数据目录 logs/，按大小滚动）
│   ├── autostart.py     开机自启（macOS LaunchAgent / Windows 启动文件夹）
│   └── tray.py          托盘接口预留（T20 pywebview 壳实现）
├── tests/               unittest 测试
├── pyproject.toml       项目元数据（纯标准库，无第三方依赖）
├── LICENSE              MIT
└── README.md
```

## 环境

- Python 3.11 及以上（开发和测试用 3.13）
- 先不引第三方依赖，能不加就不加

## 现在能用什么

配置读写（其他功能还没做）：

```
python3 -m agent_router config path          # 配置文件在哪
python3 -m agent_router config get           # 看整份配置
python3 -m agent_router config get server.port
python3 -m agent_router config set server.port 9000   # 改一项，立即存盘

python3 -m agent_router start                # 前台启动（单实例；端口被占自动后移）
python3 -m agent_router status               # 看是否在运行和实际端口
python3 -m agent_router stop                 # 优雅停止（SIGTERM 清理子进程）
python3 -m agent_router install              # 安装开机自启（加 --dry-run 只看位置）
python3 -m agent_router uninstall            # 卸载开机自启
```

运行时的锁和状态在数据目录的 `runtime/` 下，中文日志在数据目录的 `logs/agent-router.log`（默认 5MB 滚动、保留 3 份）。

配置文件位置：

- Windows：`%APPDATA%\agent-router\config.json`
- macOS：`~/Library/Application Support/agent-router/config.json`
- Linux：`~/.config/agent-router/config.json`
- 设环境变量 `AGENT_ROUTER_HOME` 可以改到别的目录

## 跑测试

```
python3 -m unittest discover -s tests -v
```

## 许可证

MIT，见 `LICENSE`。
