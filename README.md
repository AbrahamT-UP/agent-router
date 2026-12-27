# agent router

面向国内所有人（懂不懂代码都能用）的免费开源多 AI 干活工作台：Windows 优先、全中文、默认接国内模型。

> 状态：开发中（T1 骨架阶段）。目前只有项目骨架和配置读写，功能按 `~/.hermes/plans/agent_router_任务与计划.md` 22 项推进。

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
│   └── config.py        配置读写（默认值、补齐、校验）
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
```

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
