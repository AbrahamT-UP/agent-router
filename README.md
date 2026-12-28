# agent router

**给国内所有人用的免费开源多 AI 干活工作台：Windows 双击就能用，全中文界面，默认接国内模型，数据都留在自己电脑上。**

不用懂命令行，也不用记一堆英文：装上、跟着首次向导点四步，就能把 Claude Code、Codex、OpenCode 这些命令行 AI 工具管起来，派任务、看步骤、审改动、做定时、转文件、改 PDF。

## 界面截图

界面截图（都是本机真跑截的）：

| 主界面 | 首次向导 |
| --- | --- |
| ![主界面：三栏工作台、会话列表、聊天区和任务面板](docs/images/main.png) | ![首次向导：四步把工作目录、工具和模型 Key 配好](docs/images/wizard.png) |

| 转换面板 | 引擎状态 |
| --- | --- |
| ![转换面板：拖进文件后选择转换格式或 PDF 编辑操作](docs/images/convert.png) | ![引擎状态：FFmpeg、LibreOffice、Pandoc、PyMuPDF 是否找到和安装命令](docs/images/engines.png) |

## 功能清单

下面都是 0.1.0 已经做进仓库、界面或命令里能用的功能：

1. **会话与消息**：新建、改名、删除、搜索会话；发消息、上传附件（单个最大 20MB，可拖文件到聊天区）；记录存在本机 SQLite。
2. **任务执行器**：把任务交给命令行 AI 工具（默认 Claude Code，另有 qwen / opencode / codex 登记和检测）；把过程翻译成中文步骤条，显示用时和 Token，支持停止、重试、超时（默认 30 分钟）。
3. **多任务并行**：最多同时跑 3 个任务（可配置），超出的排队；每个任务在独立工作副本里干活（git 仓库用 worktree，非 git 目录复制一份）；同一文件被多个任务改动时给出冲突提示；右侧「任务总览」能看全部任务。
4. **一句话自动拆任务（协调者）**：在输入框勾上「一句话自动拆任务」，把一句话拆成 2–3 个子任务并行跑再汇总；没配 Key 或网络不通时，自动退回本地规则拆分并说明。
5. **改动审查**：看每个任务改了哪些文件、增删多少行；点行号写批注，点「把批注发回给它」让原 CLI 继续改；还能生成并复制中文提交信息草稿。
6. **Git 集成**：连接 GitHub / Gitee / GitLab，浏览未关闭 / 已关闭 issue 并开成任务（可勾选先建 `ar-任务号` 分支）；给任务建远程分支、生成 PR 草稿、确认后创建 PR、查 CI；CI 失败可把摘要发回原 CLI 续跑。
7. **CLI 管理**：`cli list` / `cli check` 检测 Node.js 和 claude / qwen / opencode / codex 装没装、版本多少；只有你手动执行 `cli install` 才会安装。
8. **供应商管理**：内置 DeepSeek、Kimi、通义千问、智谱 GLM、硅基流动、火山方舟（豆包）、MiniMax、OpenAI、Anthropic、腾讯混元等预设；测连接；Key 单独存在本机 `keys.json`（POSIX 权限 600），界面和日志只显示打码。
9. **手机接入与通知**：同一局域网里用手机扫码或打开地址看任务进度、回话、停止任务（6 位配对码 5 分钟有效、一次作废）；任务完成、失败、需要人工确认或看起来卡住时，可发通知到企业微信 / 钉钉 / 飞书机器人或自定义 webhook。
10. **SSH 与云主机**：管理远程主机（密钥或密码认证，密码只存本机机密文件）、测连接、生成并执行初始化命令清单、在远程跑命令；远程任务用系统自带的 `ssh` / `tar` 传输工作副本。
11. **省 token 压缩**：发给模型前把测试输出、日志、JSON/CSV、长文本、diff 等按规则压短，界面显示「原始 → 压缩后、省多少」，随时点「看原文」回查；可全局开关，也可在单个任务上关闭。
12. **说话档位**：正常 / 简明 / 极简 / 文言文四档；代码块、命令行、文件路径、报错原文、数字原样保留。
13. **代码地图**：把项目的文件、函数、类、导入和调用关系画成可点、可搜、可缩放的图，带文件行号、调用方 / 被调用方和证据等级，另出中文 `report.md`；装了 tree-sitter 解析更准，没装自动用正则兜底。
14. **自动化**：定时任务（支持「每天 09:30」「每周一 08:00」「每 15 分钟」「每小时」「工作日 09:00」和 5 段 cron）、目录文件变动 / 任务完成 / 任务失败 / Webhook 触发、任务模板一键起任务、全局 / 项目智能体记忆文件。
15. **工作区**：文件树、多标签预览文本 / Markdown / 图片 / PDF；右键文件可打开「转换 / 压缩 / 拆页…」；只允许看当前会话项目目录、默认工作目录、用户目录和额外允许目录，越权会被拦住。
16. **内置浏览器与设计模式**：打开本地文件或网页；设计模式下点页面元素，抓 HTML 和关键计算样式，一键「复制给智能体」。
17. **分屏 / 快捷键 / 命令面板**：左右（窄屏上下）分屏并各自切页签；`Ctrl+K` 命令面板搜页签和动作；`? 快捷键` 看快捷键清单。
18. **语音输入**：输入框旁「语音」按钮；浏览器支持语音识别时直接识别，不支持时录音并交给本机 whisper.cpp 等离线转写工具。
19. **电脑操作安全阀**：任务里出现 `rm -rf`、`del /f /s /q`、`format`、`mkfs`、`dd if=`、`shutdown`、覆盖系统文件等高危写法时，任务停在「等待确认」，点「确认执行」才真跑；开关默认开启。
20. **安卓模拟器并排**：通过 adb 列出设备与模拟器、每秒刷新屏幕、点画面就是点手机，带返回键 / 主页键 / 最近任务。
21. **打包与首次向导**：PyInstaller 单文件 `agent-router.exe`，有 pywebview 就开桌面窗口、没有就用系统浏览器；四步向导（选目录、选工具、填 Key、开始用）；「关于」里可配置更新地址检查新版本。
22. **转换引擎检测**：检测 FFmpeg、LibreOffice、Pandoc、PyMuPDF（PDF 缺 PyMuPDF 时认 Ghostscript 兜底），显示版本、路径、中文提示和可复制的安装命令。
23. **万能格式转换**：图片、音频、视频、文档、表格、幻灯片、PDF 互转，最多 3 步中转，按文件类型自动选路线和质量预设；输出绝不覆盖已有文件（重名加 `_1`、`_2`）；支持命令行 `convert` / `watch` 和网页转换面板。
24. **PDF 编辑**：合并、拆分、删页、旋转、压缩、转图片、图片合成 PDF、加水印、加密、去密码、PDF 转 Word（装了 pdf2docx 生成真 docx，没装给文本版并提示）；文档 / 表格 / 幻灯片也能导出 PDF。
25. **拖拽转换**：把文件拖进工作台（聊天区以外）自动弹出转换面板；聊天区拖入则作为附件。
26. **本地守护**：单实例（重复双击不会开两个）、端口被占自动往后找、退出清理子进程、中文滚动日志、开机自启（命令行安装）、手机自适应布局。
27. **多智能体管理**：主界面左栏常驻「智能体」列表，列出本机已装的智能体（Claude Code、Hermes、Codex、OpenCode、Qwen Code…），每个有名字（可改）、状态（空闲 / 工作中 · 第 N 步 / 没装 CLI / 没配 Key）、供应商和模型；点「＋ 添加」检测本机已装的 CLI，没检测到的可按实际命令手动添加；每个智能体可单独选供应商、填模型、存一份自己的 Key。
28. **群聊（多人对话 · 大神模式）**：把多个智能体拉进一个会话；发消息时写 `@名字` 只派给那一个（改名后按新名字认，可同时 @ 多个，各自并行干活），不 @ 就是全员都回；每条回复带是谁说的、固定颜色头像、各自的工作过程和步骤；群里顶部有每个成员的状态条。
29. **看懂它（REA）**：丢进 Electron 应用目录、网页目录、APK 文件、http(s) 网址，或 exe / dll / ELF / Mach-O 原生可执行文件，纯静态（只读、不运行目标程序、不调模型）分析出中文报告：这是什么、有哪些页面 / IPC 通道 / 读写路径 / 联网地址；APK 会调用本机 jadx 反编译后列出包名、版本、权限、组件、第三方库、网址/IP、敏感动作和调用链；exe / dll / ELF / Mach-O 只读文件头、导入表/符号表和字符串做静态体检（不反编译），列出位数、架构、编译时间、子系统、.NET/签名/加壳特征、依赖库、导入导出函数、敏感动作、网址/IP/路径/命令行参数/注册表路径；Electron 能跟出「点哪个按钮 → 调用哪个函数 → 写哪个文件第几行」的调用链；每条结论标【证据】【推断】【未知】，都带文件行号或字节偏移出处，点开看原文。
30. **会话详细信息**：聊天窗口标题下一条信息条，显示对话轮数 / 条数 / 字数、Token 输入 / 输出 / 缓存、会话数量、调用工具明细（工具名 × 次数）、代码改动行数（新增 / 删除 / 文件数）；没数据的项目写「暂无」，不编数。

