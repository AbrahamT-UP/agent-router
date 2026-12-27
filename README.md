# agent router

面向国内所有人（懂不懂代码都能用）的免费开源多 AI 干活工作台：Windows 优先、全中文、默认接国内模型。

> 状态：开发中（已做到 T13 供应商管理）。功能按 `~/.hermes/plans/agent_router_任务与计划.md` 22 项推进。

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
│   ├── clis.py          CLI 注册表、检测 Node/CLI、显式安装（T12）
│   ├── providers.py     供应商预设、密钥单独存放、测连接（T13）
│   ├── web.py           网页界面服务（标准库 ThreadingHTTPServer，T5）
│   ├── web/             公开版界面：index.html / style.css / app.js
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
python3 -m agent_router ui                   # 前台启动网页界面（默认 server.host/server.port）
python3 -m agent_router ui --port 9001       # 临时指定端口
python3 -m agent_router status               # 看是否在运行和实际端口
python3 -m agent_router stop                 # 优雅停止（SIGTERM 清理子进程）
python3 -m agent_router install              # 安装开机自启（加 --dry-run 只看位置）
python3 -m agent_router uninstall            # 卸载开机自启

python3 -m agent_router cli list             # 内置 CLI 清单（有没有/版本/装法）
python3 -m agent_router cli check            # 检测 Node 和四个 CLI，给中文提示
python3 -m agent_router cli install node     # 显式安装 Node（Windows winget / macOS brew）
python3 -m agent_router cli install claude   # 显式安装某个 CLI（npm install -g）

python3 -m agent_router provider list        # 看内置供应商预设、Key 打码、当前默认
python3 -m agent_router provider add kimi    # 添加一个供应商预设
python3 -m agent_router provider set-key kimi  # 填 API Key（输入不回显）
python3 -m agent_router provider use kimi    # 切换默认供应商（可再跟一个模型名）
python3 -m agent_router provider test kimi   # 测连接（10 秒超时，中文结果）
```

`cli list/check` 只做检测，不会自动安装；装 Node/CLI 只在你手动执行 `cli install`（或以后界面上的按钮）时才会跑，输出写进中文日志。CLI 注册表字段可以在数据目录的 `clis.json` 里覆盖。

供应商预设包括 DeepSeek、Kimi、通义千问（DashScope）、智谱 GLM、硅基流动、火山方舟（豆包）、MiniMax、OpenAI、Anthropic、腾讯混元。API Key 单独存在数据目录的 `keys.json`（POSIX 权限 0600，与 `config.json` 分开），日志和命令行只显示前 4 后 4 打码；加密接口已预留（标准库没有 AES，后续接系统钥匙串或 AES-GCM）。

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