> 「看懂它」这一版支持 Electron 目录、网页目录、单个 js/html 文件、APK、网址，以及 exe / dll / ELF / Mach-O 静态体检（不反编译、不运行、不联网）。APK 分析需要本机装好 jadx。

## 三步安装

### 第 1 步：拿到程序

- **Windows（推荐）**：从项目发布页下载 `agent-router.exe`（单文件，不需要装 Python）。如果暂时没有发布包，可以按 `docs/开发者.md` 在 Windows 上自己打包。
- **macOS（源码运行）**：先装 Python 3.11 或更高版本（开发和测试用 3.13），然后在本仓库根目录执行：

  ```bash
  python3 -m pip install -e .
  python -m agent_router.launcher    # 自动找空闲端口并打开窗口或系统浏览器
  # 如果只想开网页界面，也可以：python -m agent_router ui
  ```

  说明：`python -m agent_router` 是命令行入口，后面要跟子命令（例如 `ui`、`status`、`stop`）；装好后也能直接用 `agent-router` 命令启动桌面启动器，效果和 `python -m agent_router.launcher` 一样。

### 第 2 步：启动

- **Windows**：双击 `agent-router.exe`。首次启动如果系统弹出「Windows 已保护你的电脑」，点「更多信息」→「仍要运行」；杀毒软件误报的处理见常见问题。
- **macOS**：运行上面的启动命令，或者装好后在终端执行 `agent-router`。

启动器会自动用本机端口（默认从 8765 开始找空闲端口，被占就往后移），不会把界面暴露给外网。

### 第 3 步：走完首次向导

第一次打开工作台会自动弹出「首次向导」，四步选好工作目录、干活工具、模型 Key，点「开始用」就进入工作台。

## 五步上手

1. **过首次向导（四步）**：选一个你平时放项目的文件夹 → 选一个已装好的命令行 AI 工具（或先选「稍后配置」）→ 选 DeepSeek / Kimi / 通义千问或自定义接口并填 Key → 点「开始用」。
2. **建会话**：在左栏点「＋ 新建」，想整理的话点会话上的「改名」，也能用输入框「搜索会话」找历史会话。
3. **派任务**：在中间输入框写清楚要干什么（可以「附件」或直接把文件拖进聊天区当附件），按 `Enter` 或点「发送」；一句话想拆成几个子任务并行跑，就勾上「一句话自动拆任务」。
4. **看结果**：右侧「任务面板」会显示当前状态、用时、Token、步骤条；跑完在「步骤条」和「改动」里看做了什么、改了哪些文件，行内批注能发回给它继续改；右侧「任务总览」能切到别的任务。
5. **拖文件转换**：把图片 / 音频 / 视频 / 文档 / PDF 拖进工作台（聊天区以外任意位置），会弹出「转换 / 压缩 / 拆页」面板，选操作和目标格式后点「开始转换」；也可以在「工作区」右键文件，或点顶部「转换」。

## 转换引擎说明

格式转换和 PDF 工具靠四个本机引擎，界面在「设置 → 转换引擎」和「转换」页签都会显示找没找到：

| 引擎 | 管什么 | 缺了会怎样 | Windows 一条安装命令 | macOS 一条安装命令 |
| --- | --- | --- | --- | --- |
| FFmpeg | 图片互转（含 HEIC/HEIF 输入）、音频互转、视频互转、视频转音频、视频抽帧 | 图片 / 音频 / 视频相关转换会失败，并提示缺 FFmpeg 和安装命令；其它功能不受影响 | `winget install --id Gyan.FFmpeg -e` | `brew install ffmpeg` |
| LibreOffice | Word / ODT / RTF / 文本 / HTML、Excel / ODS / CSV、PPTX / ODP 互转及导出 PDF（Windows 上走无界面的 `soffice.com`） | 表格、幻灯片和办公文档互转 / 导 PDF 会失败并提示缺 LibreOffice | `winget install --id TheDocumentFoundation.LibreOffice -e` | `brew install --cask libreoffice` |
| Pandoc | Markdown / Word / ODT / RTF / 文本 / HTML / LaTeX / EPUB 等文档互转，可配合参考模板生成 docx | Markdown ↔ Word 等文档互转可能走不通，会提示缺 Pandoc | `winget install --id JohnMacFarlane.Pandoc -e` | `brew install pandoc` |
| PyMuPDF（PDF 引擎） | PDF 编辑：合并、拆分、删页、旋转、压缩、转图片、图片合成 PDF、加水印、加密 / 去密码、PDF 转 Word；PDF 转 PNG 也优先用它 | 所有 PDF 编辑操作会停在中文提示「PDF 操作需要 PyMuPDF：pip install pymupdf」；PDF 转 PNG 若装了 Ghostscript 可兜底 | `pip install pymupdf` | `pip3 install pymupdf` |

补充说明：

- 装完引擎要**重启 agent router** 才会重新检测；转换页签也有「重新检测引擎」按钮。
- PyMuPDF 是 Python 库。源码版直接装进运行 agent router 的同一个 Python 环境（用了虚拟环境就装进虚拟环境）；exe 版需要在打包前把 `pymupdf` 装进打包环境才会带进去。PDF 转 Word 想生成真正的 `.docx`，还需要在同样环境里装 `pdf2docx`，没装会先给文本版并提示。
- 引擎找不到时，可以在启动前设置环境变量 `AGENT_ROUTER_FFMPEG`、`AGENT_ROUTER_SOFFICE`、`AGENT_ROUTER_PANDOC`、`AGENT_ROUTER_GS` 指定可执行文件或所在目录。
- 转换最多 3 步中转；比如 Markdown 转 PDF 会先经过 Word 再导出 PDF，所以同时需要 Pandoc 和 LibreOffice。

## 数据放在哪

所有配置、数据库、会话、日志、密钥都放在本机同一个数据目录里：

- **Windows**：`%LOCALAPPDATA%\agent-router`
- **macOS**：`~/Library/Application Support/agent-router`
- **Linux**：`~/.config/agent-router`
- 想改到别处：设置环境变量 `AGENT_ROUTER_HOME`。

目录里常见的东西：

| 文件 / 文件夹 | 是什么 |
| --- | --- |
| `config.json` | 配置（工作目录、端口、功能开关等） |
| `agent-router.db` | SQLite 数据库：会话、消息、任务、步骤、改动批注、自动化、通知记录、地图缓存等 |
| `keys.json` | 模型供应商 API Key（单独存，POSIX 权限 600，界面只显示打码） |
| `notification_webhooks.json` | 机器人 webhook 地址（含令牌，单独存，权限 600） |
| `git_tokens.json` / `remote_secrets.json` | Git 令牌、SSH 密码 / 密钥路径等机密 |
| `attachments/` | 聊天附件 |
| `logs/agent-router.log` | 中文日志（默认 5MB 滚动，保留 `.1`~`.3` 三份） |
| `workspaces/` | 任务工作副本（git worktree 或复制的目录） |
| `projects/` | 代码地图缓存、项目记忆文件等 |
| `memory.md` | 全局智能体记忆文件 |
| `shims/` | 省 token 压缩代理垫片脚本 |
| `runtime/`、`tmp/`、`launcher.lock` | 运行时状态、临时文件、启动器单实例锁 |

程序没有云端账号，也不把本机数据库同步到任何官方服务器；只有你主动使用需要联网的功能（模型接口、Git 平台、通知 webhook、远程主机、更新检查、命令行 AI 工具本身）时才会发网络请求。

## 常见问题（先看这 10 条）

1. **Windows 双击 exe 没反应或被杀毒软件拦了？** 先确认是不是 SmartScreen 拦截（「更多信息」→「仍要运行」）；再看 `%LOCALAPPDATA%\agent-router\logs\agent-router.log`。PyInstaller 打包的未签名 exe 偶尔会误报，可以添加信任，或按开发者文档自己打一份。
2. **端口被占怎么办？** 启动器会从 8765 自动往后找空闲端口并写回配置；用 `python -m agent_router ui` 时如果端口被占，可加 `--port 9001`，或执行 `python -m agent_router config set server.port 9001`。
3. **找不到命令行工具（CLI）？** 先在终端运行 `python -m agent_router cli check` 看有没有 Node.js 和 claude / qwen / opencode / codex；没装可执行 `python -m agent_router cli install node` 和 `python -m agent_router cli install claude`，装完重开终端和工作台。
4. **提示缺 FFmpeg / LibreOffice / Pandoc / PyMuPDF？** 到「设置 → 转换引擎」看缺哪个，直接点「复制命令」去装，装完重启 agent router；命令见上面的引擎表。
5. **Key 怎么填、安不安全？** 首次向导第 3 步选供应商后粘贴 API Key，点「测试连通」再下一步保存；Key 存在本机 `keys.json`，不写进 `config.json`，界面和日志只显示前 4 后 4 位打码。
6. **转换失败怎么办？** 先看界面给的失败原因是不是缺引擎、源文件格式不支持、PDF 需要密码或输出目录不可写；再看 `logs/agent-router.log`。记住转换结果不会覆盖原文件，重名会自动加 `_1`。
7. **哪些数据会上传？** 本机数据库、会话、日志、附件都不上传到任何 agent router 服务器；只会发给你自己配置的模型接口、Git 平台、通知 webhook、远程主机、更新地址，以及命令行 AI 工具自己配置的模型服务。
8. **能不能断网用？** 看文件、会话记录、文件转换、PDF 编辑、代码地图、本地浏览器、手机局域网入口都能离线用；让 AI 干活、协调者拆任务、检查更新、发通知、连 Git / 远程主机需要网络（或者你本地有离线模型）。
9. **怎么备份和恢复？** 退出 agent router 后，把整个数据目录复制到别处就是完整备份；恢复时把备份目录放回原位（或用 `AGENT_ROUTER_HOME` 指过去）。注意里面有机密文件，别随手发给别人。
10. **怎么卸载干净？** 先退出程序；如果装过开机自启，执行 `python -m agent_router uninstall`（或删除 macOS 的 LaunchAgent / Windows 启动文件夹里的 `agent-router.bat`）；再删掉程序本身和整个数据目录即可。

更多问题（30 多条，含手机连不上、通知收不到、远程主机、定时任务、卸载等）见 [`docs/常见问题.md`](docs/常见问题.md)。

详细到每个按钮怎么点的说明书见 [`docs/使用手册.md`](docs/使用手册.md)；想改代码、跑测试、打包见 [`docs/开发者.md`](docs/开发者.md)。

## 许可

MIT，全文见 [`LICENSE`](LICENSE)。Copyright (c) 2026 agent router contributors。

## 参与贡献

- 发现 bug、装不上、转换失败、界面看不懂，都欢迎提 issue，**中文写就行**，写清楚系统（Windows / macOS）、做了什么、看到什么提示。
- 想改代码、补文档、加格式或修界面，直接提 PR，**提交信息和说明中文即可**；先跑一遍 `python -m unittest discover -s tests` 保证测试全过。
- 文档里的按钮名和菜单名请和界面保持一致，`tests/test_docs.py` 会自动核对 README 和手册里提到的关键界面词是否真的在界面代码里。
