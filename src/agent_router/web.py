"""T5/T6 网页界面服务：用标准库 ThreadingHTTPServer 提供公开版界面与会话接口。

界面路由：
  GET /            返回 web/index.html
  GET /api/health  返回 {"ok": true, "version": ...}
  其他路径        从 src/agent_router/web/ 目录读静态文件（已防路径穿越）

T6 会话接口（全部 JSON，只监听本机 127.0.0.1）：
  GET    /api/sessions                       会话列表
  POST   /api/sessions                       新建会话
  PATCH  /api/sessions/<id>                  改名
  DELETE /api/sessions/<id>                  删除会话（连消息一起删）
  GET    /api/sessions/<id>/messages         取消息
  GET    /api/sessions/<id>/stats            会话详细信息（长度/token/工具/代码行数）
  POST   /api/sessions/<id>/messages         发消息（存用户消息 + 占位回复）
  POST   /api/sessions/<id>/attachments      上传附件（base64 JSON，单文件上限 20MB）

T7 任务执行接口：
  POST   /api/sessions/<id>/messages         发消息并真的起任务（cli 默认 claude，mode 默认只读）
  GET    /api/tasks                          任务总览（可 ?status= 过滤，含冲突提示）
  GET    /api/tasks/<id>                     任务状态、步骤与用量
  GET    /api/sessions/<id>/tasks            会话的任务列表
  POST   /api/tasks/<id>/stop                停止任务（排队的撤出队列，跑着的整组终止）
  POST   /api/tasks/<id>/retry               用同一任务文本重试（新任务 id）
  POST   /api/tasks/<id>/note                保存 / 清空任务标注（体 {"note": "..."}，最长 40 字）
  DELETE /api/tasks/<id>                     删除任务记录（连同步骤/事件；只删记录不动工作区文件）

T9 协调者接口：
  POST   /api/coordinator/run                一句话拆任务并派活（体 {"text","dir"}）
  GET    /api/coordinator?id=<group_id>      查进度、子任务与总结

T10 diff 审查接口：
  GET    /api/review?id=<task_id>            取任务的 files、diff、notes、commit_draft、followups
  POST   /api/review/note                    新建批注
  PATCH  /api/review/note?id=<note_id>       改批注（也接受 PUT）
  DELETE /api/review/note?id=<note_id>       删批注
  POST   /api/review/send                    把批注发回原 CLI 会话（或新开会话）

T11 Git 集成接口：
  GET    /api/git/remotes                    远程仓库列表（令牌只回已配置/未配置）
  POST   /api/git/remotes                    新增/修改远程仓库
  DELETE /api/git/remotes?id=<remote_id>     删除远程仓库
  POST   /api/git/test                       测连接（体 {"id"}）
  GET    /api/git/issues?remote_id=&state=   列 issue（默认 open，最多 50 条）
  POST   /api/git/issue-to-task              issue 转任务并派给 CLI
  POST   /api/git/branch                     给任务建远程分支 ar-<task_id>
  POST   /api/git/pr-draft                   PR 中文草稿
  POST   /api/git/pr                         创建 PR（必须带 confirm=true）
  GET    /api/git/ci?task_id=                查任务分支 CI 状态
  POST   /api/git/ci/send                    把 CI 失败摘要发回原 CLI 会话续跑

T14a 手机接入与通知接口（主服务仍只听 127.0.0.1）：
  GET    /api/mobile/status                  手机入口状态、地址、二维码、配对码、设备
  POST   /api/mobile/enable                  允许手机接入（线程级开启，生成配对码）
  POST   /api/mobile/disable                 关闭手机接入（线程级关闭）
  POST   /api/mobile/pairing-code            重新生成 6 位配对码（5 分钟有效）
  GET    /api/mobile/devices                 已配对设备列表
  DELETE /api/mobile/devices?id=<id>         删设备（令牌随之失效）
  GET    /api/notifications                  通知机器人与最近发送记录
  POST   /api/notifications/targets          保存机器人配置（webhook 单独存）
  DELETE /api/notifications/targets?id=<id>  删除自定义机器人
  POST   /api/notifications/test             发一条测试通知

T14b SSH 与云主机接口：
  GET    /api/remote/hosts                   远程主机列表（密码/私钥只回已配置/未配置）
  POST   /api/remote/hosts                   新增/修改远程主机
  DELETE /api/remote/hosts?id=<host_id>      删除远程主机（机密一起删）
  POST   /api/remote/test                    测连接（体 {"id"}，执行 echo ok 和 uname -a）
  POST   /api/remote/init-plan               生成初始化命令清单（体 {"id","items":[...]}）
  POST   /api/remote/init-run                执行初始化（体 {"id","items":[...],"confirm":true}）
  POST   /api/remote/run                     在远端跑一条命令（体 {"id","remote_dir","cmd"}）
  POST   /api/remote/probe-port              纯 socket 测端口（体 {"address","port"}，超时 3 秒）

T16 说话档位接口：
  GET    /api/voice                          当前档位与四档说明（?task_id= 查任务临时覆盖）
  POST   /api/voice                          改全局档位 {"level"}；带 task_id 只改该任务临时覆盖

T17 代码地图接口：
  POST   /api/map/build                      后台生成/更新地图 {"dir"}，返回 build_id 可轮询
  GET    /api/map?id=<build_id 或 map_id>    查进度 / 取整张地图
  GET    /api/map/list                       已生成的地图列表
  GET    /api/map/search?q=<关键词>&id=      搜符号或文件名
  GET    /api/map/report?id=<map_id>         取 report.md 中文报告
  POST   /api/map/query                      查图 {"symbol"|"path"|"explain", "id"?}

T18 自动化接口：
  GET    /api/automation/jobs                自动化任务列表
  POST   /api/automation/jobs                新建/修改自动化任务（定时或事件触发）
  POST   /api/automation/jobs/toggle         启用/停用 {"id","enabled"}
  DELETE /api/automation/jobs?id=<id>        删除自动化任务
  POST   /api/automation/run                 立即运行一次 {"id"}（不影响下次定时）
  GET    /api/automation/runs?job_id=<id>    运行历史（成功/失败/错过）
  POST   /api/automation/test-cron           预览规则接下来 5 次运行时间 {"rule"}
  POST   /api/hooks/<id>                     外部 webhook 触发（带令牌，错令牌 401）
  GET    /api/templates                      任务模板列表
  POST   /api/templates                      新建/修改任务模板
  DELETE /api/templates?id=<id>              删除任务模板
  POST   /api/templates/run                  从模板一键起任务 {"id"}
  GET    /api/memory?scope=&project_dir=     读记忆文件（全局或项目）
  POST   /api/memory                         保存/清空记忆文件 {"scope","project_dir","text"}
  GET    /api/files/tree?dir=<绝对目录>       列一层目录（文件树）
  GET    /api/files/preview?path=<文件>       按类型预览（text/image/markdown/pdf/other）
  GET    /api/files/raw?path=<文件>           原样回二进制（Content-Disposition: inline）
  GET    /api/files/design-script            设计模式注入到同源页面的脚本

T19b 桌面体验（下半）接口：
  GET    /api/desktop/shortcuts              中文快捷键表、命令面板动作清单与分屏比例范围
  GET    /api/computer/status                电脑操作：当前/最近任务的步骤与等待确认信息
  POST   /api/computer/setting               开关高危命令确认 {"confirm_dangerous": true}
  POST   /api/tasks/<id>/confirm             确认执行等待确认的高危任务
  POST   /api/tasks/<id>/reject              取消等待确认的高危任务（标为已取消）
  POST   /api/voice/transcribe               语音转写（multipart 或 base64 JSON，限 10MB）

T47 回复语音播报接口：
  POST   /api/speech/play                    念一段回复 {"text","message_id"}，服务端清理后交系统 TTS（后台进程）
  POST   /api/speech/stop                    停止当前播报（幂等）
  GET    /api/speech/status                  查当前是否正在播报
  GET    /api/android/devices                检测 adb，列设备与可用模拟器
  GET    /api/android/screen?serial=<序列号>  截屏 PNG（超时 3 秒，不缓存）
  POST   /api/android/tap                    点击 {"serial","x","y"}（屏幕像素坐标）
  POST   /api/android/key                    按键 {"serial","key": back|home|appswitch}

T20 首次向导与升级检查接口：
  GET    /api/wizard/state                   向导状态（done / 当前步 / 打码 Key）
  POST   /api/wizard/step                    保存某一步 {"step":1..4, ...}
  POST   /api/wizard/test-key                测模型接口连通（真实小请求，超时 10 秒）
  POST   /api/wizard/detect-clis             检测本机 claude/codex/opencode/node/python/git
  POST   /api/wizard/finish                  点「开始用」写 wizard_done=true
  POST   /api/wizard/browse                  浏览目录（向导第 1 步的「浏览」按钮）
  GET    /api/engines                        转换引擎检测（ffmpeg/libreoffice/pandoc/pdf，中文状态+安装命令）
  GET    /api/update/check                   检查更新（不抛错，失败返回中文说明）
  GET    /api/update/config                  读更新地址
  POST   /api/update/config                  保存更新地址 {"url"}

T29 设置页「智能体与模型」接口：
  GET    /api/agent/settings                 本机 CLI 检测状态 + 模型供应商列表（Key 打码）
  POST   /api/agent/cli                      切换默认 CLI {"id"}
  POST   /api/agent/provider                 切换默认供应商 {"id"}（必须已填 Key）
  POST   /api/agent/provider-key             保存/覆盖供应商 Key {"id","api_key"}（只回打码）
  POST   /api/agent/provider-test            用已存 Key 测连通 {"id"}

T30 多智能体后端接口：
  GET    /api/agents                         智能体列表（状态按 tasks 表现算，Key 打码；含 mcp_ids）
  GET    /api/agents/candidates              可选 CLI 候选（4 个内置 + hermes + 直连模型）
  POST   /api/agents                         新建智能体（可同时存单独 Key 与 mcp_ids）
  PATCH  /api/agents/<id>                    局部更新智能体（改名/模型/供应商/Key/命令/mcp_ids）
  DELETE /api/agents/<id>                    删除智能体（至少保留一个，删默认自动顺延）
  POST   /api/agents/<id>/test               用该智能体的 provider/base_url/model/Key 测连通

T48 MCP 服务器接口：
  GET    /api/mcp/servers                    MCP 服务器列表（启用项带 tool_count；连不上带 error，不 500）
  POST   /api/mcp/servers                    新建 MCP 服务器（stdio / Streamable HTTP）
  PATCH  /api/mcp/servers/<id>               修改 MCP 服务器（局部更新）
  DELETE /api/mcp/servers/<id>               删除 MCP 服务器
  POST   /api/mcp/servers/<id>/test          试连并返回工具清单（name + description）

T51 插件库接口：
  GET    /api/plugins                        已安装插件列表（含启用状态；默认为空）
  POST   /api/plugins/inspect                只读取并校验插件清单，供安装确认框展示
  POST   /api/plugins/install                安装插件（source 为 URL / 本地路径 / 插件源里的 id）
  POST   /api/plugins/<id>/enable            启用插件
  POST   /api/plugins/<id>/disable           停用插件
  DELETE /api/plugins/<id>                   卸载插件（MCP 类连带删掉它加的 MCP 服务器）
  GET    /api/plugin-sources                 插件源列表与拉取到的插件清单
  POST   /api/plugin-sources                 添加插件源（{"url": "..."}）
  DELETE /api/plugin-sources                 删除插件源（?id= 或 {"id": "..."}）
"""

from __future__ import annotations

import base64
import binascii
import copy
import json
import logging
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import __version__
from . import agent_settings, agents
from . import android
from . import automation
from . import codemap
from . import compress
from . import config as cfgmod
from . import convert as convert_mod
from . import coordinator, db, direct_model, engines, executor, files as files_mod, git_hosts, groupchat, mcp_client, mobile, notifications, pdfedit, plugins, remote_hosts, review, safety, shortcuts, speech, understand, updates, voice, wizard

WEB_DIR = Path(__file__).resolve().parent / "web"
HEALTH_PATH = "/api/health"

# 普通 JSON 请求体上限 1MB；附件接口按 base64 膨胀单独放宽
MAX_JSON_BODY = 1 * 1024 * 1024
# T44：任务标注最多 40 个字，超出的由服务端截断
TASK_NOTE_MAX_LEN = 40
# 单个附件原始字节上限：20MB
ATTACHMENT_MAX_BYTES = 20 * 1024 * 1024
# T19b 语音转写：音频上限 10MB；JSON base64 会膨胀约 4/3，额外留 128KB 给文件名等字段
TRANSCRIBE_MAX_BYTES = voice.TRANSCRIBE_MAX_BYTES
TRANSCRIBE_BODY_LIMIT = (TRANSCRIBE_MAX_BYTES * 4 + 2) // 3 + 128 * 1024
# 超过这个大小的请求体不读直接拒绝，防止恶意超大 Content-Length 占满内存
MAX_DRAIN_BYTES = 64 * 1024 * 1024

# T9 接入真实模型前的占位回复（旧接口兼容保留）
PLACEHOLDER_REPLY = "（占位回复：真正的 AI 自动回复将在后续版本接入模型后生成。）"
# T7：任务运行期间会话里的临时 assistant 消息；任务结束后回填最终答复
TASK_PENDING_TEXT = "（任务进行中，完成后这里会显示最终答复。）"

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SESSION_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})$")
_MESSAGES_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/messages$")
_SESSION_STATS_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/stats$")
_ATTACHMENTS_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/attachments$")
_SESSION_TASKS_PATH_RE = re.compile(r"^/api/sessions/([A-Za-z0-9_-]{1,64})/tasks$")
_TASK_PATH_RE = re.compile(r"^/api/tasks/([A-Za-z0-9_-]{1,64})$")
_TASK_ACTION_PATH_RE = re.compile(r"^/api/tasks/([A-Za-z0-9_-]{1,64})/(stop|retry|confirm|reject|approve|cancel|note)$")
_HOOK_PATH_RE = re.compile(r"^/api/hooks/([A-Za-z0-9_-]{1,64})$")
_BAD_FILENAME_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"|?*]')
_CONVERT_JOB_PATH_RE = re.compile(r"^/api/convert/jobs/([A-Za-z0-9_-]{1,64})$")
_AGENT_PATH_RE = re.compile(r"^/api/agents/([A-Za-z0-9_-]{1,64})$")
_AGENT_TEST_PATH_RE = re.compile(r"^/api/agents/([A-Za-z0-9_-]{1,64})/test$")
_MCP_SERVER_PATH_RE = re.compile(r"^/api/mcp/servers/([A-Za-z0-9_-]{1,64})$")
_MCP_TEST_PATH_RE = re.compile(r"^/api/mcp/servers/([A-Za-z0-9_-]{1,64})/test$")
_PLUGIN_PATH_RE = re.compile(r"^/api/plugins/([A-Za-z0-9][A-Za-z0-9._-]{0,63})$")
_PLUGIN_ACTION_PATH_RE = re.compile(r"^/api/plugins/([A-Za-z0-9][A-Za-z0-9._-]{0,63})/(enable|disable)$")
_PLUGIN_SOURCE_PATH_RE = re.compile(r"^/api/plugin-sources/([A-Za-z0-9_-]{1,64})$")
_UNDERSTAND_ID_PATH_RE = re.compile(r"^/api/understand/([A-Za-z0-9_-]{1,64})$")

# T28 转换任务限制
MAX_CONVERT_FILES = 50
MAX_CONVERT_FILE_BYTES = 2 * 1024 * 1024 * 1024  # 单文件 2GB
CONVERT_JOB_KEEP = 100
CONVERT_OPS = (
    "convert",
    "merge",
    "split",
    "delete_pages",
    "rotate",
    "compress",
    "pdf_to_docx",
    "images_to_pdf",
    "watermark",
    "encrypt",
    "decrypt",
)
CONVERT_OP_LABELS = {
    "convert": "转换格式",
    "merge": "合并 PDF",
    "split": "拆分 PDF",
    "delete_pages": "删除页",
    "rotate": "旋转页",
    "compress": "压缩 PDF",
    "pdf_to_docx": "PDF 转 Word",
    "images_to_pdf": "图片合成 PDF",
    "watermark": "加水印",
    "encrypt": "PDF 加密",
    "decrypt": "PDF 去密码",
}

_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_logger = logging.getLogger(__name__)


def _content_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in _MIME_TYPES:
        return _MIME_TYPES[suffix]
    guessed, _encoding = mimetypes.guess_type(path.name)
    if not guessed:
        return "application/octet-stream"
    if guessed.startswith("text/"):
        return guessed + "; charset=utf-8"
    return guessed


def clean_attachment_name(name: str) -> str:
    """清洗附件文件名：拒绝路径穿越，替换非法字符，限制长度。"""
    if not isinstance(name, str):
        raise ValueError("文件名不合法")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("文件名不能为空")
    # 路径穿越最核心的防线：任何路径分隔符、单独的 . / .. 都直接拒绝
    if "/" in cleaned or "\\" in cleaned:
        raise ValueError("文件名不能包含路径分隔符")
    if cleaned in (".", ".."):
        raise ValueError("文件名不合法")
    cleaned = _BAD_FILENAME_CHARS.sub("_", cleaned).strip().rstrip(" .")
    if not cleaned or cleaned in (".", ".."):
        raise ValueError("文件名不合法")
    if len(cleaned) > 120:
        # 超长时尽量保留扩展名
        head, dot, ext = cleaned.rpartition(".")
        if dot and 0 < len(ext) <= 16:
            cleaned = head[: 120 - len(ext) - 1] + "." + ext
        else:
            cleaned = cleaned[:120]
    return cleaned


def short_task_id(task_id: str) -> str:
    """界面提示用的任务短 id。"""
    return (task_id or "")[:8]


def _changed_list(task: dict) -> list[str]:
    raw = task.get("changed_files")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (TypeError, ValueError):
            raw = []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = str(item or "").strip().replace("\\", "/")
        if text and text not in out:
            out.append(text)
    return out


def _task_diff_public(task: dict) -> dict:
    """给聊天窗口用的精简 diff（去掉原文大字段，只留路径/行数/diff）。"""
    info = task.get("diff_info") if isinstance(task, dict) else {}
    if not isinstance(info, dict):
        info = {}
    files = []
    for item in info.get("files") or []:
        if not isinstance(item, dict):
            continue
        files.append(
            {
                "path": str(item.get("path") or ""),
                "added": int(item.get("added") or 0),
                "deleted": int(item.get("deleted") or 0),
                "is_new": bool(item.get("is_new")),
                "is_deleted": bool(item.get("is_deleted")),
                "diff": str(item.get("diff") or ""),
            }
        )
    return {
        "kind": str(info.get("kind") or ""),
        "files": files,
        "diff": str(info.get("diff") or ""),
        "truncated": bool(info.get("truncated")),
        "note": str(info.get("note") or ""),
    }


def task_public(task: dict, session_title: str | None = None) -> dict:
    """给前端/接口用的任务视图：补上中文状态、模式文字、用时和冲突信息。"""
    d = dict(task)
    # 结构化 diff 只走 /api/review 返回，总览/任务详情里不重复塞大字段
    d.pop("diff_json", None)
    d.pop("diff_info", None)
    status = d.get("status") or ""
    d["status_label"] = executor.status_label(status)
    mode = d.get("mode") or executor.MODE_READONLY
    d["mode_label"] = executor.MODE_LABELS.get(mode, mode)
    d["short_id"] = short_task_id(d.get("id") or "")
    d["changed_files"] = _changed_list(d)
    # T44：任务标注始终返回字符串（老库/老数据默认为空）
    d["note"] = str(d.get("note") or "")

    tokens_in = int(d.get("tokens_in") or 0)
    tokens_out = int(d.get("tokens_out") or 0)
    d["tokens_total"] = tokens_in + tokens_out

    duration_ms = int(d.get("duration_ms") or 0)
    started = d.get("started_at")
    finished = d.get("finished_at")
    if duration_ms > 0:
        elapsed = duration_ms
    elif status == "running" and started:
        elapsed = max(0, db.now_ms() - int(started))
    elif started and finished:
        elapsed = max(0, int(finished) - int(started))
    else:
        elapsed = 0
    d["elapsed_ms"] = elapsed
    if session_title is not None:
        d["session_title"] = session_title
        d["session_name"] = session_title
    return d


# 已停止/已中断的任务不参与同文件冲突提示
_CONFLICT_IGNORED_STATUSES = {"cancelled", "interrupted"}


def annotate_conflicts(tasks: list[dict]) -> None:
    """总览里标出：两个未停止的任务改到同一相对路径。"""
    by_file: dict[str, list[dict]] = {}
    for task in tasks:
        if task.get("status") in _CONFLICT_IGNORED_STATUSES:
            continue
        for rel in _changed_list(task):
            by_file.setdefault(rel, []).append(task)

    conflicts: dict[str, list[dict]] = {t.get("id") or "": [] for t in tasks}
    for rel, owners in by_file.items():
        if len(owners) < 2:
            continue
        for task in owners:
            tid = task.get("id") or ""
            for other in owners:
                oid = other.get("id") or ""
                if oid == tid:
                    continue
                sid = short_task_id(oid)
                item = {
                    "task_id": oid,
                    "short_id": sid,
                    "file": rel,
                    "message": f"与任务 {sid} 冲突：{rel}",
                }
                bucket = conflicts.setdefault(tid, [])
                if item not in bucket:
                    bucket.append(item)
    for task in tasks:
        items = conflicts.get(task.get("id") or "", [])
        items.sort(key=lambda x: (x["file"], x["task_id"]))
        task["conflicts"] = items
        task["conflict_text"] = "；".join(x["message"] for x in items)


def _overview_tasks(conn, status_filter: str | None = None) -> list[dict]:
    """所有任务（带会话名、用时、token、冲突提示），可按状态过滤。"""
    all_tasks = db.list_tasks(conn)
    titles: dict[str, str] = {}
    for row in conn.execute("SELECT id, title FROM sessions"):
        titles[row["id"]] = row["title"] or ""
    public = [
        task_public(t, session_title=titles.get(t.get("session_id") or "", ""))
        for t in all_tasks
    ]
    annotate_conflicts(public)
    if status_filter:
        public = [t for t in public if t.get("status") == status_filter]
    return public


def _validate_git_component(value, label: str) -> str:
    """校验仓库 owner / repo：非空、不能有空格或斜杠。"""
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是字符串")
    text = value.strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    if len(text) > 200 or "\x00" in text:
        raise ValueError(f"{label}不合法")
    if any(ch.isspace() for ch in text) or "/" in text or "\\" in text:
        raise ValueError(f"{label}不能包含空格或斜杠")
    return text


def _validate_git_base_url(value, platform: str) -> str:
    """校验 / 补全接口地址；可以填自建实例地址。"""
    if value is None:
        return git_hosts.default_base_url(platform)
    if not isinstance(value, str):
        raise ValueError("仓库地址必须是字符串")
    text = value.strip()
    if not text:
        return git_hosts.default_base_url(platform)
    if len(text) > 500 or "\x00" in text:
        raise ValueError("仓库地址不合法")
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("仓库地址要以 http:// 或 https:// 开头并包含主机名")
    return text.rstrip("/")


def _validate_git_branch(value, platform: str) -> str:
    if value is None:
        return git_hosts.default_branch_for(platform)
    if not isinstance(value, str):
        raise ValueError("默认分支必须是字符串")
    text = value.strip()
    if not text:
        return git_hosts.default_branch_for(platform)
    if len(text) > 200 or "\x00" in text or any(ch.isspace() for ch in text):
        raise ValueError("默认分支不合法")
    return text


def _truthy_flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "是")
    return False


def _confirmed(value) -> bool:
    """外部写入前的确认：必须是明确的 true 才放行。"""
    if value is True:
        return True
    if isinstance(value, str) and value.strip().lower() in ("true", "1", "yes"):
        return True
    return False


def _task_finished_text(task: dict) -> str:
    """任务结束后要写进会话的 assistant 正文。"""
    answer = (task.get("final_answer") or "").strip()
    if answer:
        return answer
    status = task.get("status") or ""
    error = (task.get("error") or "").strip()
    if status == "cancelled":
        return "任务已停止。"
    if status == "timeout":
        return "任务超时，已终止。" + (f"（{error}）" if error else "")
    if status == "failed":
        return "任务失败：" + (error or "未知错误")
    return "（任务没有返回答复）"


class ChatFlowError(Exception):
    """桌面/手机共用发消息流程的错误（带 HTTP 状态码，消息为中文）。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def make_message_finalizer(db_path, message_id: str):
    """生成 on_finish 回调：任务结束时把最终答复回填到占位消息。"""
    def _finish(task: dict) -> None:
        if not message_id:
            return
        content = _task_finished_text(task)
        task_meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
        try:
            msg_voice = voice.resolve_level(task_meta)
        except Exception:
            msg_voice = voice.DEFAULT_LEVEL
        meta = {
            "task_id": task.get("id", ""),
            "status": task.get("status", ""),
            "pending": False,
            "cost_usd": task.get("cost_usd", 0),
            "num_turns": task.get("num_turns", 0),
            "voice_level": msg_voice,
        }
        tool_calls = task_meta.get("mcp_tool_calls")
        if isinstance(tool_calls, list) and tool_calls:
            meta["mcp_tool_calls"] = tool_calls
        conn = db.connect(db_path)
        try:
            db.update_message(
                conn,
                message_id,
                content=content,
                tokens_in=int(task.get("tokens_in") or 0),
                tokens_out=int(task.get("tokens_out") or 0),
                meta=meta,
            )
        finally:
            conn.close()
    return _finish


def messages_public(messages: list[dict]) -> list[dict]:
    """给每条消息补上 agent_name（从 meta 取，没有就空字符串）。"""
    out: list[dict] = []
    for msg in messages or []:
        d = dict(msg)
        meta = d.get("meta") if isinstance(d.get("meta"), dict) else {}
        name = meta.get("agent_name", "")
        d["agent_name"] = name if isinstance(name, str) else (str(name) if name else "")
        out.append(d)
    return out


def make_group_message_finalizer(db_path, session_id: str, agent_id: str, agent_name: str):
    """T32：群聊任务结束时，把最终回复写成该会话一条带身份的 assistant 消息。

    失败/超时/被停止也写一条（content 可空，meta 带 error），不吞错误。
    """
    def _finish(task: dict) -> None:
        status = str(task.get("status") or "")
        ok = status == "done"
        content = _task_finished_text(task) if ok else ""
        meta = {
            "agent_id": agent_id,
            "agent_name": agent_name,
            "task_id": task.get("id", ""),
            "status": status,
            "pending": False,
        }
        if ok:
            meta["cost_usd"] = task.get("cost_usd", 0)
            meta["num_turns"] = task.get("num_turns", 0)
        else:
            error = str(task.get("error") or "").strip()
            if not error:
                error = _task_finished_text(task) if status in ("failed", "timeout", "cancelled") else "任务失败"
            meta["error"] = error
        task_meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
        tool_calls = task_meta.get("mcp_tool_calls")
        if isinstance(tool_calls, list) and tool_calls:
            meta["mcp_tool_calls"] = tool_calls
        conn = db.connect(db_path)
        try:
            db.add_message(
                conn,
                session_id,
                "assistant",
                content,
                tokens_in=int(task.get("tokens_in") or 0),
                tokens_out=int(task.get("tokens_out") or 0),
                meta=meta,
            )
        finally:
            conn.close()
    return _finish


def post_group_message_flow(
    db_path,
    session_id: str,
    content: str,
    *,
    member_agents: list[dict],
    attachments: list[dict] | None = None,
    mode: str = "readonly",
    workdir: str = "",
    task_meta: dict | None = None,
) -> dict:
    """T32 群聊发消息：写用户消息 → 解析 @ 目标 → 每个成员建任务并行跑。

    返回 session、messages（本次新增的用户消息）、tasks（[{agent_id, task_id}]）。
    """
    attachments = list(attachments or [])
    current_text = content
    if not current_text and attachments:
        current_text = "请处理附件：" + "、".join(a.get("name", "") for a in attachments)
    base_dir = executor.resolve_base_dir(workdir or "")
    member_names = [str(a.get("name") or "") for a in member_agents]
    conn = db.connect(db_path)
    try:
        session = db.get_session(conn, session_id)
        if not session:
            raise ChatFlowError(404, "会话不存在")
        # 历史只取本次消息之前的最近 20 条
        prior_messages = db.list_messages(conn, session_id)[-groupchat.HISTORY_LIMIT:]
        targets = groupchat.resolve_targets(content, member_agents)
        user_mid = db.add_message(
            conn,
            session_id,
            "user",
            content,
            attachments=attachments,
        )
        created: list[tuple[str, str, str]] = []
        for target in targets:
            aid = str(target.get("id") or "")
            aname = str(target.get("name") or "")
            prompt = groupchat.build_group_prompt(aname, member_names, prior_messages, current_text)
            merged_meta = dict(task_meta or {})
            merged_meta["from_message"] = user_mid
            merged_meta["group_chat"] = True
            merged_meta["agent_name"] = aname
            tid = db.create_task(
                conn,
                prompt,
                title=f"群聊 · {aname}",
                session_id=session_id,
                workdir=base_dir,
                base_dir=base_dir,
                cli=str(target.get("cli") or "claude").strip() or "claude",
                meta=merged_meta,
                mode=mode,
                agent_id=aid,
            )
            created.append((aid, aname, tid))
        new_messages = [m for m in db.list_messages(conn, session_id) if m["id"] == user_mid]
        session = db.get_session(conn, session_id)
    finally:
        conn.close()

    tasks_out: list[dict] = []
    for aid, aname, tid in created:
        finalizer = make_group_message_finalizer(db_path, session_id, aid, aname)
        # 群聊任务立即各起独立线程并行跑，互不阻塞
        executor.launch_task(db_path, tid, on_finish=finalizer, parallel=True)
        tasks_out.append({"agent_id": aid, "task_id": tid})
    return {
        "session": session,
        "messages": messages_public(new_messages),
        "tasks": tasks_out,
        "user_message_id": user_mid,
    }


def post_chat_message_flow(
    db_path,
    session_id: str,
    content: str,
    *,
    attachments: list[dict] | None = None,
    cli: str = "claude",
    mode: str = "readonly",
    workdir: str = "",
    user_meta: dict | None = None,
    task_meta: dict | None = None,
    remote_host_id: str = "",
    remote_dir: str = "",
    remote_command: str = "",
    agent_id: str = "",
    extra_on_finish=None,
) -> dict:
    """桌面和手机共用的发消息流程：写用户消息 → 建任务 → 占位回复 → 后台起 CLI。

    会话不存在抛 ChatFlowError(404)。返回 messages（仅新增的两条）、session、task。
    """
    attachments = list(attachments or [])
    prompt = content
    if not prompt and attachments:
        prompt = "请处理附件：" + "、".join(a.get("name", "") for a in attachments)
    base_dir = executor.resolve_base_dir(workdir or "")
    conn = db.connect(db_path)
    try:
        session = db.get_session(conn, session_id)
        if not session:
            raise ChatFlowError(404, "会话不存在")
        is_first = db.count_messages(conn, session_id) == 0
        user_mid = db.add_message(
            conn,
            session_id,
            "user",
            content,
            meta=user_meta if user_meta else None,
            attachments=attachments,
        )
        if is_first and not (session.get("title") or "").strip():
            source = content if content else (attachments[0].get("name", "") if attachments else "")
            auto_title = " ".join(source.split())[:20].strip()
            if auto_title:
                db.rename_session(conn, session_id, auto_title)
        merged_meta = dict(task_meta or {})
        if user_meta:
            merged_meta.update(user_meta)
        if remote_command:
            merged_meta["remote_command"] = remote_command
        merged_meta["from_message"] = user_mid
        tid = db.create_task(
            conn,
            prompt,
            title=" ".join(prompt.split())[:40],
            session_id=session_id,
            workdir=base_dir,
            base_dir=base_dir,
            cli=cli,
            meta=merged_meta,
            mode=mode,
            remote_host_id=remote_host_id,
            remote_dir=remote_dir,
            agent_id=agent_id,
        )
        try:
            pending_voice = voice.resolve_level(merged_meta)
        except Exception:
            pending_voice = voice.DEFAULT_LEVEL
        assistant_mid = db.add_message(
            conn,
            session_id,
            "assistant",
            TASK_PENDING_TEXT,
            meta={
                "placeholder": True,
                "pending": True,
                "task_id": tid,
                "voice_level": pending_voice,
            },
        )
        db.update_task(conn, tid, assistant_message_id=assistant_mid)
        new_ids = {user_mid, assistant_mid}
        messages = [m for m in db.list_messages(conn, session_id) if m["id"] in new_ids]
        session = db.get_session(conn, session_id)
        task = db.get_task(conn, tid)
    finally:
        conn.close()

    message_finalizer = make_message_finalizer(db_path, assistant_mid)
    if extra_on_finish is not None:
        def _combined_finalizer(task: dict) -> None:
            message_finalizer(task)
            try:
                extra_on_finish(task)
            except Exception:
                pass
        on_finish = _combined_finalizer
    else:
        on_finish = message_finalizer
    executor.launch_task(
        db_path,
        tid,
        on_finish=on_finish,
    )
    return {
        "messages": messages,
        "session": session,
        "task": task,
        "task_id": tid,
        "user_message_id": user_mid,
        "assistant_message_id": assistant_mid,
    }


def _parse_multipart_form(content_type: str, body: bytes) -> list[dict]:
    """解析 multipart/form-data（标准库足够用，避免依赖 cgi——3.13 已移除）。"""
    match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type or "", re.IGNORECASE)
    if not match:
        raise ValueError("multipart 缺少 boundary")
    boundary = (match.group(1) or match.group(2) or "").encode("utf-8", errors="replace")
    if not boundary:
        raise ValueError("multipart 缺少 boundary")
    delimiter = b"--" + boundary
    parts: list[dict] = []
    for raw in body.split(delimiter)[1:]:
        if raw.startswith(b"--"):
            break
        if raw.startswith(b"\r\n"):
            raw = raw[2:]
        elif raw.startswith(b"\n"):
            raw = raw[1:]
        if raw.startswith(b"--"):
            break
        if b"\r\n\r\n" in raw:
            head, data = raw.split(b"\r\n\r\n", 1)
        elif b"\n\n" in raw:
            head, data = raw.split(b"\n\n", 1)
        else:
            continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        elif data.endswith(b"\n"):
            data = data[:-1]
        head_text = head.decode("utf-8", errors="replace")
        disposition = ""
        for line in head_text.splitlines():
            if line.lower().startswith("content-disposition:"):
                disposition = line.split(":", 1)[1].strip()
        name = ""
        filename = ""
        name_match = re.search(r'name="([^"]*)"', disposition) or re.search(
            r"name=([^;\s]+)", disposition
        )
        if name_match:
            name = name_match.group(1).strip('"')
        file_match = re.search(r'filename="([^"]*)"', disposition)
        if file_match:
            filename = file_match.group(1)
        parts.append(
            {
                "name": name,
                "filename": filename,
                "data": data,
                "headers": head_text,
            }
        )
    return parts


class UIRequestHandler(BaseHTTPRequestHandler):
    """处理界面静态资源、健康检查与会话接口。"""

    server_version = "AgentRouter/" + __version__

    # ---------- HTTP 方法分发 ----------

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._handle(send_body=True)

    def do_HEAD(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._handle(send_body=False)

    def do_POST(self) -> None:  # noqa: N802
        self._handle_mutation("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle_mutation("PATCH")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle_mutation("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle_mutation("DELETE")

    def _handle(self, send_body: bool) -> None:
        path = urlsplit(self.path).path

        if path == HEALTH_PATH:
            self._send_json({"ok": True, "version": __version__}, send_body=send_body)
            return

        if path.startswith("/api/"):
            if not self._host_allowed():
                self._api_error(403, "只允许本机访问", send_body=send_body)
                return
            if not send_body:
                self._api_error(405, "不支持 HEAD", send_body=send_body)
                return
            self._handle_api_get(path)
            return

        if not path.startswith("/"):
            self._send_text(400, "请求路径不合法", send_body=send_body)
            return

        rel = "index.html" if path in ("/", "/wizard", "/wizard/") else path[1:]
        self._serve_static(rel, send_body=send_body)

    def _host_allowed(self) -> bool:
        """防 DNS 重绑定：Host 头必须是本机地址。"""
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return False
        if host.startswith("["):
            hostname = host[1:].split("]", 1)[0]
        else:
            hostname = host.split(":", 1)[0]
        return hostname in ("127.0.0.1", "localhost")

    # ---------- 静态文件 ----------

    def _serve_static(self, rel: str, send_body: bool) -> None:
        try:
            decoded = unquote(rel, errors="strict")
        except UnicodeDecodeError:
            self._send_text(400, "路径编码不合法", send_body=send_body)
            return

        # 明确拒绝空字节、反斜杠、盘符冒号和 . / .. 路径段
        if "\x00" in decoded or "\\" in decoded or ":" in decoded:
            self._send_text(403, "禁止访问", send_body=send_body)
            return
        if any(part in ("..", ".") for part in decoded.split("/")):
            self._send_text(403, "禁止访问", send_body=send_body)
            return

        root = Path(self.server.web_root).resolve()  # type: ignore[attr-defined]
        candidate = (root / decoded).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            self._send_text(403, "禁止访问", send_body=send_body)
            return

        if candidate == root or not candidate.is_file():
            self._send_text(404, "页面不存在", send_body=send_body)
            return

        try:
            content = candidate.read_bytes()
        except OSError:
            self._send_text(404, "页面不存在", send_body=send_body)
            return

        self._send_bytes(
            200,
            _content_type(candidate),
            content,
            send_body=send_body,
            cache_control="no-cache",
        )

    # ---------- 会话接口 ----------

    def _db_path(self):
        path = getattr(self.server, "db_path", None)
        return Path(path) if path else db.default_db_path()

    def _connect(self):
        path = getattr(self.server, "db_path", None)
        conn = db.connect(path) if path else db.connect()
        return conn

    def _message_finalizer(self, message_id: str):
        """生成 on_finish 回调：任务结束时把最终答复回填到占位消息。"""
        def _finish(task: dict) -> None:
            if not message_id:
                return
            content = _task_finished_text(task)
            task_meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
            try:
                msg_voice = voice.resolve_level(task_meta)
            except Exception:
                msg_voice = voice.DEFAULT_LEVEL
            meta = {
                "task_id": task.get("id", ""),
                "status": task.get("status", ""),
                "pending": False,
                "cost_usd": task.get("cost_usd", 0),
                "num_turns": task.get("num_turns", 0),
                "voice_level": msg_voice,
            }
            tool_calls = task_meta.get("mcp_tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                meta["mcp_tool_calls"] = tool_calls
            conn = db.connect(self._db_path())
            try:
                db.update_message(
                    conn,
                    message_id,
                    content=content,
                    tokens_in=int(task.get("tokens_in") or 0),
                    tokens_out=int(task.get("tokens_out") or 0),
                    meta=meta,
                )
            finally:
                conn.close()
        return _finish

    def _attachments_root(self) -> Path:
        configured = getattr(self.server, "attachments_dir", None)
        root = Path(configured) if configured else (cfgmod.app_dir() / "attachments")
        root.mkdir(parents=True, exist_ok=True)
        return root.resolve()

    def _attachment_body_limit(self) -> int:
        # JSON 里附件以 base64 传，大小约为原始字节的 4/3；额外留 64KB 给文件名等字段
        max_raw = int(getattr(self.server, "max_attachment_bytes", ATTACHMENT_MAX_BYTES))
        return (max_raw * 4 + 2) // 3 + 64 * 1024

    def _json_body_limit(self) -> int:
        return int(getattr(self.server, "max_json_body", MAX_JSON_BODY))

    def _handle_api_get(self, path: str) -> None:
        if path == "/api/sessions":
            conn = self._connect()
            try:
                sessions = db.list_sessions(conn)
            finally:
                conn.close()
            self._send_json({"sessions": sessions})
            return

        if path == "/api/tasks":
            query = parse_qs(urlsplit(self.path).query)
            status_filter = ((query.get("status") or [""])[0] or "").strip() or None
            conn = self._connect()
            try:
                tasks = _overview_tasks(conn, status_filter=status_filter)
            finally:
                conn.close()
            # 顺手扫一遍任务事件（完成/失败/等待确认/卡住），去重表保证不刷屏
            try:
                notifications.scan_and_notify(
                    self._db_path(),
                    transport=getattr(self.server, "notification_transport", None),
                )
            except Exception:
                pass
            self._send_json({"tasks": tasks})
            return

        if path == "/api/coordinator":
            query = parse_qs(urlsplit(self.path).query)
            group_id = ((query.get("id") or [""])[0] or "").strip()
            if not group_id:
                self._api_error(400, "缺少 id 参数")
                return
            if len(group_id) > 64 or "\x00" in group_id:
                self._api_error(400, "id 不合法")
                return
            group = coordinator.get_group(self._db_path(), group_id)
            if not group:
                self._api_error(404, "协调者任务不存在")
                return
            self._send_json(
                {
                    "ok": True,
                    "status": group["status_label"],
                    "tasks": group["tasks"],
                    "summary": group["summary"],
                }
            )
            return

        if path == "/api/git/remotes":
            self._git_list_remotes()
            return

        if path == "/api/git/issues":
            self._git_list_issues()
            return

        if path == "/api/git/ci":
            self._git_ci_status()
            return

        if path == "/api/review":
            query = parse_qs(urlsplit(self.path).query)
            tid = ((query.get("id") or [""])[0] or "").strip()
            if not tid:
                self._api_error(400, "缺少 id 参数")
                return
            if len(tid) > 64 or "\x00" in tid:
                self._api_error(400, "id 不合法")
                return
            model_fn = getattr(self.server, "review_model_fn", None)
            data = review.get_review(self._db_path(), tid, model_fn=model_fn)
            if data is None:
                self._api_error(404, "任务不存在")
                return
            self._send_json(
                {
                    "ok": True,
                    "task": task_public(data["task"]),
                    "kind": data["kind"],
                    "files": data["files"],
                    "diff": data["diff"],
                    "truncated": data["truncated"],
                    "diff_note": data["diff_note"],
                    "notes": data["notes"],
                    "commit_draft": data["commit_draft"],
                    "commit_draft_source": data["commit_draft_source"],
                    "followups": [task_public(t) for t in data["followups"]],
                }
            )
            return

        m = _MESSAGES_PATH_RE.match(path)
        if m:
            sid = m.group(1)
            conn = self._connect()
            try:
                session = db.get_session(conn, sid)
                if not session:
                    self._api_error(404, "会话不存在")
                    return
                messages = messages_public(db.list_messages(conn, sid))
            finally:
                conn.close()
            self._send_json({"session": session, "messages": messages})
            return

        m = _SESSION_STATS_PATH_RE.match(path)
        if m:
            sid = m.group(1)
            conn = self._connect()
            try:
                stats = db.session_stats(conn, sid)
            finally:
                conn.close()
            if not stats:
                self._api_error(404, "会话不存在")
                return
            self._send_json(stats)
            return

        m = _SESSION_TASKS_PATH_RE.match(path)
        if m:
            sid = m.group(1)
            conn = self._connect()
            try:
                if not db.get_session(conn, sid):
                    self._api_error(404, "会话不存在")
                    return
                tasks = [task_public(t) for t in db.list_tasks(conn, session_id=sid)]
            finally:
                conn.close()
            self._send_json({"tasks": tasks})
            return

        m = _TASK_PATH_RE.match(path)
        if m:
            tid = m.group(1)
            conn = self._connect()
            try:
                raw_task = db.get_task(conn, tid)
                if not raw_task:
                    self._api_error(404, "任务不存在")
                    return
                steps = db.list_steps(conn, tid)
                overview = _overview_tasks(conn)
                current = next((t for t in overview if t.get("id") == tid), None)
                cstats = db.compress_stats(conn, tid)
                diff_public = _task_diff_public(raw_task)
            finally:
                conn.close()
            if current is not None:
                snap = compress.settings_snapshot(tid)
                current["compress_stats"] = cstats
                current["compress_enabled"] = snap["effective_enabled"]
                current["compress_global_enabled"] = snap["global_enabled"]
                current["compress_task_disabled"] = snap["task_disabled"]
            self._send_json({"task": current or {}, "steps": steps, "diff": diff_public})
            return

        if path == "/api/compress/item":
            self._compress_get_item()
            return

        if path == "/api/compress/items":
            self._compress_items()
            return

        if path == "/api/compress/stats":
            self._compress_stats()
            return

        if path == "/api/compress/setting":
            self._compress_setting_get()
            return

        if path == "/api/voice":
            self._voice_get()
            return

        # ---------- T47 回复语音播报 ----------
        if path == "/api/speech/status":
            self._send_json(speech.status())
            return

        if path == "/api/mobile/status":
            self._mobile_status()
            return

        if path == "/api/mobile/devices":
            manager = self.server.mobile_manager
            self._send_json({"ok": True, "devices": manager.public_devices()})
            return

        if path in ("/api/notifications", "/api/notifications/targets"):
            self._notifications_list()
            return

        if path == "/api/remote/hosts":
            self._remote_list_hosts()
            return

        if path == "/api/map/list":
            self._map_list()
            return

        if path == "/api/map":
            self._map_get()
            return

        if path == "/api/map/search":
            self._map_search()
            return

        if path == "/api/map/report":
            self._map_report()
            return

        # ---------- T18 自动化 ----------
        if path == "/api/automation/jobs":
            self._automation_list_jobs()
            return

        if path == "/api/automation/runs":
            self._automation_list_runs()
            return

        if path == "/api/templates":
            self._templates_list()
            return

        if path == "/api/memory":
            self._memory_get()
            return

        # ---------- T19a 文件树与预览 ----------
        if path == "/api/files/tree":
            self._files_tree()
            return

        if path == "/api/files/preview":
            self._files_preview()
            return

        if path == "/api/files/raw":
            self._files_raw()
            return

        if path == "/api/files/design-script":
            self._files_design_script()
            return

        # ---------- T28 转换与 PDF 编辑 ----------
        if path == "/api/convert/formats":
            self._convert_formats()
            return

        if path == "/api/convert/jobs":
            self._convert_jobs_list()
            return

        m = _CONVERT_JOB_PATH_RE.match(path)
        if m:
            self._convert_job_get(m.group(1))
            return

        # ---------- T19b 桌面体验（下半） ----------
        if path == "/api/desktop/shortcuts":
            self._send_json(shortcuts.desktop_info())
            return

        if path == "/api/computer/status":
            self._computer_status()
            return

        if path == "/api/android/devices":
            self._android_devices()
            return

        if path == "/api/android/screen":
            self._android_screen()
            return

        # ---------- T20 首次向导与升级检查 ----------
        if path == "/api/wizard/state":
            self._wizard_state()
            return

        if path == "/api/wizard/detect-clis":
            self._wizard_detect_clis()
            return

        if path == "/api/engines":
            query = parse_qs(urlsplit(self.path).query)
            force = ((query.get("force") or [""])[0] or "").strip().lower() in (
                "1",
                "true",
                "yes",
            )
            try:
                payload = engines.engines_api_payload(force=force)
            except Exception as exc:
                self._api_error(500, f"检测转换引擎失败：{exc}")
                return
            self._send_json(payload)
            return

        if path == "/api/update/check":
            self._update_check()
            return

        if path == "/api/update/config":
            self._update_config_get()
            return

        # ---------- T23「看懂它」纯静态分析报告 ----------
        if path == "/api/understand":
            self._understand_list()
            return
        m = _UNDERSTAND_ID_PATH_RE.match(path)
        if m:
            self._understand_get(m.group(1))
            return

        # ---------- T29 设置页「智能体与模型」 ----------
        if path == "/api/agent/settings":
            self._agent_settings_get()
            return

        # ---------- T48 MCP 服务器 ----------
        if path == "/api/mcp/servers":
            self._mcp_list_servers()
            return

        # ---------- T51 插件库 ----------
        if path == "/api/plugins":
            self._plugins_list()
            return
        if path == "/api/plugin-sources":
            self._plugin_sources_get()
            return

        # ---------- T30 多智能体 ----------
        if path == "/api/agents":
            self._agents_list_get()
            return

        if path == "/api/agents/candidates":
            self._agents_candidates_get()
            return

        self._api_error(404, "接口不存在")

    def _handle_mutation(self, method: str) -> None:
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            self._api_error(404, "接口不存在")
            return
        if not self._host_allowed():
            self._api_error(403, "只允许本机访问")
            return

        if method == "POST" and path == "/api/sessions":
            self._create_session()
            return

        # ---------- T23「看懂它」：同步静态分析 ----------
        if method == "POST" and path == "/api/understand/run":
            self._understand_run()
            return

        # ---------- T51 插件库 ----------
        if method == "POST" and path == "/api/plugins/install":
            self._plugins_install()
            return
        if method == "POST" and path == "/api/plugins/inspect":
            self._plugins_inspect()
            return
        m = _PLUGIN_ACTION_PATH_RE.match(path)
        if m and method == "POST":
            self._plugins_set_enabled(m.group(1), m.group(2) == "enable")
            return
        m = _PLUGIN_PATH_RE.match(path)
        if m and method == "DELETE":
            self._plugins_delete(m.group(1))
            return
        if method == "POST" and path == "/api/plugin-sources":
            self._plugin_sources_add()
            return
        if method == "DELETE" and path == "/api/plugin-sources":
            self._plugin_sources_delete()
            return
        m = _PLUGIN_SOURCE_PATH_RE.match(path)
        if m and method == "DELETE":
            self._plugin_sources_delete(m.group(1))
            return

        # ---------- T48 MCP 服务器 ----------
        if path == "/api/mcp/servers" and method == "POST":
            self._mcp_create_server()
            return
        m = _MCP_TEST_PATH_RE.match(path)
        if m and method == "POST":
            self._mcp_test_server(m.group(1))
            return
        m = _MCP_SERVER_PATH_RE.match(path)
        if m:
            if method == "PATCH":
                self._mcp_patch_server(m.group(1))
                return
            if method == "DELETE":
                self._mcp_delete_server(m.group(1))
                return

        # ---------- T30 多智能体 ----------
        if method == "POST" and path == "/api/agents":
            self._agent_create_post()
            return

        m = _AGENT_TEST_PATH_RE.match(path)
        if m and method == "POST":
            self._agent_test_post(m.group(1))
            return

        m = _AGENT_PATH_RE.match(path)
        if m:
            if method == "PATCH":
                self._agent_patch(m.group(1))
                return
            if method == "DELETE":
                self._agent_delete(m.group(1))
                return

        if method == "POST" and path == "/api/coordinator/run":
            self._run_coordinator()
            return

        if path == "/api/git/remotes":
            if method == "POST":
                self._git_save_remote()
                return
            if method == "DELETE":
                self._git_delete_remote()
                return

        if method == "POST" and path == "/api/git/test":
            self._git_test_remote()
            return

        if method == "POST" and path == "/api/git/issue-to-task":
            self._git_issue_to_task()
            return

        if method == "POST" and path == "/api/git/branch":
            self._git_create_branch()
            return

        if method == "POST" and path == "/api/git/pr-draft":
            self._git_pr_draft()
            return

        if method == "POST" and path == "/api/git/pr":
            self._git_create_pr()
            return

        if method == "POST" and path == "/api/git/ci/send":
            self._git_ci_send()
            return

        if method == "POST" and path == "/api/review/note":
            self._create_review_note()
            return

        if path == "/api/review/note":
            if method in ("PATCH", "PUT"):
                self._update_review_note()
                return
            if method == "DELETE":
                self._delete_review_note()
                return

        if method == "POST" and path == "/api/review/send":
            self._send_review_notes()
            return

        # ---------- T15 省 token 引擎 ----------
        if method == "POST" and path == "/api/compress/setting":
            self._compress_setting_post()
            return

        if method == "POST" and path == "/api/voice":
            self._voice_post()
            return

        m = _MESSAGES_PATH_RE.match(path)
        if m and method == "POST":
            self._post_message(m.group(1))
            return

        m = _ATTACHMENTS_PATH_RE.match(path)
        if m and method == "POST":
            self._upload_attachment(m.group(1))
            return

        m = _TASK_ACTION_PATH_RE.match(path)
        if m and method == "POST":
            tid, action = m.group(1), m.group(2)
            if action == "stop":
                self._stop_task(tid)
            elif action in ("confirm", "approve"):
                self._confirm_task(tid)
            elif action in ("reject", "cancel"):
                self._reject_task(tid)
            elif action == "note":
                self._note_task(tid)
            else:
                self._retry_task(tid)
            return

        # T44：删除任务记录（只删数据库记录，不动工作区目录和用户文件）
        m = _TASK_PATH_RE.match(path)
        if m and method == "DELETE":
            self._delete_task(m.group(1))
            return

        m = _SESSION_PATH_RE.match(path)
        if m:
            if method == "PATCH":
                self._rename_session(m.group(1))
                return
            if method == "DELETE":
                self._delete_session(m.group(1))
                return

        # ---------- T14a 手机接入 ----------
        if path in ("/api/mobile/enable", "/api/mobile/start") and method == "POST":
            self._mobile_enable()
            return
        if path in ("/api/mobile/disable", "/api/mobile/stop") and method == "POST":
            self._mobile_disable()
            return
        if path == "/api/mobile/pairing-code" and method == "POST":
            self._mobile_pairing_code()
            return
        if path == "/api/mobile/devices" and method == "DELETE":
            self._mobile_delete_device()
            return
        if method == "DELETE" and path.startswith("/api/mobile/devices/"):
            did = path[len("/api/mobile/devices/"):]
            if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", did or ""):
                manager = self.server.mobile_manager
                if not manager.revoke_device(did):
                    self._api_error(404, "设备不存在")
                    return
                self._send_json({"ok": True, "devices": manager.public_devices()})
                return
        if path == "/api/mobile/devices/revoke" and method == "POST":
            data = self._read_json(self._json_body_limit(), allow_empty=True)
            if data is None:
                return
            did = data.get("id")
            if not isinstance(did, str) or not did.strip():
                self._api_error(400, "缺少设备编号 id")
                return
            manager = self.server.mobile_manager
            if not manager.revoke_device(did.strip()):
                self._api_error(404, "设备不存在")
                return
            self._send_json({"ok": True, "devices": manager.public_devices()})
            return

        # ---------- T14a 通知 ----------
        if path in ("/api/notifications/targets", "/api/notifications/target"):
            if method == "POST":
                self._notifications_save_target()
                return
            if method == "DELETE":
                self._notifications_delete_target()
                return
        if path == "/api/notifications/test" and method == "POST":
            self._notifications_test()
            return

        # ---------- T14b SSH 与云主机 ----------
        if path == "/api/remote/hosts":
            if method == "POST":
                self._remote_save_host()
                return
            if method == "DELETE":
                self._remote_delete_host()
                return
        if path == "/api/remote/test" and method == "POST":
            self._remote_test_host()
            return
        if path == "/api/remote/init-plan" and method == "POST":
            self._remote_init_plan()
            return
        if path == "/api/remote/init-run" and method == "POST":
            self._remote_init_run()
            return
        if path == "/api/remote/run" and method == "POST":
            self._remote_run_command_api()
            return
        if path == "/api/remote/probe-port" and method == "POST":
            self._remote_probe_port()
            return

        # ---------- T17 代码地图 ----------
        if path == "/api/map/build" and method == "POST":
            self._map_build_start()
            return

        if path == "/api/map/query" and method == "POST":
            self._map_query_post()
            return

        # ---------- T18 自动化 ----------
        if path == "/api/automation/jobs":
            if method == "POST":
                self._automation_save_job()
                return
            if method == "DELETE":
                self._automation_delete_job()
                return
        if path == "/api/automation/jobs/toggle" and method == "POST":
            self._automation_toggle_job()
            return
        if path == "/api/automation/run" and method == "POST":
            self._automation_run_now()
            return
        if path == "/api/automation/test-cron" and method == "POST":
            self._automation_test_cron()
            return
        if path == "/api/templates":
            if method == "POST":
                self._templates_save()
                return
            if method == "DELETE":
                self._templates_delete()
                return
        if path == "/api/templates/run" and method == "POST":
            self._templates_run()
            return
        if path == "/api/memory" and method == "POST":
            self._memory_post()
            return
        hook_match = _HOOK_PATH_RE.match(path)
        if hook_match and method == "POST":
            self._automation_hook(hook_match.group(1))
            return

        # ---------- T19b 桌面体验（下半） ----------
        if path == "/api/voice/transcribe" and method == "POST":
            self._voice_transcribe()
            return
        # ---------- T47 回复语音播报 ----------
        if path == "/api/speech/play" and method == "POST":
            self._speech_play()
            return
        if path == "/api/speech/stop" and method == "POST":
            self._speech_stop()
            return
        if path == "/api/computer/setting" and method == "POST":
            self._computer_setting_post()
            return
        if path == "/api/android/tap" and method == "POST":
            self._android_tap()
            return
        if path == "/api/android/key" and method == "POST":
            self._android_key()
            return

        # ---------- T20 首次向导与升级检查 ----------
        if path == "/api/wizard/step" and method == "POST":
            self._wizard_step()
            return
        if path == "/api/wizard/test-key" and method == "POST":
            self._wizard_test_key()
            return
        if path == "/api/wizard/detect-clis" and method == "POST":
            self._wizard_detect_clis()
            return
        if path == "/api/wizard/finish" and method == "POST":
            self._wizard_finish()
            return
        if path == "/api/wizard/browse" and method == "POST":
            self._wizard_browse()
            return
        if path == "/api/update/config" and method == "POST":
            self._update_config_post()
            return

        # ---------- T29 设置页「智能体与模型」 ----------
        if path == "/api/agent/cli" and method == "POST":
            self._agent_cli_post()
            return
        if path == "/api/agent/provider" and method == "POST":
            self._agent_provider_post()
            return
        if path == "/api/agent/provider-key" and method == "POST":
            self._agent_provider_key_post()
            return
        if path == "/api/agent/provider-test" and method == "POST":
            self._agent_provider_test_post()
            return

        # ---------- T28 转换与 PDF 编辑 ----------
        if path == "/api/convert" and method == "POST":
            self._convert_submit()
            return
        if path == "/api/convert/upload" and method == "POST":
            self._convert_upload()
            return
        if path == "/api/files/open" and method == "POST":
            self._files_open()
            return

        self._api_error(404, "接口不存在")

    def _create_session(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        title = data.get("title", "")
        if title is None:
            title = ""
        if not isinstance(title, str):
            self._api_error(400, "会话名必须是字符串")
            return
        title = title.strip()
        if len(title) > 200:
            self._api_error(400, "会话名太长")
            return

        # T32：可选 kind（single/group）与群成员 members（agent id 列表）
        raw_kind = data.get("kind", "single")
        if raw_kind is None:
            raw_kind = "single"
        if not isinstance(raw_kind, str):
            self._api_error(400, "会话类型必须是字符串")
            return
        kind = raw_kind.strip().lower() or "single"
        if kind not in ("single", "group"):
            self._api_error(400, "会话类型只能是 single 或 group")
            return

        members: list[str] = []
        if kind == "group":
            raw_members = data.get("members", [])
            if raw_members is None:
                raw_members = []
            if not isinstance(raw_members, list):
                self._api_error(400, "群成员必须是数组")
                return
            for item in raw_members:
                if not isinstance(item, str):
                    self._api_error(400, "群成员必须是智能体编号字符串")
                    return
                aid = item.strip()
                if not aid:
                    self._api_error(400, "群成员编号不能为空")
                    return
                if aid not in members:
                    members.append(aid)
            if not members:
                self._api_error(400, "群聊至少需要一个群成员")
                return
            cfg_obj = self._load_cfg_or_error()
            if cfg_obj is None:
                return
            try:
                agents.ensure_agents(cfg_obj)
            except Exception as exc:
                self._api_error(500, f"读取智能体配置失败：{exc}")
                return
            for aid in members:
                if not agents.find_agent(cfg_obj, aid):
                    self._api_error(400, f"群成员里有无效的智能体：{aid}")
                    return
            if not title:
                title = f"群聊 · {len(members)} 人"

        conn = self._connect()
        try:
            sid = db.create_session(conn, title, kind=kind, members=members)
            session = db.get_session(conn, sid)
        finally:
            conn.close()
        self._send_json({"session": session}, status=201)

    def _run_coordinator(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        text = data.get("text")
        if not isinstance(text, str):
            self._api_error(400, "原话必须是字符串")
            return
        text = text.strip()
        if not text:
            self._api_error(400, "原话不能为空")
            return
        if len(text) > 10000:
            self._api_error(400, "原话太长")
            return
        dir_value = data.get("dir", "")
        if dir_value is None:
            dir_value = ""
        if not isinstance(dir_value, str):
            self._api_error(400, "目录必须是字符串")
            return
        dir_value = dir_value.strip()
        if len(dir_value) > 1000 or "\x00" in dir_value:
            self._api_error(400, "目录不合法")
            return

        # 测试可注入假模型 / 指定假 CLI；默认走真实模型和 claude
        model_fn = getattr(self.server, "coordinator_model_fn", None)
        cli = getattr(self.server, "coordinator_cli", None) or "claude"
        mode = getattr(self.server, "coordinator_mode", None) or "readonly"
        group_id = coordinator.start_run(
            text,
            dir_value,
            db_path=self._db_path(),
            cli=cli,
            mode=mode,
            model_fn=model_fn,
        )
        self._send_json({"ok": True, "group_id": group_id})

    def _rename_session(self, sid: str) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        title = data.get("title")
        if not isinstance(title, str):
            self._api_error(400, "会话名必须是字符串")
            return
        title = title.strip()
        if not title:
            self._api_error(400, "会话名不能为空")
            return
        if len(title) > 200:
            self._api_error(400, "会话名太长")
            return

        conn = self._connect()
        try:
            if not db.rename_session(conn, sid, title):
                self._api_error(404, "会话不存在")
                return
            session = db.get_session(conn, sid)
        finally:
            conn.close()
        self._send_json({"session": session})

    def _delete_session(self, sid: str) -> None:
        conn = self._connect()
        try:
            if not db.delete_session(conn, sid, hard=True):
                self._api_error(404, "会话不存在")
                return
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _post_message(self, sid: str) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return

        content = data.get("content", "")
        if content is None:
            content = ""
        if not isinstance(content, str):
            self._api_error(400, "消息内容必须是字符串")
            return
        content = content.strip()

        # T32：群聊会话走独立流程（@名字派活 + 多智能体并行回话）
        conn = self._connect()
        try:
            session_info = db.get_session(conn, sid)
        finally:
            conn.close()
        if not session_info:
            self._api_error(404, "会话不存在")
            return
        if session_info.get("kind") == "group":
            self._post_group_message(sid, session_info, data, content)
            return

        # T7：cli 默认 claude，mode 默认只读（也接受「只读 / 完全放开」中文写法）
        cli = data.get("cli", "claude")
        if cli is None:
            cli = "claude"
        if not isinstance(cli, str):
            self._api_error(400, "cli 必须是字符串")
            return
        cli = cli.strip() or "claude"
        if len(cli) > 200 or "\x00" in cli:
            self._api_error(400, "cli 不合法")
            return

        # T30：可选指定智能体；没给就用默认智能体，任务记录里写上 agent_id。
        # 老客户端显式传 cli（且没指定 agent_id）时仍按它原来的 CLI 走，避免改坏既有行为。
        cli_was_given = "cli" in data and data.get("cli") not in (None, "")
        raw_agent = data.get("agent_id", "")
        if raw_agent is None:
            raw_agent = ""
        if not isinstance(raw_agent, str):
            self._api_error(400, "agent_id 必须是字符串")
            return
        agent_id = raw_agent.strip()
        if len(agent_id) > 64 or "\x00" in agent_id:
            self._api_error(400, "智能体编号不合法")
            return
        cfg_obj = self._load_cfg_or_error()
        if cfg_obj is None:
            return
        try:
            agents.ensure_agents(cfg_obj)
        except Exception as exc:
            self._api_error(500, f"读取智能体配置失败：{exc}")
            return
        agent_obj = None
        if agent_id:
            agent_obj = agents.find_agent(cfg_obj, agent_id)
            if not agent_obj:
                self._api_error(400, "智能体不存在")
                return
        else:
            agent_obj = agents.default_agent(cfg_obj)
            if agent_obj is not None:
                agent_id = str(agent_obj.get("id") or "")
        explicit_cli = False
        if agent_obj is not None and (raw_agent.strip() or not cli_was_given):
            cli = str(agent_obj.get("cli") or "claude").strip() or "claude"
        else:
            explicit_cli = cli_was_given
        try:
            mode = executor.normalize_mode(data.get("mode", "readonly"))
        except ValueError as exc:
            self._api_error(400, str(exc))
            return

        raw_atts = data.get("attachments", [])
        if raw_atts is None:
            raw_atts = []
        if not isinstance(raw_atts, list):
            self._api_error(400, "附件字段必须是数组")
            return
        if len(raw_atts) > 20:
            self._api_error(400, "一条消息最多 20 个附件")
            return
        attachments: list[dict] = []
        for item in raw_atts:
            if not isinstance(item, dict):
                self._api_error(400, "附件信息格式不对")
                return
            att_id = item.get("id", "")
            att_name = item.get("name", "")
            if not isinstance(att_id, str) or not isinstance(att_name, str):
                self._api_error(400, "附件信息格式不对")
                return
            try:
                safe_name = clean_attachment_name(att_name)
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                self._api_error(400, "附件信息格式不对")
                return
            attachments.append(
                {
                    "id": att_id[:64],
                    "name": safe_name,
                    "size": max(0, size),
                    "mime": str(item.get("mime") or ""),
                }
            )

        if not content and not attachments:
            self._api_error(400, "消息内容不能为空")
            return

        # T8：可选指定任务原目录；没给就用配置里的默认工作目录
        raw_workdir = data.get("workdir", data.get("base_dir", ""))
        if raw_workdir is None:
            raw_workdir = ""
        if not isinstance(raw_workdir, str):
            self._api_error(400, "工作目录必须是字符串")
            return
        raw_workdir = raw_workdir.strip()
        if len(raw_workdir) > 1000 or "\x00" in raw_workdir:
            self._api_error(400, "工作目录不合法")
            return

        # T14b：可选挂一台远程主机 + 远端目录（单个任务只允许一台）
        raw_remote = data.get("remote_host_id", data.get("remote_id", ""))
        if raw_remote is None:
            raw_remote = ""
        if isinstance(raw_remote, (list, tuple, dict)):
            self._api_error(400, "单个任务只允许挂一台远程主机")
            return
        if not isinstance(raw_remote, str):
            self._api_error(400, "远程主机编号必须是字符串")
            return
        remote_host_id = raw_remote.strip()
        if len(remote_host_id) > 64 or "\x00" in remote_host_id:
            self._api_error(400, "远程主机编号不合法")
            return
        raw_remote_dir = data.get("remote_dir", "")
        if raw_remote_dir is None:
            raw_remote_dir = ""
        try:
            if remote_host_id:
                remote_dir = remote_hosts.validate_remote_dir(raw_remote_dir)
            else:
                if isinstance(raw_remote_dir, str) and raw_remote_dir.strip():
                    raise remote_hosts.RemoteHostError("填写了远端目录但还没有选择远程主机")
                remote_dir = ""
        except remote_hosts.RemoteHostError as exc:
            self._api_error(400, str(exc))
            return
        raw_remote_cmd = data.get("remote_command", data.get("remote_cmd", ""))
        if raw_remote_cmd is None:
            raw_remote_cmd = ""
        if not isinstance(raw_remote_cmd, str):
            self._api_error(400, "远程命令 remote_command 必须是字符串")
            return
        remote_command = raw_remote_cmd.strip()
        if len(remote_command) > 4000 or "\x00" in remote_command:
            self._api_error(400, "远程命令不合法（太长或包含空字节）")
            return
        # T16：可选本次任务临时说话档位覆盖（存任务记录 meta，不改全局设置）
        task_meta: dict = {}
        if explicit_cli:
            # 老调用显式传了 cli：执行器按 task.cli 走，不被默认智能体改写
            task_meta["explicit_cli"] = True
        if "voice_level" in data and data.get("voice_level") not in (None, ""):
            raw_voice = data.get("voice_level")
            if not isinstance(raw_voice, str):
                self._api_error(400, "voice_level 必须是字符串")
                return
            try:
                task_meta["voice_level"] = voice.normalize_level(raw_voice, strict=True)
            except ValueError as exc:
                self._api_error(400, str(exc))
                return
        db_path = self._db_path()
        if remote_host_id:
            conn = db.connect(db_path)
            try:
                host = db.get_remote_host(conn, remote_host_id)
            finally:
                conn.close()
            if not host:
                self._api_error(400, "远程主机不存在，请先在设置里添加")
                return
        try:
            result = post_chat_message_flow(
                db_path,
                sid,
                content,
                attachments=attachments,
                cli=cli,
                mode=mode,
                workdir=raw_workdir,
                remote_host_id=remote_host_id,
                remote_dir=remote_dir,
                remote_command=remote_command,
                task_meta=task_meta or None,
                agent_id=agent_id,
            )
        except ChatFlowError as exc:
            self._api_error(exc.status, str(exc))
            return
        task = result["task"]
        self._send_json(
            {
                "messages": result["messages"],
                "session": result["session"],
                "task": task_public(task),
            },
            status=201,
        )

    def _post_group_message(self, sid: str, session: dict, data: dict, content: str) -> None:
        """T32 群聊发消息：按 @ 派给成员，每个成员一个任务并行跑。"""
        try:
            mode = executor.normalize_mode(data.get("mode", "readonly"))
        except ValueError as exc:
            self._api_error(400, str(exc))
            return

        raw_atts = data.get("attachments", [])
        if raw_atts is None:
            raw_atts = []
        if not isinstance(raw_atts, list):
            self._api_error(400, "附件字段必须是数组")
            return
        if len(raw_atts) > 20:
            self._api_error(400, "一条消息最多 20 个附件")
            return
        attachments: list[dict] = []
        for item in raw_atts:
            if not isinstance(item, dict):
                self._api_error(400, "附件信息格式不对")
                return
            att_id = item.get("id", "")
            att_name = item.get("name", "")
            if not isinstance(att_id, str) or not isinstance(att_name, str):
                self._api_error(400, "附件信息格式不对")
                return
            try:
                safe_name = clean_attachment_name(att_name)
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                self._api_error(400, "附件信息格式不对")
                return
            attachments.append(
                {
                    "id": att_id[:64],
                    "name": safe_name,
                    "size": max(0, size),
                    "mime": str(item.get("mime") or ""),
                }
            )
        if not content and not attachments:
            self._api_error(400, "消息内容不能为空")
            return

        raw_workdir = data.get("workdir", data.get("base_dir", ""))
        if raw_workdir is None:
            raw_workdir = ""
        if not isinstance(raw_workdir, str):
            self._api_error(400, "工作目录必须是字符串")
            return
        raw_workdir = raw_workdir.strip()
        if len(raw_workdir) > 1000 or "\x00" in raw_workdir:
            self._api_error(400, "工作目录不合法")
            return

        task_meta: dict = {}
        if "voice_level" in data and data.get("voice_level") not in (None, ""):
            raw_voice = data.get("voice_level")
            if not isinstance(raw_voice, str):
                self._api_error(400, "voice_level 必须是字符串")
                return
            try:
                task_meta["voice_level"] = voice.normalize_level(raw_voice, strict=True)
            except ValueError as exc:
                self._api_error(400, str(exc))
                return

        cfg_obj = self._load_cfg_or_error()
        if cfg_obj is None:
            return
        try:
            agents.ensure_agents(cfg_obj)
        except Exception as exc:
            self._api_error(500, f"读取智能体配置失败：{exc}")
            return
        # 按会话里存的成员顺序取出仍存在的智能体（用当前名字解析 @，改名即时生效）
        member_agents: list[dict] = []
        for aid in session.get("members") or []:
            agent = agents.find_agent(cfg_obj, str(aid or ""))
            if agent is not None:
                member_agents.append(agent)
        if not member_agents:
            self._api_error(400, "群里没有可用的智能体")
            return

        try:
            result = post_group_message_flow(
                self._db_path(),
                sid,
                content,
                member_agents=member_agents,
                attachments=attachments,
                mode=mode,
                workdir=raw_workdir,
                task_meta=task_meta or None,
            )
        except ChatFlowError as exc:
            self._api_error(exc.status, str(exc))
            return
        self._send_json(
            {
                "ok": True,
                "session": result["session"],
                "messages": result["messages"],
                "tasks": result["tasks"],
            },
            status=201,
        )

    def _stop_task(self, tid: str) -> None:
        conn = self._connect()
        try:
            task = db.get_task(conn, tid)
        finally:
            conn.close()
        if not task:
            self._api_error(404, "任务不存在")
            return
        handle = executor.get_handle(tid)
        if handle is None and task.get("status") not in ("queued", "running", "waiting_confirm"):
            self._api_error(409, "任务已经结束，不用停止")
            return
        updated = executor.stop_task(tid, db_path=self._db_path())
        if not updated:
            updated = task
        self._send_json({"ok": True, "task": task_public(updated)})

    def _note_task(self, tid: str) -> None:
        """T44：保存或清空任务标注（空字符串即清空）。"""
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        raw_note = data.get("note", "")
        if raw_note is None:
            raw_note = ""
        if not isinstance(raw_note, str):
            self._api_error(400, "标注必须是字符串")
            return
        note = raw_note.strip()
        if len(note) > TASK_NOTE_MAX_LEN:
            note = note[:TASK_NOTE_MAX_LEN]
        conn = self._connect()
        try:
            if not db.get_task(conn, tid):
                self._api_error(404, "任务不存在")
                return
            db.update_task(conn, tid, note=note)
        finally:
            conn.close()
        self._send_json({"ok": True, "note": note})

    def _delete_task(self, tid: str) -> None:
        """T44：删除任务记录。

        只删数据库里的任务记录及其步骤/事件等附属行，绝不删除工作区目录或用户文件。
        """
        conn = self._connect()
        try:
            task = db.get_task(conn, tid)
            if not task:
                self._api_error(404, "任务不存在")
                return
            active = task.get("status") in ("queued", "running", "waiting_confirm")
            if not active and (
                executor.get_handle(tid) is not None or tid in executor.queued_task_ids()
            ):
                active = True
            if active:
                self._api_error(409, "任务还在跑，先停掉再删")
                return
            if not db.delete_task(conn, tid):
                self._api_error(404, "任务不存在")
                return
        finally:
            conn.close()
        self._send_json({"ok": True, "id": tid})

    def _confirm_task(self, tid: str) -> None:
        """确认执行停在「等待确认」的高危任务。"""
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        db_path = self._db_path()
        conn = self._connect()
        try:
            task = db.get_task(conn, tid)
        finally:
            conn.close()
        if not task:
            self._api_error(404, "任务不存在")
            return
        if task.get("status") != "waiting_confirm":
            self._api_error(409, "任务不在等待确认状态")
            return
        fallback = self._message_finalizer(task.get("assistant_message_id") or "")
        try:
            updated = executor.confirm_task(tid, db_path=db_path, on_finish=fallback)
        except executor.ExecutorError as exc:
            self._api_error(409, str(exc))
            return
        if not updated:
            self._api_error(404, "任务不存在")
            return
        self._send_json({"ok": True, "task": task_public(updated), "message": "已确认执行"})

    def _reject_task(self, tid: str) -> None:
        """取消停在「等待确认」的高危任务，标为已取消。"""
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        db_path = self._db_path()
        conn = self._connect()
        try:
            task = db.get_task(conn, tid)
        finally:
            conn.close()
        if not task:
            self._api_error(404, "任务不存在")
            return
        if task.get("status") != "waiting_confirm":
            self._api_error(409, "任务不在等待确认状态")
            return
        try:
            updated = executor.reject_task(
                tid,
                db_path=db_path,
                on_finish=self._message_finalizer(task.get("assistant_message_id") or ""),
            )
        except executor.ExecutorError as exc:
            self._api_error(409, str(exc))
            return
        if not updated:
            self._api_error(404, "任务不存在")
            return
        self._send_json({"ok": True, "task": task_public(updated), "message": "已取消高危命令"})

    def _retry_task(self, tid: str) -> None:
        retry_data = self._read_json(self._json_body_limit(), allow_empty=True)
        if retry_data is None:
            return
        retry_cmd = retry_data.get("remote_command", retry_data.get("remote_cmd"))
        if retry_cmd is not None:
            if not isinstance(retry_cmd, str):
                self._api_error(400, "远程命令 remote_command 必须是字符串")
                return
            retry_cmd = retry_cmd.strip()
            if len(retry_cmd) > 4000 or "\x00" in retry_cmd:
                self._api_error(400, "远程命令不合法（太长或包含空字节）")
                return
        else:
            retry_cmd = ""
        conn = self._connect()
        try:
            old = db.get_task(conn, tid)
            if not old:
                self._api_error(404, "任务不存在")
                return
            if executor.get_handle(tid) is not None or tid in executor.queued_task_ids():
                self._api_error(409, "任务还在运行或排队，先停止再重试")
                return
            meta = dict(old.get("meta") or {})
            meta["retry_of"] = tid
            # T16：重试按当前全局档位重新解析，不沿用旧任务落库的生效档位
            meta.pop("voice_level", None)
            # T19b：重试要重新走高危命令确认
            for confirm_key in ("dangerous_confirmed", "pending_confirm", "dangerous_rejected"):
                meta.pop(confirm_key, None)
            if retry_cmd:
                meta["remote_command"] = retry_cmd
            original_dir = old.get("base_dir") or old.get("workdir") or ""
            new_tid = db.create_task(
                conn,
                old.get("prompt") or "",
                title=old.get("title") or "",
                session_id=old.get("session_id"),
                workdir=original_dir,
                base_dir=original_dir,
                cli=old.get("cli") or "claude",
                model=old.get("model") or "",
                meta=meta,
                mode=old.get("mode") or executor.MODE_READONLY,
                remote_host_id=old.get("remote_host_id") or "",
                remote_dir=old.get("remote_dir") or "",
                agent_id=old.get("agent_id") or "",
            )
            assistant_mid = ""
            sid = old.get("session_id")
            if sid and db.get_session(conn, sid):
                try:
                    retry_voice = voice.resolve_level(meta)
                except Exception:
                    retry_voice = voice.DEFAULT_LEVEL
                assistant_mid = db.add_message(
                    conn,
                    sid,
                    "assistant",
                    TASK_PENDING_TEXT,
                    meta={
                        "placeholder": True,
                        "pending": True,
                        "task_id": new_tid,
                        "voice_level": retry_voice,
                    },
                )
                db.update_task(conn, new_tid, assistant_message_id=assistant_mid)
            new_task = db.get_task(conn, new_tid)
        finally:
            conn.close()
        executor.launch_task(
            self._db_path(),
            new_tid,
            on_finish=self._message_finalizer(assistant_mid),
        )
        self._send_json({"task": task_public(new_task)}, status=201)

    # ---------- T15 省 token 引擎接口 ----------

    def _compress_get_item(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        raw = ((query.get("id") or [""])[0] or "").strip()
        if not raw:
            self._api_error(400, "缺少 id 参数")
            return
        try:
            item_id = int(raw)
        except (TypeError, ValueError):
            self._api_error(400, "id 必须是正整数")
            return
        if item_id <= 0:
            self._api_error(400, "id 必须是正整数")
            return
        conn = self._connect()
        try:
            item = db.get_compress_item(conn, item_id)
        finally:
            conn.close()
        if not item:
            self._api_error(404, "压缩记录不存在")
            return
        self._send_json(
            {
                "ok": True,
                "item": item,
                "id": item["id"],
                "task_id": item["task_id"],
                "kind": item["kind"],
                "original": item["original"],
                "compressed": item["compressed"],
                "orig_chars": item["orig_chars"],
                "comp_chars": item["comp_chars"],
                "truncated": item["truncated"],
                "created_at": item["created_at"],
            }
        )

    def _compress_items(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        task_id = ((query.get("task_id") or [""])[0] or "").strip()
        try:
            limit = int((query.get("limit") or ["50"])[0])
            offset = int((query.get("offset") or ["0"])[0])
        except (TypeError, ValueError):
            self._api_error(400, "limit/offset 必须是整数")
            return
        if len(task_id) > 128 or "\x00" in task_id:
            self._api_error(400, "task_id 不合法")
            return
        conn = self._connect()
        try:
            items = db.list_compress_items(
                conn, task_id=task_id or None, limit=limit, offset=offset
            )
            stats = db.compress_stats(conn, task_id or None)
        finally:
            conn.close()
        self._send_json({"ok": True, "items": items, "stats": stats})

    def _compress_stats(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        task_id = ((query.get("task_id") or [""])[0] or "").strip()
        if len(task_id) > 128 or "\x00" in task_id:
            self._api_error(400, "task_id 不合法")
            return
        conn = self._connect()
        try:
            stats = db.compress_stats(conn, task_id or None)
            recent = db.list_compress_items(conn, task_id=task_id or None, limit=10)
        finally:
            conn.close()
        payload = {"ok": True, "stats": stats, "recent": recent}
        payload.update(stats)
        self._send_json(payload)

    def _compress_setting_get(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        task_id = ((query.get("task_id") or [""])[0] or "").strip()
        if len(task_id) > 128 or "\x00" in task_id:
            self._api_error(400, "task_id 不合法")
            return
        snap = compress.get_setting(task_id)
        payload = {"ok": True, "task_id": task_id}
        payload.update(snap)
        self._send_json(payload)

    def _compress_setting_post(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=False)
        if data is None:
            return
        if "task_id" in data and data.get("task_id") not in (None, ""):
            raw_tid = data.get("task_id")
            if not isinstance(raw_tid, str):
                self._api_error(400, "task_id 必须是字符串")
                return
            tid = raw_tid.strip()
            if not tid or len(tid) > 128 or "\x00" in tid:
                self._api_error(400, "task_id 不合法")
                return
        else:
            tid = ""
        if "enabled" not in data:
            self._api_error(400, "缺少 enabled 参数")
            return
        enabled = data.get("enabled")
        if not isinstance(enabled, bool):
            self._api_error(400, "enabled 必须是 true 或 false")
            return
        try:
            snap = compress.set_setting(enabled, task_id=tid or None)
        except Exception as exc:
            self._api_error(400, f"保存压缩开关失败：{exc}")
            return
        payload = {"ok": True, "task_id": tid}
        payload.update(snap)
        self._send_json(payload)

    # ---------- T16 说话档位接口 ----------

    def _voice_get(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        task_id = ((query.get("task_id") or [""])[0] or "").strip()
        if len(task_id) > 128 or "\x00" in task_id:
            self._api_error(400, "task_id 不合法")
            return
        level = voice.get_level()
        if task_id:
            conn = self._connect()
            try:
                task = db.get_task(conn, task_id)
            finally:
                conn.close()
            if not task:
                self._api_error(404, "任务不存在")
                return
            level = voice.resolve_level(task.get("meta") or {})
        payload = {
            "ok": True,
            "level": level,
            "name": voice.level_name(level),
            "levels": voice.levels_info(),
        }
        if task_id:
            payload["task_id"] = task_id
        self._send_json(payload)

    def _voice_post(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=False)
        if data is None:
            return
        if "level" not in data or data.get("level") in (None, ""):
            self._api_error(400, "缺少 level 参数")
            return
        raw_level = data.get("level")
        if not isinstance(raw_level, str):
            self._api_error(400, "level 必须是字符串")
            return
        try:
            level = voice.normalize_level(raw_level, strict=True)
        except ValueError as exc:
            self._api_error(400, str(exc))
            return
        task_id = data.get("task_id", "")
        if task_id is None:
            task_id = ""
        if not isinstance(task_id, str):
            self._api_error(400, "task_id 必须是字符串")
            return
        task_id = task_id.strip()
        if len(task_id) > 128 or "\x00" in task_id:
            self._api_error(400, "task_id 不合法")
            return
        if task_id:
            # 按任务临时覆盖：只改任务记录里的 meta，不动全局设置
            conn = self._connect()
            try:
                task = db.get_task(conn, task_id)
                if not task:
                    self._api_error(404, "任务不存在")
                    return
                meta = dict(task.get("meta") or {})
                meta["voice_level"] = level
                db.update_task(conn, task_id, meta=meta)
            finally:
                conn.close()
            self._send_json(
                {
                    "ok": True,
                    "task_id": task_id,
                    "level": level,
                    "name": voice.level_name(level),
                    "levels": voice.levels_info(),
                }
            )
            return
        try:
            saved = voice.set_level(level)
        except Exception as exc:
            self._api_error(400, f"保存说话档位失败：{exc}")
            return
        self._send_json(
            {
                "ok": True,
                "level": saved,
                "name": voice.level_name(saved),
                "levels": voice.levels_info(),
            }
        )

    # ---------- T10 diff 审查接口 ----------

    def _review_query_id(self) -> str | None:
        query = parse_qs(urlsplit(self.path).query)
        raw = ((query.get("id") or [""])[0] or "").strip()
        if not raw:
            self._api_error(400, "缺少 id 参数")
            return None
        if len(raw) > 64 or "\x00" in raw:
            self._api_error(400, "id 不合法")
            return None
        return raw

    def _create_review_note(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        task_id = data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            self._api_error(400, "缺少任务编号 task_id")
            return
        task_id = task_id.strip()
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return
        conn = self._connect()
        try:
            if not db.get_task(conn, task_id):
                self._api_error(404, "任务不存在")
                return
            try:
                fields = review.validate_note_fields(
                    file=data.get("file"),
                    line=data.get("line"),
                    side=data.get("side", "new"),
                    text=data.get("text"),
                    require_all=True,
                )
            except review.ReviewError as exc:
                self._api_error(400, str(exc))
                return
            nid = db.add_review_note(
                conn,
                task_id,
                fields["file"],
                fields["line"],
                fields["side"],
                fields["text"],
            )
            note = db.get_review_note(conn, nid)
        finally:
            conn.close()
        self._send_json({"ok": True, "note": review.note_public(note)}, status=201)

    def _update_review_note(self) -> None:
        note_id = self._review_query_id()
        if note_id is None:
            return
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        if not any(k in data for k in ("file", "line", "side", "text")):
            self._api_error(400, "没有要修改的批注字段")
            return
        conn = self._connect()
        try:
            existing = db.get_review_note(conn, note_id)
            if not existing:
                self._api_error(404, "批注不存在")
                return
            try:
                fields = review.validate_note_fields(
                    file=data.get("file") if "file" in data else None,
                    line=data.get("line") if "line" in data else None,
                    side=data.get("side") if "side" in data else None,
                    text=data.get("text") if "text" in data else None,
                    require_all=False,
                )
            except review.ReviewError as exc:
                self._api_error(400, str(exc))
                return
            db.update_review_note(conn, note_id, **fields)
            note = db.get_review_note(conn, note_id)
        finally:
            conn.close()
        self._send_json({"ok": True, "note": review.note_public(note)})

    def _delete_review_note(self) -> None:
        note_id = self._review_query_id()
        if note_id is None:
            return
        conn = self._connect()
        try:
            if not db.get_review_note(conn, note_id):
                self._api_error(404, "批注不存在")
                return
            db.delete_review_note(conn, note_id)
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _send_review_notes(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        task_id = data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            self._api_error(400, "缺少任务编号 task_id")
            return
        task_id = task_id.strip()
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return
        note_ids = data.get("note_ids")
        if note_ids is not None:
            if not isinstance(note_ids, list):
                self._api_error(400, "note_ids 必须是数组")
                return
            for nid in note_ids:
                if not isinstance(nid, str) or not nid.strip():
                    self._api_error(400, "批注编号必须是字符串")
                    return
        conn = self._connect()
        try:
            if not db.get_task(conn, task_id):
                self._api_error(404, "任务不存在")
                return
        finally:
            conn.close()
        try:
            result = review.send_review(
                self._db_path(),
                task_id,
                note_ids=note_ids,
            )
        except review.ReviewError as exc:
            message = str(exc)
            self._api_error(404 if message == "任务不存在" else 400, message)
            return
        self._send_json(
            {
                "ok": True,
                "task": task_public(result["task"]),
                "task_id": result["task_id"],
                "resumed": result["resumed"],
                "notice": result["notice"],
                "note_ids": result["note_ids"],
            },
            status=201,
        )

    # ---------- T11 Git 集成接口 ----------

    def _git_remote_public(self, remote: dict) -> dict:
        """远程仓库对外视图：令牌只回「已配置/未配置」，不返回令牌或打码片段。"""
        rid = str(remote.get("id") or "")
        ref = str(remote.get("token_ref") or "").strip() or git_hosts.token_ref_for(rid)
        configured = bool(git_hosts.get_git_token(ref))
        platform = str(remote.get("platform") or "")
        return {
            "id": rid,
            "platform": platform,
            "platform_label": git_hosts.PLATFORM_LABELS.get(platform, platform),
            "base_url": str(remote.get("base_url") or ""),
            "owner": str(remote.get("owner") or ""),
            "repo": str(remote.get("repo") or ""),
            "default_branch": str(remote.get("default_branch") or ""),
            "created_at": remote.get("created_at") or 0,
            "token_configured": configured,
            "token_status": "已配置" if configured else "未配置",
        }

    def _git_host(self, remote: dict):
        transport = getattr(self.server, "git_transport", None)
        return git_hosts.host_for_remote(remote, transport=transport)

    def _git_error_status(self, exc: Exception) -> int:
        message = str(exc)
        if "还没有配置访问令牌" in message or "不支持" in message:
            return 400
        return 502

    def _git_cli_from_body(self, data: dict, *, default: str | None) -> str | None:
        raw = data.get("cli")
        if raw is None:
            return default
        if not isinstance(raw, str):
            raise ValueError("cli 必须是字符串")
        text = raw.strip()
        if not text:
            return default
        if len(text) > 200 or "\x00" in text:
            raise ValueError("cli 不合法")
        return text

    def _git_mode_from_body(self, data: dict, *, default: str) -> str:
        raw = data.get("mode")
        if raw is None:
            return executor.normalize_mode(default)
        return executor.normalize_mode(raw)

    def _git_remote_for_task(self, conn, task: dict) -> tuple[dict, str]:
        """找出任务对应的远程仓库和分支名。"""
        meta = task.get("meta") or {}
        issue = meta.get("issue") if isinstance(meta.get("issue"), dict) else {}
        if not issue and isinstance(meta.get("issue_source"), dict):
            issue = meta.get("issue_source")
        remote_id = (
            issue.get("remote_id")
            or meta.get("git_remote_id")
            or meta.get("remote_id")
            or ""
        )
        remote = None
        if remote_id:
            remote = db.get_git_remote(conn, str(remote_id))
            if not remote:
                raise git_hosts.GitHostError("任务关联的远程仓库不存在，可能已被删除")
        else:
            remotes = db.list_git_remotes(conn)
            if not remotes:
                raise git_hosts.GitHostError("还没有添加 Git 远程仓库，请先在 Git 页签添加")
            if len(remotes) == 1:
                remote = remotes[0]
            else:
                raise git_hosts.GitHostError(
                    "无法确定任务对应的远程仓库，请从 issue 开成任务再操作"
                )
        branch = str(
            task.get("branch")
            or meta.get("git_branch")
            or issue.get("branch")
            or ""
        ).strip()
        if not branch:
            branch = f"ar-{task.get('id') or ''}"
        return remote, branch

    def _git_list_remotes(self) -> None:
        conn = self._connect()
        try:
            remotes = db.list_git_remotes(conn)
            out = [self._git_remote_public(r) for r in remotes]
        finally:
            conn.close()
        self._send_json({"ok": True, "remotes": out})

    def _git_save_remote(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return

        raw_id = data.get("id")
        rid = ""
        if raw_id is not None:
            if not isinstance(raw_id, str):
                self._api_error(400, "仓库编号必须是字符串")
                return
            rid = raw_id.strip()
            if rid and (len(rid) > 64 or "\x00" in rid):
                self._api_error(400, "仓库编号不合法")
                return

        conn = self._connect()
        created = False
        try:
            existing = db.get_git_remote(conn, rid) if rid else None
            if rid and not existing:
                self._api_error(404, "远程仓库不存在")
                return
            try:
                platform_raw = (
                    data.get("platform")
                    if data.get("platform") is not None
                    else (existing.get("platform") if existing else "")
                )
                platform = git_hosts.normalize_platform(platform_raw)

                owner_raw = (
                    data.get("owner")
                    if data.get("owner") is not None
                    else (existing.get("owner") if existing else "")
                )
                repo_raw = (
                    data.get("repo")
                    if data.get("repo") is not None
                    else (existing.get("repo") if existing else "")
                )
                owner = _validate_git_component(owner_raw, "仓库 owner")
                repo = _validate_git_component(repo_raw, "仓库名 repo")

                if "base_url" in data and data.get("base_url") is not None:
                    base_url = _validate_git_base_url(data.get("base_url"), platform)
                elif existing and existing.get("platform") == platform and existing.get("base_url"):
                    base_url = str(existing["base_url"])
                else:
                    base_url = git_hosts.default_base_url(platform)

                if "default_branch" in data and data.get("default_branch") is not None:
                    default_branch = _validate_git_branch(data.get("default_branch"), platform)
                elif existing and existing.get("default_branch"):
                    default_branch = str(existing["default_branch"])
                else:
                    default_branch = git_hosts.default_branch_for(platform)

                if "token" in data and data.get("token") is not None and not isinstance(data.get("token"), str):
                    raise ValueError("访问令牌必须是字符串")
                token_value = data.get("token") if isinstance(data.get("token"), str) else ""
                if token_value and len(token_value.strip()) > 1000:
                    raise ValueError("访问令牌太长，请检查是否粘贴错了")
                clear_token = _truthy_flag(data.get("clear_token"))
            except (ValueError, git_hosts.GitHostError) as exc:
                self._api_error(400, str(exc))
                return

            if existing:
                rid = str(existing["id"])
                token_ref = str(existing.get("token_ref") or "").strip() or git_hosts.token_ref_for(rid)
                db.update_git_remote(
                    conn,
                    rid,
                    platform=platform,
                    base_url=base_url,
                    owner=owner,
                    repo=repo,
                    token_ref=token_ref,
                    default_branch=default_branch,
                )
            else:
                rid = rid or db.new_id("r_")
                token_ref = git_hosts.token_ref_for(rid)
                db.create_git_remote(
                    conn,
                    platform,
                    base_url,
                    owner,
                    repo,
                    token_ref=token_ref,
                    default_branch=default_branch,
                    remote_id=rid,
                )
                created = True

            try:
                if clear_token:
                    git_hosts.delete_git_token(token_ref)
                elif token_value.strip():
                    git_hosts.save_git_token(token_ref, token_value)
            except git_hosts.GitHostError as exc:
                self._api_error(400, str(exc))
                return
            remote = db.get_git_remote(conn, rid)
            public = self._git_remote_public(remote)
        finally:
            conn.close()

        _logger.info(
            "已保存 Git 远程仓库 %s（%s %s/%s，令牌%s）",
            rid,
            public["platform"],
            public["owner"],
            public["repo"],
            public["token_status"],
        )
        self._send_json(
            {"ok": True, "remote": public},
            status=201 if created else 200,
        )

    def _git_delete_remote(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        rid = ((query.get("id") or [""])[0] or "").strip()
        if not rid:
            self._api_error(400, "缺少 id 参数")
            return
        if len(rid) > 64 or "\x00" in rid:
            self._api_error(400, "id 不合法")
            return
        conn = self._connect()
        try:
            remote = db.get_git_remote(conn, rid)
            if not remote:
                self._api_error(404, "远程仓库不存在")
                return
            token_ref = str(remote.get("token_ref") or "").strip() or git_hosts.token_ref_for(rid)
            try:
                git_hosts.delete_git_token(token_ref)
            except git_hosts.GitHostError:
                pass
            db.delete_git_remote(conn, rid)
        finally:
            conn.close()
        _logger.info("已删除 Git 远程仓库 %s", rid)
        self._send_json({"ok": True})

    def _git_test_remote(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        rid = data.get("id")
        if not isinstance(rid, str) or not rid.strip():
            self._api_error(400, "缺少远程仓库编号 id")
            return
        rid = rid.strip()
        if len(rid) > 64 or "\x00" in rid:
            self._api_error(400, "仓库编号不合法")
            return
        conn = self._connect()
        try:
            remote = db.get_git_remote(conn, rid)
        finally:
            conn.close()
        if not remote:
            self._api_error(404, "远程仓库不存在")
            return
        try:
            host = self._git_host(remote)
        except git_hosts.GitHostError as exc:
            self._api_error(400, str(exc))
            return
        result = host.test_connection()
        self._send_json(
            {
                "ok": bool(result.get("ok")),
                "message": str(result.get("message") or ""),
                "remote_id": rid,
            }
        )

    def _git_list_issues(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        rid = ((query.get("remote_id") or [""])[0] or "").strip()
        if not rid:
            self._api_error(400, "缺少 remote_id 参数")
            return
        if len(rid) > 64 or "\x00" in rid:
            self._api_error(400, "remote_id 不合法")
            return
        state = ((query.get("state") or ["open"])[0] or "open").strip().lower() or "open"
        if state not in ("open", "closed", "all"):
            self._api_error(400, "issue 状态不对（只支持 open、closed 或 all）")
            return
        conn = self._connect()
        try:
            remote = db.get_git_remote(conn, rid)
        finally:
            conn.close()
        if not remote:
            self._api_error(404, "远程仓库不存在")
            return
        try:
            host = self._git_host(remote)
            issues = host.list_issues(state=state)
        except git_hosts.GitHostError as exc:
            self._api_error(self._git_error_status(exc), str(exc))
            return
        self._send_json(
            {
                "ok": True,
                "remote_id": rid,
                "state": state,
                "issues": issues,
            }
        )

    def _git_issue_to_task(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        rid = data.get("remote_id")
        if not isinstance(rid, str) or not rid.strip():
            self._api_error(400, "缺少远程仓库编号 remote_id")
            return
        rid = rid.strip()
        if len(rid) > 64 or "\x00" in rid:
            self._api_error(400, "远程仓库编号不合法")
            return
        number_raw = data.get("number")
        if isinstance(number_raw, bool) or number_raw is None:
            self._api_error(400, "缺少 issue 编号 number")
            return
        try:
            number = int(number_raw)
        except (TypeError, ValueError):
            self._api_error(400, "issue 编号必须是正整数")
            return
        if number <= 0:
            self._api_error(400, "issue 编号必须是正整数")
            return
        dir_raw = data.get("dir", "")
        if dir_raw is None:
            dir_raw = ""
        if not isinstance(dir_raw, str):
            self._api_error(400, "目录必须是字符串")
            return
        dir_value = dir_raw.strip()
        if len(dir_value) > 1000 or "\x00" in dir_value:
            self._api_error(400, "目录不合法")
            return
        want_branch = _truthy_flag(data.get("branch"))
        try:
            cli = self._git_cli_from_body(
                data,
                default=getattr(self.server, "git_cli", None) or "claude",
            )
            mode = self._git_mode_from_body(
                data,
                default=getattr(self.server, "git_mode", None) or executor.MODE_FULL,
            )
        except ValueError as exc:
            self._api_error(400, str(exc))
            return

        conn = self._connect()
        try:
            remote = db.get_git_remote(conn, rid)
        finally:
            conn.close()
        if not remote:
            self._api_error(404, "远程仓库不存在")
            return
        try:
            host = self._git_host(remote)
            issue = host.get_issue(number)
        except git_hosts.GitHostError as exc:
            self._api_error(self._git_error_status(exc), str(exc))
            return

        prompt = git_hosts.build_issue_prompt(issue)
        base_dir = executor.resolve_base_dir(dir_value)
        title_text = " ".join(
            f"Issue #{number} {issue.get('title') or ''}".split()
        )[:40] or f"Issue #{number}"
        issue_meta = {
            "remote_id": rid,
            "platform": remote.get("platform") or "",
            "owner": remote.get("owner") or "",
            "repo": remote.get("repo") or "",
            "number": number,
            "title": issue.get("title") or "",
            "url": issue.get("url") or "",
            "author": issue.get("author") or "",
            "labels": issue.get("labels") or [],
        }
        body_text = str(issue.get("body") or "")
        if body_text:
            issue_meta["body"] = body_text[:2000]

        db_path = self._db_path()
        conn = self._connect()
        try:
            sid = db.create_session(conn, title_text)
            user_mid = db.add_message(conn, sid, "user", prompt, meta={"issue": issue_meta})
            tid = db.create_task(
                conn,
                prompt,
                title=title_text,
                session_id=sid,
                workdir=base_dir,
                base_dir=base_dir,
                cli=cli,
                meta={
                    "issue": issue_meta,
                    "issue_source": issue_meta,
                    "git_remote_id": rid,
                    "from_message": user_mid,
                },
                mode=mode,
            )
        finally:
            conn.close()

        branch_name = ""
        if want_branch:
            branch_name = f"ar-{tid}"
            try:
                host.create_branch(branch_name, base=remote.get("default_branch") or "")
            except git_hosts.GitHostError as exc:
                conn = self._connect()
                try:
                    db.update_task(
                        conn,
                        tid,
                        status="failed",
                        finished_at=db.now_ms(),
                        error=f"创建远程分支失败：{exc}",
                    )
                finally:
                    conn.close()
                self._api_error(502, f"创建远程分支失败：{exc}")
                return
            conn = self._connect()
            try:
                task_now = db.get_task(conn, tid)
                meta = dict((task_now or {}).get("meta") or {})
                meta["git_branch"] = branch_name
                issue_meta = dict(meta.get("issue") or {})
                issue_meta["branch"] = branch_name
                meta["issue"] = issue_meta
                meta["issue_source"] = issue_meta
                db.update_task(conn, tid, meta=meta)
            finally:
                conn.close()

        conn = self._connect()
        try:
            assistant_mid = db.add_message(
                conn,
                sid,
                "assistant",
                TASK_PENDING_TEXT,
                meta={"placeholder": True, "pending": True, "task_id": tid},
            )
            db.update_task(conn, tid, assistant_message_id=assistant_mid)
            session = db.get_session(conn, sid)
            task = db.get_task(conn, tid)
        finally:
            conn.close()

        executor.launch_task(
            db_path,
            tid,
            on_finish=self._message_finalizer(assistant_mid),
        )
        self._send_json(
            {
                "ok": True,
                "task": task_public(task),
                "session": session,
                "branch": branch_name,
                "issue": issue_meta,
            },
            status=201,
        )

    def _git_create_branch(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        task_id = data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            self._api_error(400, "缺少任务编号 task_id")
            return
        task_id = task_id.strip()
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return
        conn = self._connect()
        try:
            task = db.get_task(conn, task_id)
            if not task:
                self._api_error(404, "任务不存在")
                return
            try:
                remote, branch = self._git_remote_for_task(conn, task)
            except git_hosts.GitHostError as exc:
                self._api_error(400, str(exc))
                return
            meta = dict(task.get("meta") or {})
            if "git_branch" not in meta:
                meta["git_branch"] = branch
                db.update_task(conn, task_id, meta=meta)
        finally:
            conn.close()
        try:
            host = self._git_host(remote)
            result = host.create_branch(branch, base=remote.get("default_branch") or "")
        except git_hosts.GitHostError as exc:
            self._api_error(self._git_error_status(exc), str(exc))
            return
        self._send_json(
            {
                "ok": True,
                "task_id": task_id,
                "remote_id": remote.get("id") or "",
                "branch": branch,
                "result": {k: v for k, v in result.items() if k != "raw"},
            }
        )

    def _git_pr_draft(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        task_id = data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            self._api_error(400, "缺少任务编号 task_id")
            return
        task_id = task_id.strip()
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return
        conn = self._connect()
        try:
            task = db.get_task(conn, task_id)
        finally:
            conn.close()
        if not task:
            self._api_error(404, "任务不存在")
            return
        diff_info = task.get("diff_info") or {}
        if not isinstance(diff_info, dict):
            diff_info = {}
        model_fn = getattr(self.server, "git_model_fn", None) or getattr(
            self.server, "review_model_fn", None
        )
        title, body, source = git_hosts.build_pr_draft(task, diff_info, model_fn=model_fn)
        self._send_json(
            {
                "ok": True,
                "task_id": task_id,
                "title": title,
                "body": body,
                "source": source,
            }
        )

    def _git_create_pr(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        task_id = data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            self._api_error(400, "缺少任务编号 task_id")
            return
        task_id = task_id.strip()
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return
        title = data.get("title")
        if not isinstance(title, str) or not title.strip():
            self._api_error(400, "PR 标题不能为空")
            return
        title = title.strip()
        if len(title) > 300:
            self._api_error(400, "PR 标题太长")
            return
        body = data.get("body", "")
        if body is None:
            body = ""
        if not isinstance(body, str):
            self._api_error(400, "PR 说明必须是字符串")
            return
        if len(body) > 20000:
            self._api_error(400, "PR 说明太长")
            return

        if not _confirmed(data.get("confirm")):
            self._api_error(
                400,
                "需要确认：创建 PR 会向外部仓库写入，请带 confirm=true 再试",
            )
            return

        conn = self._connect()
        try:
            task = db.get_task(conn, task_id)
            if not task:
                self._api_error(404, "任务不存在")
                return
            try:
                remote, branch = self._git_remote_for_task(conn, task)
            except git_hosts.GitHostError as exc:
                self._api_error(400, str(exc))
                return
        finally:
            conn.close()
        try:
            host = self._git_host(remote)
            result = host.create_pr(
                title,
                body,
                head=branch,
                base=remote.get("default_branch") or "",
            )
        except git_hosts.GitHostError as exc:
            self._api_error(self._git_error_status(exc), str(exc))
            return
        self._send_json(
            {
                "ok": True,
                "task_id": task_id,
                "remote_id": remote.get("id") or "",
                "branch": branch,
                "url": result.get("url") or "",
                "pr": {k: v for k, v in result.items() if k != "raw"},
            },
            status=201,
        )

    def _git_resolve_task_and_host(self) -> tuple[str, dict, str, object] | None:
        """解析 query 里的 task_id，返回 (task_id, remote, branch, host)；失败时已回错。"""
        query = parse_qs(urlsplit(self.path).query)
        task_id = ((query.get("task_id") or [""])[0] or "").strip()
        if not task_id:
            self._api_error(400, "缺少 task_id 参数")
            return None
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return None
        conn = self._connect()
        try:
            task = db.get_task(conn, task_id)
            if not task:
                self._api_error(404, "任务不存在")
                return None
            try:
                remote, branch = self._git_remote_for_task(conn, task)
            except git_hosts.GitHostError as exc:
                self._api_error(400, str(exc))
                return None
        finally:
            conn.close()
        try:
            host = self._git_host(remote)
        except git_hosts.GitHostError as exc:
            self._api_error(400, str(exc))
            return None
        return task_id, remote, branch, host

    def _git_ci_status(self) -> None:
        resolved = self._git_resolve_task_and_host()
        if resolved is None:
            return
        task_id, remote, branch, host = resolved
        try:
            ci = host.get_ci_status(branch)
        except git_hosts.GitHostError as exc:
            self._api_error(self._git_error_status(exc), str(exc))
            return
        payload = {
            "ok": True,
            "task_id": task_id,
            "remote_id": remote.get("id") or "",
            "branch": branch,
        }
        payload.update(ci)
        self._send_json(payload)

    def _git_ci_send(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        task_id = data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            self._api_error(400, "缺少任务编号 task_id")
            return
        task_id = task_id.strip()
        if len(task_id) > 64 or "\x00" in task_id:
            self._api_error(400, "任务编号不合法")
            return
        try:
            cli_override = self._git_cli_from_body(data, default=None)
            raw_mode = data.get("mode")
            mode_override = (
                executor.normalize_mode(raw_mode) if raw_mode is not None else None
            )
        except ValueError as exc:
            self._api_error(400, str(exc))
            return
        conn = self._connect()
        try:
            task = db.get_task(conn, task_id)
            if not task:
                self._api_error(404, "任务不存在")
                return
            try:
                remote, branch = self._git_remote_for_task(conn, task)
            except git_hosts.GitHostError as exc:
                self._api_error(400, str(exc))
                return
        finally:
            conn.close()
        try:
            host = self._git_host(remote)
            ci = host.get_ci_status(branch)
        except git_hosts.GitHostError as exc:
            self._api_error(self._git_error_status(exc), str(exc))
            return
        state = ci.get("state") or ""
        if state != "failure":
            if state == "unsupported":
                msg = "该平台不支持查 CI，无法发回修改"
            elif state == "success":
                msg = "当前 CI 没有失败，不需要发回修改"
            elif state in ("pending", "running"):
                msg = "CI 还在运行，等有失败结果后再发回修改"
            else:
                msg = "当前没有 CI 失败记录，无法发回修改"
            self._api_error(400, msg)
            return
        try:
            result = git_hosts.send_ci_failure(
                self._db_path(),
                task_id,
                ci,
                cli=cli_override,
                mode=mode_override,
            )
        except git_hosts.GitHostError as exc:
            message = str(exc)
            self._api_error(404 if message == "任务不存在" else 400, message)
            return
        _logger.info("已把 CI 失败摘要发回任务 %s（新任务 %s）", task_id, result["task_id"])
        self._send_json(
            {
                "ok": True,
                "task_id": result["task_id"],
                "task": task_public(result["task"]),
                "resumed": result["resumed"],
                "notice": result["notice"],
                "summary": result["summary"],
                "ci": ci,
            },
            status=201,
        )

    # ---------- T14a 手机接入与通知接口 ----------

    def _mobile_status(self) -> None:
        manager: mobile.MobileManager = self.server.mobile_manager
        self._send_json(manager.status())

    def _mobile_enable(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        port = None
        if data.get("port") is not None:
            raw_port = data.get("port")
            if isinstance(raw_port, bool):
                self._api_error(400, "手机入口端口必须是数字")
                return
            try:
                port = int(raw_port)
            except (TypeError, ValueError):
                self._api_error(400, "手机入口端口必须是数字")
                return
            if not (0 <= port <= 65535):
                self._api_error(400, "手机入口端口不对（应该在 0~65535 之间）")
                return
        manager: mobile.MobileManager = self.server.mobile_manager
        try:
            payload = manager.start(port)
        except mobile.MobileError as exc:
            self._api_error(400, str(exc))
            return
        _logger.info("已允许手机接入（端口 %s）", payload.get("port"))
        self._send_json(payload)

    def _mobile_disable(self) -> None:
        manager: mobile.MobileManager = self.server.mobile_manager
        payload = manager.stop()
        _logger.info("已关闭手机接入")
        self._send_json(payload)

    def _mobile_pairing_code(self) -> None:
        manager: mobile.MobileManager = self.server.mobile_manager
        try:
            payload = manager.regenerate_pairing_code()
        except mobile.MobileError as exc:
            self._api_error(400, str(exc))
            return
        self._send_json(payload)

    def _mobile_delete_device(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        did = ((query.get("id") or [""])[0] or "").strip()
        if not did:
            self._api_error(400, "缺少设备编号 id")
            return
        if len(did) > 64 or "\x00" in did:
            self._api_error(400, "设备编号不合法")
            return
        manager: mobile.MobileManager = self.server.mobile_manager
        if not manager.revoke_device(did):
            self._api_error(404, "设备不存在")
            return
        _logger.info("已撤销手机设备 %s", did)
        self._send_json({"ok": True, "devices": manager.public_devices()})

    def _notifications_list(self) -> None:
        cfg = cfgmod.load_config()
        targets = notifications.list_targets_public(cfg)
        conn = self._connect()
        try:
            records = db.list_notification_records(conn, limit=20)
        finally:
            conn.close()
        self._send_json(
            {
                "ok": True,
                "targets": targets,
                "records": records,
                "stuck_seconds": notifications.stuck_seconds(cfg),
            }
        )

    def _notifications_save_target(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        kind = data.get("kind")
        if kind is None:
            self._api_error(400, "缺少通知类型 kind")
            return
        clear = _truthy_flag(data.get("clear"))
        url_value = data.get("url")
        if url_value is None:
            url_value = data.get("webhook", data.get("address"))
        try:
            target = notifications.save_target(
                kind=kind,
                name=data.get("name"),
                url=url_value,
                format=data.get("format"),
                target_id=data.get("id"),
                clear=clear,
            )
            cfg = cfgmod.load_config()
        except notifications.NotificationError as exc:
            self._api_error(exc.status or 400, str(exc))
            return
        _logger.info(
            "已保存通知机器人 %s（%s，%s）",
            target["id"],
            target["name"],
            target["status"],
        )
        self._send_json(
            {
                "ok": True,
                "target": target,
                "targets": notifications.list_targets_public(cfg),
            }
        )

    def _notifications_delete_target(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        tid = ((query.get("id") or [""])[0] or "").strip()
        if not tid:
            self._api_error(400, "缺少机器人编号 id")
            return
        if len(tid) > 64 or "\x00" in tid:
            self._api_error(400, "机器人编号不合法")
            return
        try:
            removed = notifications.delete_target(tid)
            cfg = cfgmod.load_config()
        except notifications.NotificationError as exc:
            self._api_error(exc.status or 400, str(exc))
            return
        if not removed:
            self._api_error(404, "通知机器人不存在")
            return
        self._send_json(
            {
                "ok": True,
                "targets": notifications.list_targets_public(cfg),
            }
        )

    def _notifications_test(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        try:
            result = notifications.send_test_notification(
                transport=getattr(self.server, "notification_transport", None),
                db_path=self._db_path(),
            )
        except notifications.NotificationError as exc:
            self._api_error(exc.status or 400, str(exc))
            return
        conn = self._connect()
        try:
            records = db.list_notification_records(conn, limit=20)
        finally:
            conn.close()
        self._send_json(
            {
                "ok": result["ok"],
                "message": result["message"],
                "results": result["results"],
                "records": records,
            }
        )

    # ---------- T14b SSH 与云主机接口 ----------

    def _remote_runner_opt(self):
        return getattr(self.server, "remote_runner", None)

    def _remote_id_from_data(self, data: dict, label: str = "远程主机编号") -> str | None:
        raw = data.get("id")
        if not isinstance(raw, str) or not raw.strip():
            self._api_error(400, f"缺少{label} id")
            return None
        rid = raw.strip()
        if len(rid) > 64 or "\x00" in rid:
            self._api_error(400, f"{label}不合法")
            return None
        return rid

    def _remote_list_hosts(self) -> None:
        conn = self._connect()
        try:
            hosts = [remote_hosts.host_public(h) for h in db.list_remote_hosts(conn)]
        finally:
            conn.close()
        self._send_json(
            {
                "ok": True,
                "hosts": hosts,
                "cloud_presets": remote_hosts.CLOUD_PRESETS,
                "cloud_tips": remote_hosts.CLOUD_TIPS,
            }
        )

    def _remote_save_host(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return

        raw_id = data.get("id")
        hid = ""
        if raw_id is not None:
            if not isinstance(raw_id, str):
                self._api_error(400, "远程主机编号必须是字符串")
                return
            hid = raw_id.strip()
            if hid and (len(hid) > 64 or "\x00" in hid):
                self._api_error(400, "远程主机编号不合法")
                return

        conn = self._connect()
        created = False
        try:
            existing = db.get_remote_host(conn, hid) if hid else None
            if hid and not existing:
                self._api_error(404, "远程主机不存在")
                return
            try:
                name = remote_hosts.validate_host_name(
                    data.get("name") if "name" in data and data.get("name") is not None
                    else (existing.get("name") if existing else None)
                )
                address_raw = data.get("address")
                if address_raw is None:
                    address_raw = data.get("host", data.get("ip"))
                address = remote_hosts.validate_address(
                    address_raw if address_raw is not None
                    else (existing.get("address") if existing else None)
                )
                if "port" in data and data.get("port") is not None:
                    port = remote_hosts.validate_port(data.get("port"))
                else:
                    port = int(existing.get("port") or 22) if existing else 22
                username_raw = data.get("username")
                if username_raw is None:
                    username_raw = data.get("user")
                username = remote_hosts.validate_username(
                    username_raw if username_raw is not None
                    else (existing.get("username") if existing else None)
                )
                auth_raw = data.get("auth_type")
                if auth_raw is None:
                    auth_raw = data.get("auth", data.get("auth_method"))
                auth_type = remote_hosts.normalize_auth_type(
                    auth_raw if auth_raw is not None
                    else (existing.get("auth_type") if existing else "key")
                )
                key_raw = data.get("key_path")
                if key_raw is None:
                    key_raw = data.get("key_file", data.get("keyPath"))
                key_path = remote_hosts.validate_key_path(
                    key_raw if key_raw is not None
                    else (existing.get("key_path") if existing else "")
                )
                note = remote_hosts.validate_note(
                    data.get("note") if "note" in data and data.get("note") is not None
                    else (existing.get("note") if existing else "")
                )
                password_value = ""
                if "password" in data and data.get("password") is not None:
                    if not isinstance(data.get("password"), str):
                        raise ValueError("密码必须是字符串")
                    password_value = data.get("password").strip()
                    if len(password_value) > 500:
                        raise ValueError("密码太长，请检查是否粘贴错了")
                private_key_value = ""
                if "private_key" in data and data.get("private_key") is not None:
                    if not isinstance(data.get("private_key"), str):
                        raise ValueError("私钥必须是字符串")
                    private_key_value = data.get("private_key").strip()
                    if len(private_key_value) > 20000:
                        raise ValueError("私钥太长，请检查是否粘贴错了")
                clear_credential = _truthy_flag(
                    data.get("clear_credential", data.get("clear_secret"))
                )
            except (ValueError, remote_hosts.RemoteHostError) as exc:
                self._api_error(400, str(exc))
                return

            if existing:
                rid = str(existing["id"])
                credential_ref = str(existing.get("credential_ref") or "").strip() or remote_hosts.secret_ref_for(rid)
                db.update_remote_host(
                    conn,
                    rid,
                    name=name,
                    address=address,
                    port=port,
                    username=username,
                    auth_type=auth_type,
                    key_path=key_path,
                    credential_ref=credential_ref,
                    note=note,
                )
            else:
                rid = hid or db.new_id("h_")
                credential_ref = remote_hosts.secret_ref_for(rid)
                db.create_remote_host(
                    conn,
                    name,
                    address,
                    port=port,
                    username=username,
                    auth_type=auth_type,
                    key_path=key_path,
                    credential_ref=credential_ref,
                    note=note,
                    host_id=rid,
                )
                created = True

            try:
                if clear_credential:
                    remote_hosts.delete_host_secret(rid)
                else:
                    if password_value:
                        remote_hosts.save_host_secret(rid, "password", password_value)
                    if private_key_value:
                        remote_hosts.save_host_secret(rid, "private_key", private_key_value)
            except remote_hosts.RemoteHostError as exc:
                self._api_error(400, str(exc))
                return
            host = db.get_remote_host(conn, rid)
            public = remote_hosts.host_public(host)
            hosts_public = [remote_hosts.host_public(h) for h in db.list_remote_hosts(conn)]
        finally:
            conn.close()

        _logger.info(
            "已保存远程主机 %s（%s@%s:%s，%s，凭据%s）",
            public["id"],
            public["username"],
            public["address"],
            public["port"],
            public["auth_label"],
            public["credential_status"],
        )
        self._send_json(
            {
                "ok": True,
                "host": public,
                "hosts": hosts_public,
            },
            status=201 if created else 200,
        )

    def _remote_delete_host(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        hid = ((query.get("id") or [""])[0] or "").strip()
        if not hid:
            self._api_error(400, "缺少远程主机编号 id")
            return
        if len(hid) > 64 or "\x00" in hid:
            self._api_error(400, "远程主机编号不合法")
            return
        conn = self._connect()
        try:
            host = db.get_remote_host(conn, hid)
            if not host:
                self._api_error(404, "远程主机不存在")
                return
            try:
                remote_hosts.delete_host_secret(hid)
            except remote_hosts.RemoteHostError:
                pass
            db.delete_remote_host(conn, hid)
            hosts_public = [remote_hosts.host_public(h) for h in db.list_remote_hosts(conn)]
        finally:
            conn.close()
        _logger.info("已删除远程主机 %s", hid)
        self._send_json({"ok": True, "hosts": hosts_public})

    def _remote_load_host(self, hid: str) -> dict | None:
        conn = self._connect()
        try:
            return db.get_remote_host(conn, hid)
        finally:
            conn.close()

    def _remote_test_host(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        hid = self._remote_id_from_data(data)
        if hid is None:
            return
        host = self._remote_load_host(hid)
        if not host:
            self._api_error(404, "远程主机不存在")
            return
        try:
            result = remote_hosts.test_connection(
                host, runner=self._remote_runner_opt()
            )
        except remote_hosts.RemoteHostError as exc:
            self._api_error(exc.status or 400, str(exc))
            return
        _logger.info(
            "测试远程主机连接 %s：%s",
            hid,
            "成功" if result.get("ok") else result.get("message", "失败"),
        )
        self._send_json(
            {
                "ok": bool(result.get("ok")),
                "message": str(result.get("message") or ""),
                **({"error": str(result.get("message") or "")} if not result.get("ok") else {}),
                "reason": str(result.get("reason") or ""),
                "host_id": hid,
                "system": str(result.get("system") or ""),
                "system_info": str(result.get("system_info") or ""),
                "uname": str(result.get("uname") or result.get("system") or ""),
                "address": str(result.get("address") or ""),
                "port": int(result.get("port") or 22),
            }
        )

    def _remote_init_plan(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        hid = self._remote_id_from_data(data)
        if hid is None:
            return
        host = self._remote_load_host(hid)
        if not host:
            self._api_error(404, "远程主机不存在")
            return
        try:
            steps = remote_hosts.build_init_plan(data.get("items"))
        except remote_hosts.RemoteHostError as exc:
            self._api_error(exc.status or 400, str(exc))
            return
        self._send_json(
            {
                "ok": True,
                "host_id": hid,
                "host_name": str(host.get("name") or ""),
                "steps": steps,
                "items": steps,
                "message": "已生成初始化命令清单（未执行）",
            }
        )

    def _remote_init_run(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        hid = self._remote_id_from_data(data)
        if hid is None:
            return
        host = self._remote_load_host(hid)
        if not host:
            self._api_error(404, "远程主机不存在")
            return
        confirm = data.get("confirm")
        if not _confirmed(confirm):
            self._api_error(
                400,
                "需要确认：初始化会真的在远程主机上安装软件，请在请求里带 confirm=true",
            )
            return
        try:
            result = remote_hosts.run_init(
                host,
                data.get("items"),
                confirm,
                runner=self._remote_runner_opt(),
            )
        except remote_hosts.RemoteHostError as exc:
            self._api_error(exc.status or 400, str(exc))
            return
        try:
            conn = self._connect()
            try:
                run_id = db.create_remote_run(
                    conn,
                    hid,
                    kind="init",
                    remote_dir="",
                    cmd=",".join(
                        str(s.get("item") or "") for s in (result.get("steps") or [])
                    ),
                    status="done" if result.get("ok") else "error",
                    steps=result.get("steps") or [],
                    output=str(result.get("message") or ""),
                )
            finally:
                conn.close()
            result["run_id"] = run_id
        except Exception:
            pass
        _logger.info(
            "远程初始化 %s：%s",
            hid,
            "完成" if result.get("ok") else result.get("message", "有步骤失败"),
        )
        self._send_json(
            {
                "ok": bool(result.get("ok")),
                "host_id": hid,
                "steps": result.get("steps") or [],
                "message": str(result.get("message") or ""),
                **({"error": str(result.get("message") or "")} if not result.get("ok") else {}),
                **({"run_id": result["run_id"]} if result.get("run_id") else {}),
            }
        )

    def _remote_run_command_api(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        hid = self._remote_id_from_data(data)
        if hid is None:
            return
        host = self._remote_load_host(hid)
        if not host:
            self._api_error(404, "远程主机不存在")
            return
        try:
            result = remote_hosts.run_command(
                host,
                data.get("remote_dir"),
                data.get("cmd"),
                runner=self._remote_runner_opt(),
                db_path=self._db_path(),
            )
        except remote_hosts.RemoteHostError as exc:
            self._api_error(exc.status or 400, str(exc))
            return
        _logger.info(
            "远程执行命令 %s：%s",
            hid,
            "成功" if result.get("ok") else result.get("message", "失败"),
        )
        payload = dict(result)
        payload["ok"] = bool(result.get("ok"))
        if not payload["ok"]:
            payload["error"] = str(result.get("message") or "")
        self._send_json(payload)

    def _remote_probe_port(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        try:
            address = remote_hosts.validate_address(data.get("address"))
            port = remote_hosts.validate_port(
                data.get("port") if data.get("port") is not None else 22
            )
        except remote_hosts.RemoteHostError as exc:
            self._api_error(exc.status or 400, str(exc))
            return
        probe_fn = getattr(self.server, "remote_probe", None)
        try:
            if probe_fn is not None:
                result = probe_fn(address, port)
            else:
                result = remote_hosts.probe_port(address, port)
        except (remote_hosts.RemoteHostError, ValueError) as exc:
            self._api_error(400, str(exc))
            return
        payload = {
            "ok": bool(result.get("ok")),
            "open": bool(result.get("open", result.get("ok"))),
            "address": address,
            "port": port,
            "message": str(result.get("message") or ""),
        }
        self._send_json(payload)

    def _upload_attachment(self, sid: str) -> None:
        conn = self._connect()
        try:
            if not db.get_session(conn, sid):
                # 先读掉请求体再回 404，避免客户端还在写数据时被断开
                body = self._read_body(self._attachment_body_limit())
                if body is None:
                    return
                self._api_error(404, "会话不存在")
                return
        finally:
            conn.close()

        data = self._read_json(self._attachment_body_limit())
        if data is None:
            return
        name = data.get("name", "")
        raw_b64 = data.get("data", "")
        if not isinstance(name, str) or not isinstance(raw_b64, str):
            self._api_error(400, "附件格式不对")
            return
        try:
            safe_name = clean_attachment_name(name)
        except ValueError as exc:
            self._api_error(400, str(exc))
            return

        # 兼容 data URL 前缀（前端用 FileReader.readAsDataURL 时会带上）
        if raw_b64.startswith("data:"):
            comma = raw_b64.find(",")
            if comma != -1:
                raw_b64 = raw_b64[comma + 1 :]
        raw_b64 = "".join(raw_b64.split())
        try:
            raw = base64.b64decode(raw_b64, validate=True)
        except (binascii.Error, ValueError):
            self._api_error(400, "附件内容不是合法的 base64")
            return

        max_raw = int(getattr(self.server, "max_attachment_bytes", ATTACHMENT_MAX_BYTES))
        if len(raw) > max_raw:
            self._api_error(413, "单个附件超过 20MB 上限")
            return

        att_id = db.new_id("a_")
        root = self._attachments_root()
        stored_name = f"{att_id}_{safe_name}"
        target = (root / stored_name).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            # 双保险：清洗后仍必须落在 attachments 目录内
            self._api_error(400, "文件名不合法")
            return
        try:
            with open(target, "xb") as fh:
                fh.write(raw)
        except OSError:
            self._api_error(500, "附件保存失败")
            return

        guessed, _encoding = mimetypes.guess_type(safe_name)
        attachment = {
            "id": att_id,
            "name": safe_name,
            "size": len(raw),
            "mime": guessed or "application/octet-stream",
            "created_at": db.now_ms(),
        }
        self._send_json({"attachment": attachment}, status=201)

    # ---------- 请求体读取与大小限制 ----------

    # ---------- T17 代码地图 ----------

    def _map_list(self) -> None:
        try:
            maps = codemap.list_maps()
        except Exception as exc:
            self._api_error(500, f"读取地图列表失败：{exc}")
            return
        message = (
            f"共 {len(maps)} 张代码地图。" if maps else "还没有生成过代码地图，可以用「生成/更新地图」建一张。"
        )
        self._send_json(
            {
                "ok": True,
                "maps": maps,
                "items": maps,
                "projects": maps,
                "count": len(maps),
                "message": message,
            }
        )

    def _map_get(self) -> None:
        params = parse_qs(urlsplit(self.path).query)
        mid = (params.get("id") or [""])[0].strip()
        if not mid:
            self._api_error(400, "缺少地图编号 id")
            return
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mid):
            self._api_error(400, "地图编号格式不对")
            return
        with self.server.map_lock:
            record = self.server.map_builds.get(mid)
            if record is not None:
                payload = dict(record)
        if record is not None:
            payload["ok"] = True
            payload["id"] = mid
            payload["build_id"] = mid
            if payload.get("status") == "done" and isinstance(payload.get("result"), dict):
                payload.setdefault("map_id", payload["result"].get("map_id", ""))
            self._send_json(payload)
            return
        graph = codemap.load_graph(map_id=mid)
        if graph is None:
            self._api_error(404, "没有找到这张地图，可能还没生成或已被删除。")
            return
        payload = dict(graph)
        payload["ok"] = True
        payload["id"] = mid
        payload["map_id"] = mid
        payload["message"] = f"已加载「{graph.get('project_name', '')}」的代码地图。"
        payload["report_url"] = f"/api/map/report?id={mid}"
        payload["graph"] = {
            "nodes": graph.get("nodes") or [],
            "edges": graph.get("edges") or [],
        }
        self._send_json(payload)

    def _map_search(self) -> None:
        params = parse_qs(urlsplit(self.path).query)
        q = (params.get("q") or [""])[0].strip()
        if not q:
            self._api_error(400, "请输入要搜索的符号或文件名")
            return
        mid = (params.get("id") or params.get("map_id") or [""])[0].strip()
        graph = None
        if mid:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mid):
                self._api_error(400, "地图编号格式不对")
                return
            graph = codemap.load_graph(map_id=mid)
            if graph is None:
                self._api_error(404, "没有找到这张地图，可能还没生成或已被删除。")
                return
        else:
            maps = codemap.list_maps()
            if maps:
                graph = codemap.load_graph(map_id=maps[0]["id"])
        if graph is None:
            self._api_error(404, "还没有生成任何代码地图，请先点「生成/更新地图」。")
            return
        result = codemap.search(q, graph=graph)
        result["ok"] = True
        result["map_id"] = mid or codemap._hash_project(
            Path(graph.get("project_dir") or ".")
        )
        self._send_json(result)

    def _map_report(self) -> None:
        params = parse_qs(urlsplit(self.path).query)
        mid = (params.get("id") or [""])[0].strip()
        if not mid:
            self._api_error(400, "缺少地图编号 id")
            return
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mid):
            self._api_error(400, "地图编号格式不对")
            return
        report_path = codemap.projects_root() / mid / "report.md"
        try:
            text = report_path.read_text(encoding="utf-8")
        except OSError:
            self._api_error(404, "还没有生成这张地图的报告。")
            return
        raw = text.encode("utf-8")
        self._send_bytes(
            200,
            "text/markdown; charset=utf-8",
            raw,
            send_body=True,
            cache_control="no-store",
        )

    def _map_build_start(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        raw_dir = data.get("dir") or data.get("project_dir")
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            self._api_error(400, "请填写项目目录")
            return
        try:
            p = Path(raw_dir.strip()).expanduser().resolve()
        except OSError as exc:
            self._api_error(400, f"项目目录不对：{exc}")
            return
        if not p.exists():
            self._api_error(404, f"项目目录不存在：{p}")
            return
        if not p.is_dir():
            self._api_error(400, f"这不是一个目录：{p}")
            return
        with self.server.map_lock:
            self.server.map_seq += 1
            build_id = f"build_{self.server.map_seq}_{int(time.time() * 1000)}"
            record = {
                "id": build_id,
                "build_id": build_id,
                "dir": str(p),
                "project_dir": str(p),
                "project_name": p.name,
                "map_id": codemap._hash_project(p),
                "status": "running",
                "progress": 0,
                "message": "已开始生成地图",
                "started_at": time.time(),
                "finished_at": None,
                "result": None,
            }
            self.server.map_builds[build_id] = record
            # 最多保留最近 50 条构建记录，防止内存无限增长
            if len(self.server.map_builds) > 50:
                oldest = sorted(
                    self.server.map_builds.items(), key=lambda kv: kv[1].get("started_at", 0)
                )[: len(self.server.map_builds) - 50]
                for key, val in oldest:
                    if val.get("status") != "running":
                        self.server.map_builds.pop(key, None)
        thread = threading.Thread(
            target=self._run_map_build,
            args=(build_id, p),
            name=f"codemap-build-{build_id}",
            daemon=True,
        )
        thread.start()
        self._send_json(
            {
                "ok": True,
                "build_id": build_id,
                "id": build_id,
                "map_id": record["map_id"],
                "status": "running",
                "progress": 0,
                "message": "已开始生成地图，正在后台解析…",
            }
        )

    def _run_map_build(self, build_id: str, p: Path) -> None:
        def on_progress(event: dict) -> None:
            percent = int(event.get("percent", 0) or 0)
            msg = event.get("message") or "正在生成地图…"
            with self.server.map_lock:
                rec = self.server.map_builds.get(build_id)
                if rec is None:
                    return
                rec["progress"] = percent
                rec["message"] = msg
                rec["stage"] = event.get("stage", "")
                if event.get("map_id"):
                    rec["map_id"] = event["map_id"]

        try:
            result = codemap.build_map(p, progress=on_progress)
            with self.server.map_lock:
                rec = self.server.map_builds.get(build_id)
                if rec is not None:
                    rec["status"] = "done"
                    rec["progress"] = 100
                    rec["result"] = result
                    rec["map_id"] = result.get("map_id", rec.get("map_id", ""))
                    rec["finished_at"] = time.time()
                    rec["message"] = "地图生成完成：" + result.get("message", "")
        except Exception as exc:
            with self.server.map_lock:
                rec = self.server.map_builds.get(build_id)
                if rec is not None:
                    rec["status"] = "failed"
                    rec["error"] = f"生成失败：{exc}"
                    rec["message"] = f"生成失败：{exc}"
                    rec["finished_at"] = time.time()

    def _map_query_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        # 选地图：优先显式 id/map_id，其次 dir/project_dir，再退回最近一张
        graph = None
        mid = ""
        explicit_id = data.get("id") or data.get("map_id")
        if isinstance(explicit_id, str) and explicit_id.strip():
            mid = explicit_id.strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mid):
                self._api_error(400, "地图编号格式不对")
                return
            graph = codemap.load_graph(map_id=mid)
            if graph is None:
                self._api_error(404, "没有找到这张地图，可能还没生成或已被删除。")
                return
        else:
            raw_dir = data.get("dir") or data.get("project_dir")
            if isinstance(raw_dir, str) and raw_dir.strip():
                p = Path(raw_dir.strip()).expanduser()
                if not p.is_dir():
                    self._api_error(404, f"项目目录不存在：{p}")
                    return
                mid = codemap._hash_project(p.resolve())
                graph = codemap.load_graph(project_dir=p)
                if graph is None:
                    self._api_error(404, "还没有为这个目录生成地图，请先生成/更新地图。")
                    return
            else:
                maps = codemap.list_maps()
                if not maps:
                    self._api_error(404, "还没有生成任何代码地图，请先生成/更新地图。")
                    return
                mid = maps[0]["id"]
                graph = codemap.load_graph(map_id=mid)
                if graph is None:
                    self._api_error(404, "地图文件读不了，请重新生成。")
                    return

        mode = str(data.get("type") or data.get("mode") or data.get("action") or "").strip().lower()
        want_explain = ("explain" in data and data.get("explain") is not None) or mode == "explain"
        want_path = ("path" in data and data.get("path") is not None) or (
            "from" in data and "to" in data
        ) or mode == "path"
        if want_explain:
            sym = data.get("explain")
            if (not isinstance(sym, str) or not sym.strip()) and not data.get("explain"):
                sym = data.get("symbol") or data.get("q") or data.get("name")
            if not isinstance(sym, str) or not sym.strip():
                self._api_error(400, "请提供要解释的符号名")
                return
            result = codemap.explain(sym.strip(), graph=graph)
        elif want_path:
            raw_path = data.get("path")
            a = b = ""
            if isinstance(raw_path, (list, tuple)) and len(raw_path) >= 2:
                a, b = str(raw_path[0]), str(raw_path[1])
            elif isinstance(raw_path, dict):
                a = str(raw_path.get("from") or raw_path.get("a") or "")
                b = str(raw_path.get("to") or raw_path.get("b") or "")
            elif isinstance(raw_path, str) and raw_path.strip():
                parts = [x for x in re.split(r"\s*(?:->|→|=>|,|\s)\s*", raw_path.strip()) if x]
                if len(parts) >= 2:
                    a, b = parts[0], parts[1]
            if (not a or not b) and data.get("from") and data.get("to"):
                a, b = str(data["from"]), str(data["to"])
            if (not a or not b) and data.get("a") and data.get("b"):
                a, b = str(data["a"]), str(data["b"])
            if not a.strip() or not b.strip():
                self._api_error(400, "请提供路径的起点和终点，例如 {\"path\": [\"main\", \"helper\"]}")
                return
            result = codemap.path(a.strip(), b.strip(), graph=graph)
        else:
            sym = data.get("symbol") or data.get("q") or data.get("name") or data.get("query")
            if not isinstance(sym, str) or not sym.strip():
                self._api_error(400, "请提供 symbol、path 或 explain 参数")
                return
            result = codemap.query(sym.strip(), graph=graph)
        result["map_id"] = mid
        result.setdefault("ok", True)
        self._send_json(result)

    # ---------- T18 自动化 ----------

    def _automation_list_jobs(self) -> None:
        conn = self._connect()
        try:
            jobs = [automation.public_job(j) for j in automation.list_jobs(conn)]
        finally:
            conn.close()
        self._send_json({"ok": True, "jobs": jobs})

    def _automation_save_job(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        job_id = data.get("id")
        if job_id is not None and not isinstance(job_id, str):
            self._api_error(400, "任务编号必须是字符串")
            return
        job_id = (job_id or "").strip()

        conn = self._connect()
        try:
            existing = automation.get_job(conn, job_id) if job_id else None
            if job_id and not existing:
                self._api_error(404, "自动化任务不存在")
                return

            def pick(key, default):
                if key in data:
                    return data.get(key)
                return default

            def as_text(value, label: str) -> str:
                if value is None:
                    return ""
                if not isinstance(value, str):
                    raise automation.AutomationError(f"{label}必须是字符串")
                return value.strip()

            name_value = pick("name", existing.get("name") if existing else "")
            prompt_value = pick("prompt", existing.get("prompt") if existing else "")
            if "project_dir" in data:
                project_dir = data.get("project_dir")
            elif "dir" in data and not (existing and existing.get("trigger_type") == "event"):
                project_dir = data.get("dir")
            else:
                project_dir = existing.get("project_dir") if existing else ""
            cli_value = pick("cli", existing.get("cli") if existing else "claude")
            voice_value = pick(
                "voice_level",
                pick("voice", pick("level", existing.get("voice_level") if existing else "normal")),
            )
            mode_value = pick("mode", existing.get("mode") if existing else "readonly")
            use_memory = (
                _truthy_flag(data.get("use_memory", data.get("memory")))
                if ("use_memory" in data or "memory" in data)
                else (existing.get("use_memory") if existing else True)
            )
            enabled = (
                _truthy_flag(data.get("enabled"))
                if "enabled" in data
                else (existing.get("enabled") if existing else True)
            )

            raw_trigger = data.get("trigger_type")
            if raw_trigger is None:
                if existing:
                    trigger_type = existing.get("trigger_type") or "schedule"
                elif str(data.get("event_type") or "").strip():
                    trigger_type = "event"
                else:
                    trigger_type = "schedule"
            else:
                trigger_type = as_text(raw_trigger, "触发方式").lower()

            if "event_type" in data:
                event_type = as_text(data.get("event_type"), "事件类型").lower()
            else:
                event_type = (existing.get("event_type") or "") if existing else ""
            if trigger_type == "webhook":
                trigger_type = "event"
                event_type = "webhook"
            if trigger_type == "schedule":
                event_type = ""

            rule_value = pick("rule", existing.get("rule") if existing else "")
            if "rule" not in data:
                if "trigger_rule" in data:
                    rule_value = data.get("trigger_rule")
                elif "cron" in data:
                    rule_value = data.get("cron")
            if rule_value is not None and not isinstance(rule_value, str):
                raise automation.AutomationError("触发规则必须是字符串")
            rule_value = (rule_value or "").strip()

            cfg = dict((existing or {}).get("event_config") or {})
            if "watch_dir" in data:
                cfg["dir"] = as_text(data.get("watch_dir"), "监控目录")
            if "extensions" in data:
                cfg["extensions"] = data.get("extensions")
            if "debounce_seconds" in data:
                cfg["debounce_seconds"] = data.get("debounce_seconds")

            if "hook_token" in data:
                token_value = as_text(data.get("hook_token"), "webhook 令牌")
            elif "token" in data:
                token_value = as_text(data.get("token"), "webhook 令牌")
            else:
                token_value = (existing.get("hook_token") or "") if existing else ""
            if trigger_type == "event" and event_type == "webhook" and not token_value:
                token_value = secrets.token_urlsafe(18)

            name_text = as_text(name_value, "任务名称")
            prompt_text = as_text(prompt_value, "提示词")
            project_text = as_text(project_dir, "项目目录")
            cli_text = as_text(cli_value, "CLI") or "claude"
            mode_text = as_text(mode_value, "权限模式") or "readonly"
            voice_text = as_text(voice_value, "说话档位") or "normal"

            if existing:
                update_fields = {
                    "name": name_text,
                    "prompt": prompt_text,
                    "project_dir": project_text,
                    "cli": cli_text,
                    "voice_level": voice_text,
                    "mode": mode_text,
                    "trigger_type": trigger_type,
                    "event_type": event_type,
                    "rule": rule_value,
                    "event_config": cfg,
                    "hook_token": token_value,
                    "use_memory": bool(use_memory),
                    "enabled": bool(enabled),
                }
                if trigger_type != "schedule":
                    update_fields["next_run_at"] = None
                automation.update_job(conn, job_id, **update_fields)
                job = automation.get_job(conn, job_id)
                status = 200
            else:
                job_id = automation.create_job(
                    conn,
                    name=name_text,
                    prompt=prompt_text,
                    project_dir=project_text,
                    cli=cli_text,
                    voice_level=voice_text,
                    mode=mode_text,
                    trigger_type=trigger_type,
                    event_type=event_type,
                    rule=rule_value,
                    event_config=cfg,
                    hook_token=token_value,
                    use_memory=bool(use_memory),
                    enabled=bool(enabled),
                )
                job = automation.get_job(conn, job_id)
                status = 201
        except (automation.AutomationError, automation.RuleError, ValueError) as exc:
            self._api_error(400, str(exc))
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "job": automation.public_job(job)}, status=status)

    def _automation_delete_job(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        job_id = ((query.get("id") or [""])[0] or "").strip()
        if not job_id:
            self._api_error(400, "缺少 id 参数")
            return
        if len(job_id) > 64 or "\x00" in job_id:
            self._api_error(400, "id 不合法")
            return
        conn = self._connect()
        try:
            ok = automation.delete_job(conn, job_id)
        finally:
            conn.close()
        if not ok:
            self._api_error(404, "自动化任务不存在")
            return
        self._send_json({"ok": True})

    def _automation_toggle_job(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        job_id = data.get("id")
        if not isinstance(job_id, str) or not job_id.strip():
            self._api_error(400, "缺少任务编号 id")
            return
        job_id = job_id.strip()
        if len(job_id) > 64 or "\x00" in job_id:
            self._api_error(400, "任务编号不合法")
            return
        if "enabled" not in data:
            self._api_error(400, "缺少 enabled 参数")
            return
        enabled = _truthy_flag(data.get("enabled"))
        conn = self._connect()
        try:
            job = automation.toggle_job(conn, job_id, enabled)
        finally:
            conn.close()
        if not job:
            self._api_error(404, "自动化任务不存在")
            return
        self._send_json({"ok": True, "job": automation.public_job(job)})

    def _automation_run_now(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        job_id = data.get("id")
        if not isinstance(job_id, str) or not job_id.strip():
            self._api_error(400, "缺少任务编号 id")
            return
        job_id = job_id.strip()
        if len(job_id) > 64 or "\x00" in job_id:
            self._api_error(400, "任务编号不合法")
            return
        conn = self._connect()
        try:
            if not automation.get_job(conn, job_id):
                self._api_error(404, "自动化任务不存在")
                return
        finally:
            conn.close()
        res = automation.run_job(self._db_path(), job_id, trigger="manual")
        if res.get("error"):
            self._api_error(400, "立即运行失败：" + str(res.get("error")))
            return
        conn = self._connect()
        try:
            run = automation.get_run(conn, res.get("run_id") or "")
        finally:
            conn.close()
        payload = {
            "ok": True,
            "run_id": res.get("run_id") or "",
            "task_id": res.get("task_id") or "",
            "session_id": res.get("session_id") or "",
        }
        if run:
            payload["run"] = automation.public_run(run)
        self._send_json(payload)

    def _automation_list_runs(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        job_id = ((query.get("job_id") or [""])[0] or "").strip()
        if job_id and (len(job_id) > 64 or "\x00" in job_id):
            self._api_error(400, "job_id 不合法")
            return
        conn = self._connect()
        try:
            runs = [
                automation.public_run(r)
                for r in automation.list_runs(conn, job_id or None)
            ]
        finally:
            conn.close()
        self._send_json({"ok": True, "runs": runs})

    def _automation_test_cron(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        rule = data.get("rule")
        if not isinstance(rule, str) or not rule.strip():
            self._api_error(400, "触发规则不能为空")
            return
        rule = rule.strip()
        if len(rule) > 200:
            self._api_error(400, "触发规则太长")
            return
        try:
            parsed = automation.parse_rule(rule)
            times = automation.next_runs(parsed, after=datetime.now(), count=5)
        except automation.RuleError as exc:
            self._api_error(400, str(exc))
            return
        self._send_json(
            {
                "ok": True,
                "rule": rule,
                "next_runs": [automation.format_dt(t) for t in times],
                "next_run_times": [automation.format_dt(t) for t in times],
            }
        )

    def _templates_list(self) -> None:
        conn = self._connect()
        try:
            templates = [
                automation.public_template(t) for t in automation.list_templates(conn)
            ]
        finally:
            conn.close()
        self._send_json({"ok": True, "templates": templates})

    def _templates_save(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        tpl_id = data.get("id")
        if tpl_id is not None and not isinstance(tpl_id, str):
            self._api_error(400, "模板编号必须是字符串")
            return
        tpl_id = (tpl_id or "").strip()

        def as_text(value, label: str) -> str:
            if value is None:
                return ""
            if not isinstance(value, str):
                raise automation.AutomationError(f"{label}必须是字符串")
            return value.strip()

        conn = self._connect()
        try:
            existing = automation.get_template(conn, tpl_id) if tpl_id else None
            if tpl_id and not existing:
                self._api_error(404, "模板不存在")
                return

            def pick(key, default):
                if key in data:
                    return data.get(key)
                return default

            name_value = as_text(
                pick("name", existing.get("name") if existing else ""), "模板名称"
            )
            prompt_value = as_text(
                pick("prompt", existing.get("prompt") if existing else ""), "模板提示词"
            )
            description = as_text(
                pick("description", existing.get("description") if existing else ""),
                "模板说明",
            )
            project_dir = as_text(
                pick("project_dir", existing.get("project_dir") if existing else ""),
                "项目目录",
            )
            cli_value = as_text(
                pick("cli", existing.get("cli") if existing else "claude"), "CLI"
            ) or "claude"
            voice_value = as_text(
                pick(
                    "voice_level",
                    pick("level", existing.get("voice_level") if existing else "normal"),
                ),
                "说话档位",
            ) or "normal"
            mode_value = as_text(
                pick("mode", existing.get("mode") if existing else "readonly"), "权限模式"
            ) or "readonly"
            use_memory = (
                _truthy_flag(data.get("use_memory"))
                if "use_memory" in data
                else (existing.get("use_memory") if existing else True)
            )
            enabled = (
                _truthy_flag(data.get("enabled"))
                if "enabled" in data
                else (existing.get("enabled") if existing else True)
            )
            if existing:
                automation.update_template(
                    conn,
                    tpl_id,
                    name=name_value,
                    description=description,
                    project_dir=project_dir,
                    prompt=prompt_value,
                    cli=cli_value,
                    voice_level=voice_value,
                    mode=mode_value,
                    use_memory=bool(use_memory),
                    enabled=bool(enabled),
                )
                tpl = automation.get_template(conn, tpl_id)
                status = 200
            else:
                tpl_id = automation.create_template(
                    conn,
                    name=name_value,
                    description=description,
                    project_dir=project_dir,
                    prompt=prompt_value,
                    cli=cli_value,
                    voice_level=voice_value,
                    mode=mode_value,
                    use_memory=bool(use_memory),
                    enabled=bool(enabled),
                )
                tpl = automation.get_template(conn, tpl_id)
                status = 201
        except (automation.AutomationError, ValueError) as exc:
            self._api_error(400, str(exc))
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "template": automation.public_template(tpl)}, status=status)

    def _templates_delete(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        tpl_id = ((query.get("id") or [""])[0] or "").strip()
        if not tpl_id:
            self._api_error(400, "缺少 id 参数")
            return
        if len(tpl_id) > 64 or "\x00" in tpl_id:
            self._api_error(400, "id 不合法")
            return
        conn = self._connect()
        try:
            ok = automation.delete_template(conn, tpl_id)
        finally:
            conn.close()
        if not ok:
            self._api_error(404, "模板不存在")
            return
        self._send_json({"ok": True})

    def _templates_run(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        tpl_id = data.get("id")
        if not isinstance(tpl_id, str) or not tpl_id.strip():
            self._api_error(400, "缺少模板编号 id")
            return
        tpl_id = tpl_id.strip()
        if len(tpl_id) > 64 or "\x00" in tpl_id:
            self._api_error(400, "模板编号不合法")
            return
        project_dir = None
        if "project_dir" in data:
            value = data.get("project_dir")
            if value is not None and not isinstance(value, str):
                self._api_error(400, "项目目录必须是字符串")
                return
            project_dir = (value or "").strip()
        elif "dir" in data:
            value = data.get("dir")
            if value is not None and not isinstance(value, str):
                self._api_error(400, "目录必须是字符串")
                return
            project_dir = (value or "").strip()
        cli_value = data.get("cli")
        if cli_value is not None and not isinstance(cli_value, str):
            self._api_error(400, "CLI 必须是字符串")
            return
        voice_value = data.get("voice_level", data.get("level"))
        if voice_value is not None and not isinstance(voice_value, str):
            self._api_error(400, "说话档位必须是字符串")
            return
        try:
            res = automation.run_template(
                self._db_path(),
                tpl_id,
                project_dir=project_dir,
                cli=cli_value,
                voice_level=voice_value,
            )
        except automation.AutomationError as exc:
            status = 404 if "不存在" in str(exc) else 400
            self._api_error(status, str(exc))
            return
        self._send_json({"ok": True, **res})

    def _memory_get(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        scope = ((query.get("scope") or ["global"])[0] or "global").strip().lower()
        if scope in ("全局", "all"):
            scope = "global"
        elif scope == "项目":
            scope = "project"
        project_dir = ((query.get("project_dir") or [""])[0] or "").strip()
        if scope not in ("global", "project"):
            self._api_error(400, "记忆范围只能是 global 或 project")
            return
        if scope == "project" and not project_dir:
            self._api_error(400, "项目记忆需要先填项目目录")
            return
        try:
            info = automation.memory_info(scope, project_dir)
        except automation.AutomationError as exc:
            self._api_error(400, str(exc))
            return
        self._send_json({"ok": True, **info})

    def _memory_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        scope_raw = data.get("scope", "global")
        if scope_raw is None:
            scope_raw = "global"
        if not isinstance(scope_raw, str):
            self._api_error(400, "记忆范围必须是字符串")
            return
        scope = scope_raw.strip().lower()
        if scope in ("全局", "all"):
            scope = "global"
        elif scope == "项目":
            scope = "project"
        if scope not in ("global", "project"):
            self._api_error(400, "记忆范围只能是 global 或 project")
            return
        project_raw = data.get("project_dir", "")
        if project_raw is None:
            project_raw = ""
        if not isinstance(project_raw, str):
            self._api_error(400, "项目目录必须是字符串")
            return
        project_dir = project_raw.strip()
        if scope == "project" and not project_dir:
            self._api_error(400, "项目记忆需要先填项目目录")
            return
        if "text" not in data:
            self._api_error(400, "缺少 text 参数")
            return
        text = data.get("text")
        if text is None:
            text = ""
        if not isinstance(text, str):
            self._api_error(400, "记忆内容必须是字符串")
            return
        try:
            info = automation.save_memory(scope, project_dir, text)
        except automation.AutomationError as exc:
            self._api_error(400, str(exc))
            return
        self._send_json({"ok": True, **info})

    def _automation_hook(self, job_id: str) -> None:
        query = parse_qs(urlsplit(self.path).query)
        body = self._read_json(self._json_body_limit(), allow_empty=True)
        if body is None:
            return
        token = body.get("token")
        if not isinstance(token, str) or not token:
            token = self.headers.get("X-Hook-Token") or ((query.get("token") or [""])[0] or "")
        try:
            res = automation.trigger_webhook(self._db_path(), job_id, token)
        except automation.WebhookError as exc:
            self._api_error(exc.status, str(exc))
            return
        self._send_json(res)

    def _read_body(self, limit: int) -> bytes | None:
        if self.headers.get("Transfer-Encoding"):
            self._api_error(400, "不支持分块传输")
            return None
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self._api_error(411, "缺少 Content-Length")
            return None
        try:
            length = int(length_header)
        except (TypeError, ValueError):
            self._api_error(400, "Content-Length 不合法")
            return None
        if length < 0:
            self._api_error(400, "Content-Length 不合法")
            return None
        if length > MAX_DRAIN_BYTES:
            self.close_connection = True
            self._api_error(413, "请求体太大")
            return None
        if length > limit:
            # 把还在路上的数据读掉再回 413，客户端不会因写一半被断连而报错
            self._drain(length)
            self._api_error(413, "请求体超过大小上限")
            return None
        raw = self._read_exact(length)
        if raw is None:
            self._api_error(400, "请求体不完整")
            return None
        return raw

    def _read_exact(self, length: int) -> bytes | None:
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _drain(self, length: int) -> None:
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return
            remaining -= len(chunk)

    def _read_json(self, limit: int, allow_empty: bool = False) -> dict | None:
        length_header = self.headers.get("Content-Length")
        if allow_empty and (length_header is None or length_header.strip() == "0"):
            return {}
        body = self._read_body(limit)
        if body is None:
            return None
        if not body.strip():
            if allow_empty:
                return {}
            self._api_error(400, "请求体不能为空")
            return None
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._api_error(400, "JSON 格式不对")
            return None
        if not isinstance(data, dict):
            self._api_error(400, "请求体应该是 JSON 对象")
            return None
        return data

    # ---------- T19a 文件树、预览与设计模式脚本 ----------

    def _files_request_context(self):
        """解析查询参数并汇总本次请求允许访问的目录白名单。"""
        query = parse_qs(urlsplit(self.path).query)
        session_id = ((query.get("session_id") or [""])[0] or "").strip()
        if session_id and not _SESSION_ID_RE.match(session_id):
            raise files_mod.FileAccessError(400, "会话编号格式不对")
        project_dirs: list[str] = []
        if session_id:
            conn = self._connect()
            try:
                for task in db.list_tasks(conn, session_id=session_id):
                    for key in ("base_dir", "workdir"):
                        value = str(task.get(key) or "").strip()
                        if value and value not in project_dirs:
                            project_dirs.append(value)
            finally:
                conn.close()
        try:
            cfg = cfgmod.load_config()
        except Exception:
            cfg = {}
        roots = files_mod.allowed_roots(config=cfg, project_dirs=project_dirs)
        return query, session_id, roots

    def _files_tree(self) -> None:
        try:
            query, _sid, roots = self._files_request_context()
            raw_dir = (query.get("dir") or [""])[0]
            data = files_mod.list_directory(raw_dir, roots)
        except files_mod.FileAccessError as exc:
            self._api_error(exc.status, str(exc))
            return
        except OSError as exc:
            self._api_error(500, f"读取目录失败：{exc}")
            return
        self._send_json(data)

    def _files_preview(self) -> None:
        try:
            query, session_id, roots = self._files_request_context()
            raw_path = (query.get("path") or [""])[0]
            data = files_mod.preview_file(raw_path, roots)
            if session_id and data.get("url"):
                data["url"] = data["url"] + "&session_id=" + quote(session_id, safe="")
        except files_mod.FileAccessError as exc:
            self._api_error(exc.status, str(exc))
            return
        except OSError as exc:
            self._api_error(500, f"读取文件失败：{exc}")
            return
        self._send_json(data)

    def _files_raw(self) -> None:
        try:
            query, _session_id, roots = self._files_request_context()
            raw_path = (query.get("path") or [""])[0]
            info = files_mod.read_raw(raw_path, roots)
        except files_mod.FileAccessError as exc:
            self._api_error(exc.status, str(exc))
            return
        except OSError as exc:
            self._api_error(500, f"读取文件失败：{exc}")
            return
        self._send_bytes(
            200,
            info["content_type"],
            info["data"],
            send_body=True,
            cache_control="no-store",
            extra_headers={"Content-Disposition": info["content_disposition"]},
        )

    def _files_design_script(self) -> None:
        self._send_json(
            {
                "ok": True,
                "script": files_mod.design_mode_script(),
                "message": "设计模式脚本已就绪",
            }
        )

    # ---------- T28 格式转换、PDF 编辑与打开文件 ----------

    def _convert_roots(self, session_id: str = "") -> list[Path]:
        """转换接口沿用 T19a 的白名单目录规则。"""
        project_dirs: list[str] = []
        if session_id:
            if not _SESSION_ID_RE.match(session_id):
                raise files_mod.FileAccessError(400, "会话编号格式不对")
            conn = self._connect()
            try:
                for task in db.list_tasks(conn, session_id=session_id):
                    for key in ("base_dir", "workdir"):
                        value = str(task.get(key) or "").strip()
                        if value and value not in project_dirs:
                            project_dirs.append(value)
            finally:
                conn.close()
        try:
            cfg = cfgmod.load_config()
        except Exception:
            cfg = {}
        return files_mod.allowed_roots(config=cfg, project_dirs=project_dirs)

    def _convert_upload_root(self) -> Path:
        return (cfgmod.app_dir() / "tmp" / "convert_uploads").resolve()

    def _is_convert_upload_path(self, path: Path) -> bool:
        try:
            path.resolve(strict=False).relative_to(self._convert_upload_root())
            return True
        except (OSError, RuntimeError, ValueError):
            return False

    def _convert_resolve_input(self, raw: Any, roots: list[Path]) -> Path:
        if not isinstance(raw, str) or not raw.strip():
            raise files_mod.FileAccessError(400, "缺少文件路径")
        text = raw.strip()
        # 拖拽上传到服务端临时目录的文件不是用户白名单目录，单独放行
        if "\x00" not in text and ".." not in text.replace("\\", "/").split("/"):
            try:
                p = Path(text).expanduser().resolve(strict=False)
                if p.is_file() and self._is_convert_upload_path(p):
                    return p
            except (OSError, RuntimeError, ValueError):
                pass
        return files_mod.resolve_safe_path(text, roots)

    def _convert_formats(self) -> None:
        categories: list[dict[str, Any]] = []
        for cid, spec in convert_mod.FORMATS.items():
            categories.append(
                {
                    "id": cid,
                    "label": spec.get("label", cid),
                    "exts": list(spec.get("exts") or []),
                    "engines": list(spec.get("engines") or []),
                    "description": spec.get("description", ""),
                }
            )
        targets_by_ext: dict[str, list[str]] = {}
        all_exts = list(convert_mod.ALL_EXTS)
        for src_ext in all_exts:
            targets: list[str] = []
            for dst_ext in all_exts:
                if dst_ext == src_ext:
                    continue
                try:
                    plan = convert_mod.plan_route(src_ext, dst_ext)
                except Exception:
                    plan = {}
                if plan.get("ok"):
                    targets.append(dst_ext)
            if src_ext == "pdf" and "docx" not in targets:
                targets.append("docx")
            targets_by_ext[src_ext] = targets
        ops = [
            {
                "id": op_id,
                "label": CONVERT_OP_LABELS.get(op_id, op_id),
            }
            for op_id in CONVERT_OPS
        ]
        self._send_json(
            {
                "ok": True,
                "formats": categories,
                "categories": categories,
                "formats_by_category": convert_mod.FORMATS,
                "exts": all_exts,
                "presets": convert_mod.PRESETS,
                "ops": ops,
                "targets": targets_by_ext,
                "targets_by_ext": targets_by_ext,
                "quality_levels": [
                    {"value": "高", "label": "高（文件大、清晰）"},
                    {"value": "中", "label": "中（推荐）"},
                    {"value": "低", "label": "低（最小）"},
                ],
                "dpi_options": [72, 150, 300],
                "limits": {
                    "max_files": MAX_CONVERT_FILES,
                    "max_file_bytes": MAX_CONVERT_FILE_BYTES,
                    "max_file_mb": MAX_CONVERT_FILE_BYTES // (1024 * 1024),
                },
            }
        )

    @staticmethod
    def _convert_quality_int(value: Any) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return max(1, min(100, int(value)))
        text = str(value).strip().lower()
        mapping = {
            "高": 90,
            "中": 80,
            "低": 65,
            "high": 90,
            "medium": 80,
            "low": 65,
        }
        if text in mapping:
            return mapping[text]
        try:
            return max(1, min(100, int(text)))
        except ValueError:
            return None

    @staticmethod
    def _convert_int(value: Any, default: int | None = None) -> int | None:
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return default

    def _validate_convert_request(self, data: dict) -> dict[str, Any]:
        files_raw = data.get("files")
        if not isinstance(files_raw, list):
            raise ValueError("files 必须是文件路径数组")
        if not files_raw:
            raise ValueError("至少选择一个文件")
        if len(files_raw) > MAX_CONVERT_FILES:
            raise ValueError(
                f"一次最多转换 {MAX_CONVERT_FILES} 个文件，这次选了 {len(files_raw)} 个"
            )
        session_id = data.get("session_id") or data.get("sessionId") or ""
        if not isinstance(session_id, str):
            raise ValueError("会话编号不合法")
        session_id = session_id.strip()
        roots = self._convert_roots(session_id)

        resolved_files: list[str] = []
        for raw in files_raw:
            if not isinstance(raw, str):
                raise ValueError("文件路径不合法")
            try:
                p = self._convert_resolve_input(raw, roots)
            except files_mod.FileAccessError:
                raise
            if not p.exists():
                raise ValueError(f"文件不存在：{raw}")
            if not p.is_file():
                raise ValueError(f"不是文件：{raw}")
            try:
                size = p.stat().st_size
            except OSError as exc:
                raise ValueError(f"读文件信息失败：{p.name}（{exc}）") from None
            if size > MAX_CONVERT_FILE_BYTES:
                raise files_mod.FileAccessError(
                    413,
                    f"单个文件超过 2GB 上限：{p.name}（{size} 字节）",
                )
            resolved_files.append(str(p))

        op = str(data.get("op") or "convert").strip().lower()
        if op not in CONVERT_OPS:
            raise ValueError(f"不支持的操作：{op}")

        to_raw = data.get("to")
        to = convert_mod.normalize_ext(to_raw if isinstance(to_raw, str) else "")
        if op == "convert":
            if not to:
                raise ValueError("请选择目标格式")
            if to not in convert_mod.EXT_CATEGORY:
                raise ValueError(f"不支持的目标格式：{to}")
        if not to:
            to = {
                "pdf_to_docx": "docx",
                "images_to_pdf": "pdf",
                "merge": "pdf",
                "split": "pdf",
                "delete_pages": "pdf",
                "rotate": "pdf",
                "compress": "pdf",
                "watermark": "pdf",
                "encrypt": "pdf",
                "decrypt": "pdf",
            }.get(op, "")

        out_dir_raw = data.get("out_dir")
        out_dir: str | None = None
        if out_dir_raw is not None and str(out_dir_raw).strip():
            if not isinstance(out_dir_raw, str):
                raise ValueError("输出目录必须是字符串")
            out_dir = str(
                files_mod.resolve_safe_path(out_dir_raw.strip(), roots)
            )

        preset_raw = data.get("preset")
        preset = preset_raw if isinstance(preset_raw, dict) else {}
        preset_clean: dict[str, Any] = {}
        quality = preset.get("quality")
        if quality is None:
            quality = data.get("quality")
        if quality not in (None, ""):
            preset_clean["quality"] = quality
        dpi = preset.get("dpi")
        if dpi is None:
            dpi = data.get("dpi")
        if dpi not in (None, ""):
            preset_clean["dpi"] = dpi
        pages = data.get("pages")
        if pages is None:
            pages = preset.get("pages")
        if pages not in (None, ""):
            preset_clean["pages"] = pages
            if isinstance(pages, (int, float)):
                pages = str(pages)
            elif not isinstance(pages, (str, list)):
                pages = str(pages)
        else:
            pages = None

        angle = data.get("angle")
        if angle is not None and not isinstance(angle, (int, float, str)):
            angle = str(angle)
        password = data.get("password")
        if password is not None:
            password = str(password)
        text = data.get("text")
        if text is None:
            text = data.get("watermark")
        if text is not None:
            text = str(text)

        return {
            "files": resolved_files,
            "to": to,
            "preset": preset_clean,
            "out_dir": out_dir,
            "op": op,
            "pages": pages,
            "angle": angle,
            "session_id": session_id,
            "password": password,
            "text": text,
        }

    def _convert_submit(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        try:
            request = self._validate_convert_request(data)
        except files_mod.FileAccessError as exc:
            self._api_error(exc.status, str(exc))
            return
        except ValueError as exc:
            self._api_error(400, str(exc))
            return

        job_id = "cj_" + secrets.token_hex(6)
        request["job_id"] = job_id
        job: dict[str, Any] = {
            "id": job_id,
            "job_id": job_id,
            "ok": True,
            "status": "queued",
            "status_label": "排队",
            "状态": "排队",
            "progress": 0,
            "进度": 0,
            "results": [],
            "结果列表": [],
            "error": None,
            "error_message": None,
            "elapsed": 0.0,
            "用时": 0.0,
            "created_at": time.time(),
            "op": request["op"],
            "op_label": CONVERT_OP_LABELS.get(request["op"], request["op"]),
            "to": request["to"],
            "files": list(request["files"]),
            "request": request,
            "_t0": time.monotonic(),
        }
        with self.server.convert_jobs_lock:
            self.server.convert_jobs[job_id] = job
            self.server.convert_job_order.append(job_id)
            while len(self.server.convert_job_order) > CONVERT_JOB_KEEP:
                old = self.server.convert_job_order.pop(0)
                old_job = self.server.convert_jobs.get(old)
                if old_job and old_job.get("status") in ("done", "failed"):
                    self.server.convert_jobs.pop(old, None)
        threading.Thread(
            target=self._run_convert_job,
            args=(job_id, copy.deepcopy(request)),
            daemon=True,
        ).start()
        self._send_json(
            {
                "ok": True,
                "job_id": job_id,
                "status": "queued",
                "status_label": "排队",
                "状态": "排队",
                "message": "转换任务已排队",
            }
        )

    def _convert_job_public(self, job_id: str) -> dict[str, Any] | None:
        with self.server.convert_jobs_lock:
            job = self.server.convert_jobs.get(job_id)
            if job is None:
                return None
            data = {
                k: copy.deepcopy(v)
                for k, v in job.items()
                if not k.startswith("_")
            }
        return data

    def _convert_job_get(self, job_id: str) -> None:
        data = self._convert_job_public(job_id)
        if data is None:
            self._api_error(404, "转换任务不存在")
            return
        self._send_json(data)

    def _convert_jobs_list(self) -> None:
        with self.server.convert_jobs_lock:
            ids = list(self.server.convert_job_order)[-20:][::-1]
        jobs: list[dict[str, Any]] = []
        for jid in ids:
            data = self._convert_job_public(jid)
            if data is not None:
                jobs.append(data)
        self._send_json(
            {"ok": True, "jobs": jobs, "history": jobs, "count": len(jobs)}
        )

    def _set_convert_progress(self, job_id: str, progress: int) -> None:
        with self.server.convert_jobs_lock:
            job = self.server.convert_jobs.get(job_id)
            if job is None:
                return
            p = max(0, min(100, int(progress)))
            job["progress"] = p
            job["进度"] = p
            elapsed = round(time.monotonic() - float(job.get("_t0") or time.monotonic()), 2)
            job["elapsed"] = elapsed
            job["用时"] = elapsed

    @staticmethod
    def _convert_file_result(res: dict[str, Any], src: str) -> dict[str, Any]:
        out_path = res.get("out_path")
        size_before = 0
        size_after = 0
        try:
            if src and Path(src).is_file():
                size_before = Path(src).stat().st_size
        except OSError:
            pass
        try:
            if out_path and Path(str(out_path)).is_file():
                size_after = Path(str(out_path)).stat().st_size
        except OSError:
            pass
        item = {
            "ok": bool(res.get("ok")),
            "src": src,
            "out_path": out_path,
            "out_paths": [out_path] if out_path else [],
            "error": res.get("error"),
            "size_before": size_before,
            "size_after": size_after,
        }
        for key in ("message", "note", "format", "fallback", "route", "steps"):
            if key in res and res.get(key) is not None:
                item[key] = res.get(key)
        if not item["ok"] and not item["error"]:
            item["error"] = "转换失败"
        return item

    @staticmethod
    def _pdf_result_item(res: dict[str, Any], src: str | None = None) -> dict[str, Any]:
        out_path = res.get("out_path")
        out_paths = res.get("out_paths")
        if not out_paths and out_path:
            out_paths = [out_path]
        item: dict[str, Any] = {
            "ok": bool(res.get("ok")),
            "src": src,
            "out_path": out_path,
            "out_paths": list(out_paths or []),
            "error": res.get("error"),
            "size_before": int(res.get("size_before") or 0),
            "size_after": int(res.get("size_after") or 0),
        }
        for key in ("message", "note", "format", "fallback", "quality", "warning"):
            if key in res and res.get(key) is not None:
                item[key] = res.get(key)
        if not item["ok"] and not item["error"]:
            item["error"] = "操作失败"
        return item

    def _run_convert_job(self, job_id: str, request: dict[str, Any]) -> None:
        t0 = time.monotonic()
        files = list(request.get("files") or [])
        op = request.get("op") or "convert"
        preset = request.get("preset") or {}
        out_dir = request.get("out_dir")
        pages = request.get("pages")
        if pages is None:
            pages = preset.get("pages")
        results: list[dict[str, Any]] = []
        self._set_convert_progress(job_id, 3)
        try:
            total = max(1, len(files))
            if op == "convert":
                to = str(request.get("to") or "")
                quality = self._convert_quality_int(preset.get("quality"))
                options: dict[str, Any] = {}
                if preset.get("dpi") not in (None, ""):
                    dpi = self._convert_int(preset.get("dpi"))
                    if dpi is not None:
                        options["dpi"] = dpi
                if pages not in (None, ""):
                    options["pages"] = pages
                for idx, src in enumerate(files):
                    self._set_convert_progress(
                        job_id, 5 + int(idx * 88 / total)
                    )
                    src_path = Path(src)
                    src_ext = convert_mod.normalize_ext(src_path.suffix)
                    if src_ext == "pdf" and to == "docx":
                        out_arg = (
                            Path(out_dir) / f"{src_path.stem}.docx"
                            if out_dir
                            else None
                        )
                        res = pdfedit.pdf_to_docx(src_path, out=out_arg)
                        item = self._convert_file_result(res, src)
                    else:
                        res = convert_mod.convert_file(
                            src_path,
                            to,
                            out_dir=out_dir,
                            quality=quality,
                            options=options or None,
                        )
                        item = self._convert_file_result(res, src)
                    results.append(item)
            elif op == "merge":
                first = Path(files[0])
                out_arg = (
                    Path(out_dir) / f"{first.stem}_合并.pdf" if out_dir else None
                )
                res = pdfedit.pdf_merge(files, out_arg)
                results.append(self._pdf_result_item(res, files[0]))
            elif op == "images_to_pdf":
                first = Path(files[0])
                out_arg = Path(out_dir) / f"{first.stem}.pdf" if out_dir else None
                res = pdfedit.images_to_pdf(files, out_arg)
                results.append(self._pdf_result_item(res, files[0]))
            elif op == "split":
                if pages in (None, "") or (
                    isinstance(pages, str) and not pages.strip()
                ):
                    raise pdfedit.PdfEditError(
                        "拆分需要填写页码范围，例如 1-2;3"
                    )
                for idx, src in enumerate(files):
                    self._set_convert_progress(
                        job_id, 5 + int(idx * 88 / total)
                    )
                    res = pdfedit.pdf_split(src, pages, out_dir=out_dir)
                    if res.get("ok"):
                        out_paths = list(res.get("out_paths") or [])
                        if not out_paths and res.get("out_path"):
                            out_paths = [res["out_path"]]
                        for opath in out_paths:
                            try:
                                size_after = Path(opath).stat().st_size
                            except OSError:
                                size_after = 0
                            results.append(
                                {
                                    "ok": True,
                                    "src": src,
                                    "out_path": opath,
                                    "out_paths": [opath],
                                    "error": None,
                                    "size_before": 0,
                                    "size_after": size_after,
                                }
                            )
                        if not out_paths:
                            results.append(self._pdf_result_item(res, src))
                    else:
                        results.append(self._pdf_result_item(res, src))
            elif op in ("delete_pages", "rotate", "compress", "pdf_to_docx",
                        "watermark", "encrypt", "decrypt"):
                for idx, src in enumerate(files):
                    self._set_convert_progress(
                        job_id, 5 + int(idx * 88 / total)
                    )
                    src_path = Path(src)
                    if op == "delete_pages":
                        if pages in (None, "") or (
                            isinstance(pages, str) and not pages.strip()
                        ):
                            raise pdfedit.PdfEditError(
                                "删除页需要填写页码，例如 2 或 1,3"
                            )
                        out_arg = (
                            Path(out_dir) / f"{src_path.stem}_删页.pdf"
                            if out_dir
                            else None
                        )
                        res = pdfedit.pdf_delete_pages(src_path, pages, out_arg)
                        item = self._pdf_result_item(res, src)
                    elif op == "rotate":
                        angle = request.get("angle")
                        if angle in (None, ""):
                            angle = 90
                        out_arg = (
                            Path(out_dir) / f"{src_path.stem}_旋转.pdf"
                            if out_dir
                            else None
                        )
                        res = pdfedit.pdf_rotate(src_path, pages, angle, out_arg)
                        item = self._pdf_result_item(res, src)
                    elif op == "compress":
                        quality_value = (
                            preset.get("quality")
                            if preset.get("quality") not in (None, "")
                            else "中"
                        )
                        out_arg = (
                            Path(out_dir) / f"{src_path.stem}_压缩.pdf"
                            if out_dir
                            else None
                        )
                        res = pdfedit.pdf_compress(
                            src_path, quality_value, out_arg
                        )
                        item = self._pdf_result_item(res, src)
                    elif op == "pdf_to_docx":
                        out_arg = (
                            Path(out_dir) / f"{src_path.stem}.docx"
                            if out_dir
                            else None
                        )
                        res = pdfedit.pdf_to_docx(src_path, out=out_arg)
                        item = self._convert_file_result(res, src)
                        if res.get("ok") is False:
                            item.update(
                                {
                                    "size_before": res.get("size_before", 0),
                                    "size_after": 0,
                                }
                            )
                    elif op == "watermark":
                        out_arg = (
                            Path(out_dir) / f"{src_path.stem}_水印.pdf"
                            if out_dir
                            else None
                        )
                        res = pdfedit.pdf_watermark(
                            src_path, request.get("text") or "", out_arg
                        )
                        item = self._pdf_result_item(res, src)
                    elif op == "encrypt":
                        out_arg = (
                            Path(out_dir) / f"{src_path.stem}_加密.pdf"
                            if out_dir
                            else None
                        )
                        res = pdfedit.pdf_encrypt(
                            src_path, request.get("password") or "", out_arg
                        )
                        item = self._pdf_result_item(res, src)
                    else:  # decrypt
                        out_arg = (
                            Path(out_dir) / f"{src_path.stem}_去密码.pdf"
                            if out_dir
                            else None
                        )
                        res = pdfedit.pdf_decrypt(
                            src_path, request.get("password") or "", out_arg
                        )
                        item = self._pdf_result_item(res, src)
                    results.append(item)
            else:
                raise pdfedit.PdfEditError(f"不支持的操作：{op}")
        except Exception as exc:
            msg = str(exc).strip() or "转换失败"
            if not re.search(r"[一-鿿]", msg):
                msg = "转换失败：" + msg
            src_label = files[0] if files else None
            results.append(
                {
                    "ok": False,
                    "src": src_label,
                    "out_path": None,
                    "out_paths": [],
                    "error": msg,
                    "size_before": 0,
                    "size_after": 0,
                }
            )

        elapsed = round(time.monotonic() - t0, 2)
        failed = [r for r in results if not r.get("ok")]
        with self.server.convert_jobs_lock:
            job = self.server.convert_jobs.get(job_id)
            if job is not None:
                job["results"] = results
                job["结果列表"] = results
                job["progress"] = 100
                job["进度"] = 100
                job["elapsed"] = elapsed
                job["用时"] = elapsed
                if failed:
                    err = failed[0].get("error") or "转换失败"
                    job["status"] = "failed"
                    job["status_label"] = "失败"
                    job["状态"] = "失败"
                    job["error"] = err
                    job["error_message"] = err
                else:
                    job["status"] = "done"
                    job["status_label"] = "完成"
                    job["状态"] = "完成"
                    job["error"] = None
                    job["error_message"] = None
        # 清理拖拽上传的临时源文件
        for src in files:
            try:
                p = Path(src)
                if self._is_convert_upload_path(p) and p.is_file():
                    p.unlink()
                    parent = p.parent
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
            except OSError:
                pass

    def _convert_upload(self) -> None:
        content_type = str(self.headers.get("Content-Type") or "")
        if "multipart/form-data" not in content_type.lower():
            self._api_error(400, "上传格式不对，请用 multipart/form-data")
            return
        body = self._read_body(MAX_DRAIN_BYTES)
        if body is None:
            return
        try:
            parts = _parse_multipart_form(content_type, body)
        except ValueError as exc:
            self._api_error(400, f"上传内容解析失败：{exc}")
            return
        upload_root = self._convert_upload_root()
        batch_dir = upload_root / ("u_" + uuid.uuid4().hex)
        saved: list[str] = []
        reserved: set[str] = set()
        try:
            for part in parts:
                filename = part.get("filename")
                if not filename:
                    continue
                if len(saved) >= MAX_CONVERT_FILES:
                    raise ValueError(
                        f"一次最多转换 {MAX_CONVERT_FILES} 个文件"
                    )
                try:
                    safe_name = clean_attachment_name(Path(str(filename)).name)
                except ValueError:
                    safe_name = "文件"
                data = part.get("data") or b""
                if len(data) > MAX_CONVERT_FILE_BYTES:
                    raise ValueError(f"单个文件超过 2GB 上限：{safe_name}")
                batch_dir.mkdir(parents=True, exist_ok=True)
                candidate = batch_dir / safe_name
                n = 1
                while candidate.exists() or str(candidate).lower() in reserved:
                    candidate = batch_dir / f"{Path(safe_name).stem}_{n}{Path(safe_name).suffix}"
                    n += 1
                reserved.add(str(candidate).lower())
                candidate.write_bytes(data)
                saved.append(str(candidate.resolve()))
            if not saved:
                raise ValueError("没有选择要转换的文件")
        except Exception as exc:
            try:
                if batch_dir.exists():
                    import shutil as _shutil

                    _shutil.rmtree(batch_dir, ignore_errors=True)
            except Exception:
                pass
            self._api_error(400, str(exc))
            return
        try:
            cfg = cfgmod.load_config()
            dirs = cfg.get("dirs") if isinstance(cfg.get("dirs"), dict) else {}
            work_dir = str(dirs.get("work_dir") or "").strip()
            default_out = Path(work_dir).expanduser() if work_dir else (Path.home() / "Downloads")
            default_out.mkdir(parents=True, exist_ok=True)
        except Exception:
            default_out = Path.home() / "Downloads"
        self._send_json(
            {
                "ok": True,
                "files": saved,
                "default_out_dir": str(default_out),
                "message": f"已接收 {len(saved)} 个文件",
            }
        )

    def _files_open(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        raw_path = data.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            self._api_error(400, "缺少文件路径")
            return
        session_id = str(data.get("session_id") or "").strip()
        try:
            roots = self._convert_roots(session_id)
            path = files_mod.resolve_safe_path(raw_path.strip(), roots)
        except files_mod.FileAccessError as exc:
            self._api_error(exc.status, str(exc))
            return
        mode = str(data.get("mode") or "").strip().lower()
        want_folder = mode in ("folder", "dir", "reveal") or bool(data.get("reveal"))
        if want_folder:
            target = path if path.is_dir() else path.parent
        else:
            target = path
        if not target.exists():
            self._api_error(404, "文件不存在")
            return
        try:
            if os.name == "nt":
                if target.is_dir():
                    subprocess.Popen(
                        ["explorer", str(target)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        shell=False,
                    )
                else:
                    starter = getattr(os, "startfile", None)
                    if callable(starter):
                        starter(str(target))
                    else:
                        subprocess.Popen(
                            ["explorer", str(target)],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            shell=False,
                        )
            elif sys.platform == "darwin":
                subprocess.Popen(
                    ["open", str(target)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                )
            else:
                subprocess.Popen(
                    ["xdg-open", str(target)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                )
        except Exception as exc:
            self._api_error(500, f"打开文件失败：{exc}")
            return
        label = "已打开所在文件夹" if target.is_dir() else "已打开文件"
        self._send_json({"ok": True, "path": str(target), "message": label})

    # ---------- T19b 电脑操作 ----------

    def _computer_status(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        want_id = ((query.get("task_id") or [""])[0] or "").strip()
        if len(want_id) > 64 or "\x00" in want_id:
            self._api_error(400, "任务编号不合法")
            return
        conn = self._connect()
        try:
            all_tasks = db.list_tasks(conn)
            if want_id:
                target = next((t for t in all_tasks if t.get("id") == want_id), None)
                if not target:
                    self._api_error(404, "任务不存在")
                    return
            active = [
                t
                for t in all_tasks
                if t.get("status") in ("running", "queued", "waiting_confirm")
            ]
            chosen: list[dict] = []
            seen_ids: set[str] = set()
            for t in active + all_tasks:
                tid = str(t.get("id") or "")
                if tid in seen_ids:
                    continue
                seen_ids.add(tid)
                chosen.append(t)
                if len(chosen) >= 8:
                    break
            if want_id and target is not None:
                chosen = [target] + [t for t in chosen if t.get("id") != want_id]
            if want_id:
                selected = target
            else:
                selected = next(
                    (
                        t
                        for t in chosen
                        if t.get("status") in ("running", "queued", "waiting_confirm")
                    ),
                    chosen[0] if chosen else None,
                )
            tasks_payload: list[dict] = []
            for t in chosen:
                steps = [
                    self._computer_step_public(step)
                    for step in db.list_steps(conn, t["id"])
                ]
                tasks_payload.append(
                    {
                        "id": t.get("id") or "",
                        "title": t.get("title") or "",
                        "prompt": t.get("prompt") or "",
                        "status": t.get("status") or "",
                        "status_label": executor.status_label(t.get("status") or ""),
                        "created_at": t.get("created_at") or 0,
                        "updated_at": t.get("finished_at") or t.get("started_at") or t.get("created_at") or 0,
                        "steps": steps,
                    }
                )
            selected_payload = next(
                (p for p in tasks_payload if p["id"] == (selected or {}).get("id")),
                None,
            )
            waiting = next(
                (t for t in all_tasks if t.get("status") == "waiting_confirm"), None
            )
            pending_confirm = None
            if waiting is not None:
                meta = waiting.get("meta") if isinstance(waiting.get("meta"), dict) else {}
                raw_pending = meta.get("pending_confirm")
                pending_confirm = {
                    "task_id": waiting.get("id") or "",
                    "task_title": waiting.get("title") or "",
                    "status": "waiting_confirm",
                    "status_label": executor.status_label("waiting_confirm"),
                }
                if isinstance(raw_pending, dict):
                    pending_confirm.update(raw_pending)
                if not pending_confirm.get("command"):
                    # 老记录兜底：显示任务提示词
                    pending_confirm["command"] = waiting.get("prompt") or ""
        finally:
            conn.close()
        self._send_json(
            {
                "ok": True,
                "message": "电脑操作状态已加载",
                "confirm_enabled": safety.confirm_enabled(),
                "danger_confirm_hint": safety.DANGER_CONFIRM_HINT,
                "dangerous_patterns": safety.patterns_info(),
                "tasks": tasks_payload,
                "task": selected_payload,
                "steps": selected_payload["steps"] if selected_payload else [],
                "pending_confirm": pending_confirm,
            }
        )

    def _computer_step_public(self, step: dict) -> dict:
        ts = int(step.get("ts") or 0)
        time_text = ""
        if ts:
            try:
                time_text = datetime.fromtimestamp(ts / 1000.0).strftime("%H:%M:%S")
            except (OSError, ValueError, OverflowError):
                time_text = ""
        status = str(step.get("status") or "running")
        labels = {
            "running": "执行中",
            "done": "完成",
            "error": "失败",
            "stopped": "已停止",
            "waiting": "等待确认",
        }
        return {
            "id": step.get("id"),
            "idx": step.get("idx") or 0,
            "ts": ts,
            "time": time_text,
            "tool": step.get("tool") or "",
            "kind": step.get("kind") or "",
            "action": step.get("action") or "",
            "command": step.get("detail") or "",
            "status": status,
            "status_label": labels.get(status, status),
            "output": str(step.get("summary") or "")[:300],
        }

    def _computer_setting_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        if "confirm_dangerous" not in data:
            self._api_error(400, "缺少 confirm_dangerous 字段")
            return
        value = data.get("confirm_dangerous")
        if not isinstance(value, bool):
            self._api_error(400, "confirm_dangerous 必须是布尔值")
            return
        try:
            enabled = safety.set_confirm_enabled(value)
        except Exception as exc:
            self._api_error(500, f"保存高危确认设置失败：{exc}")
            return
        self._send_json(
            {
                "ok": True,
                "confirm_enabled": enabled,
                "message": "已开启高危命令确认" if enabled else "已关闭高危命令确认",
            }
        )

    # ---------- T19b 语音转写 ----------

    def _voice_transcribe(self) -> None:
        content_type = str(self.headers.get("Content-Type") or "")
        body = self._read_body(TRANSCRIBE_BODY_LIMIT)
        if body is None:
            return
        low = content_type.lower()
        audio = b""
        filename = "audio.webm"
        if "multipart/form-data" in low:
            try:
                parts = _parse_multipart_form(content_type, body)
            except ValueError as exc:
                self._api_error(400, str(exc))
                return
            file_part = None
            for part in parts:
                if part.get("filename") or part.get("name") in ("file", "audio", "voice"):
                    if part.get("data"):
                        file_part = part
                        break
            if file_part is None:
                self._api_error(400, "缺少音频文件")
                return
            audio = file_part.get("data") or b""
            if file_part.get("filename"):
                filename = str(file_part["filename"])
        elif "application/json" in low or (not low and body.strip().startswith(b"{")):
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._api_error(400, "JSON 格式不对")
                return
            if not isinstance(data, dict):
                self._api_error(400, "请求体应该是 JSON 对象")
                return
            raw_audio = None
            for key in ("audio_base64", "audio", "data", "file_base64", "base64", "file"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    raw_audio = value.strip()
                    break
            if not raw_audio:
                self._api_error(400, "缺少音频数据（audio_base64）")
                return
            if raw_audio.startswith("data:") and "," in raw_audio:
                raw_audio = raw_audio.split(",", 1)[1]
            try:
                cleaned = "".join(raw_audio.split())
                audio = base64.b64decode(cleaned, validate=True)
            except (binascii.Error, ValueError):
                self._api_error(400, "音频数据不是合法的 base64")
                return
            name_value = data.get("filename") or data.get("name")
            if isinstance(name_value, str) and name_value.strip():
                filename = name_value.strip()
        else:
            self._api_error(400, "请求格式不支持：请用 multipart/form-data 或 JSON base64")
            return
        if not audio:
            self._api_error(400, "录音是空的，请重新录一次")
            return
        if len(audio) > TRANSCRIBE_MAX_BYTES:
            self._api_error(413, "音频文件太大，最大 10MB")
            return
        result = voice.transcribe_audio(audio, str(filename)[:200])
        self._send_json(result)

    # ---------- T47 回复语音播报 ----------

    def _speech_play(self) -> None:
        """把清理后的回复交给系统 TTS 念；后台起进程，接口立刻返回。"""
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        if "text" not in data:
            self._api_error(400, "缺少要播报的文本 text")
            return
        text = data.get("text")
        if not isinstance(text, str):
            self._api_error(400, "要播报的文本必须是字符串")
            return
        message_id = data.get("message_id", "")
        if message_id is None:
            message_id = ""
        if not isinstance(message_id, str):
            self._api_error(400, "message_id 必须是字符串")
            return
        try:
            result = speech.play_text(text, message_id=message_id)
        except speech.NoTTSError as exc:
            self._api_error(400, str(exc))
            return
        except ValueError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"语音播报启动失败：{exc}")
            return
        self._send_json(result)

    def _speech_stop(self) -> None:
        """停止当前播报；没在播报也返回成功（幂等）。"""
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        try:
            stopped = speech.stop()
        except Exception as exc:
            self._api_error(500, f"停止播报失败：{exc}")
            return
        self._send_json(
            {
                "ok": True,
                "playing": False,
                "stopped": bool(stopped),
                "message": "已停止播报" if stopped else "当前没有在播报",
            }
        )

    # ---------- T19b 安卓模拟器 ----------

    def _android_devices(self) -> None:
        try:
            data = android.list_devices()
        except android.AndroidError as exc:
            self._api_error(exc.status, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"读取安卓设备失败：{exc}")
            return
        self._send_json(data)

    def _android_screen(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        serial = (query.get("serial") or [""])[0]
        try:
            data = android.screenshot(serial)
        except android.AndroidError as exc:
            self._api_error(exc.status, str(exc))
            return
        except OSError as exc:
            self._api_error(500, f"截屏失败：{exc}")
            return
        self._send_bytes(
            200,
            "image/png",
            data,
            send_body=True,
            cache_control="no-store",
        )

    def _android_tap(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        try:
            result = android.tap(data.get("serial"), data.get("x"), data.get("y"))
        except android.AndroidError as exc:
            self._api_error(exc.status, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"点击失败：{exc}")
            return
        self._send_json(result)

    def _android_key(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        try:
            result = android.key(data.get("serial"), data.get("key"))
        except android.AndroidError as exc:
            self._api_error(exc.status, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"发送按键失败：{exc}")
            return
        self._send_json(result)

    # ---------- T20 首次向导与升级检查 ----------

    def _load_cfg_or_error(self):
        """读配置；配置坏了回中文 500 而不是让请求线程抛异常。"""
        try:
            return cfgmod.load_config()
        except cfgmod.ConfigError as exc:
            self._api_error(500, str(exc))
            return None

    def _wizard_state(self) -> None:
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        self._send_json(wizard.get_state(cfg))

    def _wizard_step(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            result = wizard.save_step(cfg, data)
        except wizard.WizardError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"保存向导步骤失败：{exc}")
            return
        self._send_json(result)

    def _wizard_detect_clis(self) -> None:
        # 兼容空请求体
        length = self.headers.get("Content-Length")
        if length not in (None, "0"):
            data = self._read_json(self._json_body_limit(), allow_empty=True)
            if data is None:
                return
        try:
            result = wizard.detect_clis()
        except Exception as exc:
            self._api_error(500, f"检测本机工具失败：{exc}")
            return
        self._send_json(result)

    def _wizard_test_key(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            result = wizard.test_provider_key(cfg=cfg, data=data)
        except Exception as exc:  # 兜底：连通测试接口绝不抛错
            result = {
                "ok": False,
                "message": f"连接失败：发生了未知错误（{type(exc).__name__}）",
                "status": None,
                "url": "",
            }
        self._send_json(result)

    def _wizard_finish(self) -> None:
        length = self.headers.get("Content-Length")
        if length not in (None, "0"):
            data = self._read_json(self._json_body_limit(), allow_empty=True)
            if data is None:
                return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            result = wizard.finish(cfg)
        except wizard.WizardError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"完成首次向导失败：{exc}")
            return
        self._send_json(result)

    def _wizard_browse(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        raw_path = data.get("path") if isinstance(data, dict) else ""
        if raw_path is not None and not isinstance(raw_path, str):
            self._api_error(400, "目录必须是字符串")
            return
        try:
            result = wizard.list_dirs(raw_path or "")
        except wizard.WizardError as exc:
            self._api_error(400, str(exc))
            return
        self._send_json(result)

    def _update_check(self) -> None:
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        # check_update 自身保证不抛错，这里再兜一层
        try:
            result = updates.check_update(cfg)
        except Exception as exc:
            result = {
                "ok": True,
                "has_update": False,
                "current": __version__,
                "latest": "",
                "notes": "",
                "url": "",
                "message": f"检查更新失败：发生了未知错误（{type(exc).__name__}）",
            }
        self._send_json(result)

    def _update_config_get(self) -> None:
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        url = updates.get_update_url(cfg)
        self._send_json(
            {
                "ok": True,
                "url": url,
                "current": __version__,
                "message": "更新地址已配置" if url else "还没配置更新地址",
            }
        )

    def _update_config_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        url = data.get("url") if "url" in data else data.get("update_url", "")
        try:
            result = updates.set_update_url(cfg, url)
        except ValueError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"保存更新地址失败：{exc}")
            return
        self._send_json(result)

    # ---------- T29 设置页「智能体与模型」 ----------

    def _agent_settings_get(self) -> None:
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            result = agent_settings.get_settings(cfg)
        except Exception as exc:
            self._api_error(500, f"读取智能体与模型设置失败：{exc}")
            return
        self._send_json(result)

    def _agent_cli_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            result = agent_settings.set_default_cli(str(data.get("id") or ""), cfg)
        except agent_settings.AgentSettingsError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"切换默认命令行 AI 失败：{exc}")
            return
        self._send_json(result)

    def _agent_provider_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        pid = data.get("id")
        if not isinstance(pid, str) or not pid.strip():
            self._api_error(400, "缺少供应商编号 id")
            return
        try:
            result = agent_settings.set_default_provider(pid, cfg)
        except agent_settings.AgentSettingsError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"切换默认模型供应商失败：{exc}")
            return
        self._send_json(result)

    def _agent_provider_key_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        pid = data.get("id")
        if not isinstance(pid, str) or not pid.strip():
            self._api_error(400, "缺少供应商编号 id")
            return
        api_key = data.get("api_key", data.get("key", ""))
        try:
            result = agent_settings.save_provider_key(pid, api_key, cfg)
        except agent_settings.AgentSettingsError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:
            # 不把异常详情里的任何输入（可能是 Key）带进返回
            self._api_error(500, f"保存 API Key 失败：{type(exc).__name__}")
            return
        self._send_json(result)

    def _agent_provider_test_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        pid = data.get("id")
        if not isinstance(pid, str) or not pid.strip():
            self._api_error(400, "缺少供应商编号 id")
            return
        try:
            result = agent_settings.test_provider(pid, cfg)
        except agent_settings.AgentSettingsError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:  # 兜底：连通测试接口绝不抛错
            result = {
                "ok": False,
                "message": f"连接失败：发生了未知错误（{type(exc).__name__}）",
                "provider": pid.strip().lower(),
                "status": None,
                "url": "",
            }
        self._send_json(result)

    # ---------- T48 MCP 服务器 ----------

    @staticmethod
    def _mcp_parse_args(raw) -> list:
        """参数接受 JSON 数组字符串或列表，统一转成字符串列表。"""
        if raw is None:
            return []
        if isinstance(raw, str):
            value = raw.strip()
            if not value:
                return []
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError) as exc:
                raise ValueError('参数必须是 JSON 数组，例如 ["--port", "3000"]') from exc
        elif isinstance(raw, (list, tuple)):
            parsed = list(raw)
        else:
            raise ValueError("参数必须是 JSON 数组")
        if not isinstance(parsed, list):
            raise ValueError("参数必须是 JSON 数组")
        if len(parsed) > 200:
            raise ValueError("参数太多了（最多 200 个）")
        out: list[str] = []
        for item in parsed:
            if isinstance(item, (dict, list)):
                raise ValueError("参数里的每一项都必须是字符串或数字")
            text = str(item)
            if "\x00" in text:
                raise ValueError("参数不合法")
            out.append(text)
        return out

    @staticmethod
    def _mcp_parse_env(raw) -> dict:
        """环境变量接受 JSON 对象字符串或字典。"""
        if raw is None:
            return {}
        if isinstance(raw, str):
            value = raw.strip()
            if not value:
                return {}
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError) as exc:
                raise ValueError('环境变量必须是 JSON 对象，例如 {"KEY": "VALUE"}') from exc
        elif isinstance(raw, dict):
            parsed = dict(raw)
        else:
            raise ValueError("环境变量必须是 JSON 对象")
        if not isinstance(parsed, dict):
            raise ValueError("环境变量必须是 JSON 对象")
        if len(parsed) > 200:
            raise ValueError("环境变量太多了（最多 200 个）")
        out: dict = {}
        for key, value in parsed.items():
            name = str(key or "").strip()
            if not name or "\x00" in name or "=" in name:
                raise ValueError("环境变量名字不合法")
            text = "" if value is None else str(value)
            if "\x00" in text:
                raise ValueError("环境变量值不合法")
            out[name] = text
        return out

    @staticmethod
    def _mcp_parse_enabled(raw, default: bool = True) -> bool:
        if raw is None:
            return default
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return raw != 0
        if isinstance(raw, str):
            lower = raw.strip().lower()
            if lower in ("1", "true", "yes", "on", "是", "启用"):
                return True
            if lower in ("0", "false", "no", "off", "否", "停用", ""):
                return False
            raise ValueError("启用开关必须是 true 或 false")
        return bool(raw)

    def _mcp_build_fields(self, data: dict, existing: dict | None) -> dict:
        """校验并整理 MCP 服务器字段；existing 不为空时按局部更新处理。"""
        merged: dict = {}
        if existing:
            merged.update(
                {
                    "name": existing.get("name") or "",
                    "transport": existing.get("transport") or "stdio",
                    "command": existing.get("command") or "",
                    "args": list(existing.get("args") or []),
                    "env": dict(existing.get("env") or {}),
                    "url": existing.get("url") or "",
                    "enabled": bool(existing.get("enabled")),
                }
            )
        if "name" in data or existing is None:
            raw_name = data.get("name")
            if not isinstance(raw_name, str):
                raise ValueError("MCP 服务器名字必须是字符串")
            name = raw_name.strip()
            if not name:
                raise ValueError("MCP 服务器名字不能为空")
            if len(name) > 100 or "\x00" in name:
                raise ValueError("MCP 服务器名字不合法（太长或包含空字节）")
            merged["name"] = name
        if "transport" in data or existing is None:
            raw_transport = data.get("transport", "stdio")
            if raw_transport is None:
                raw_transport = "stdio"
            if not isinstance(raw_transport, str):
                raise ValueError("传输方式必须是字符串")
            transport = raw_transport.strip().lower() or "stdio"
            if transport not in ("stdio", "http"):
                raise ValueError("传输方式只能是 stdio 或 http")
            merged["transport"] = transport
        if "command" in data or existing is None:
            raw_command = data.get("command", "")
            if raw_command is None:
                raw_command = ""
            if not isinstance(raw_command, str):
                raise ValueError("命令必须是字符串")
            command = raw_command.strip()
            if len(command) > 4000 or "\x00" in command:
                raise ValueError("命令不合法")
            merged["command"] = command
        if "args" in data or existing is None:
            merged["args"] = self._mcp_parse_args(data.get("args"))
        if "env" in data or existing is None:
            merged["env"] = self._mcp_parse_env(data.get("env"))
        if "url" in data or existing is None:
            raw_url = data.get("url", "")
            if raw_url is None:
                raw_url = ""
            if not isinstance(raw_url, str):
                raise ValueError("URL 必须是字符串")
            url = raw_url.strip()
            if len(url) > 2000 or "\x00" in url:
                raise ValueError("URL 不合法")
            merged["url"] = url
        if "enabled" in data or existing is None:
            default_enabled = True if existing is None else bool(existing.get("enabled"))
            merged["enabled"] = self._mcp_parse_enabled(
                data.get("enabled", default_enabled), default_enabled
            )
        if merged["transport"] == "stdio" and not merged.get("command"):
            raise ValueError("stdio 类型必须填写命令（command）")
        if merged["transport"] == "http":
            url = str(merged.get("url") or "")
            parsed_url = urlsplit(url)
            if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
                raise ValueError("HTTP 类型的 URL 要以 http:// 或 https:// 开头并包含主机名")
        return merged

    def _mcp_list_servers(self) -> None:
        conn = self._connect()
        try:
            servers = db.list_mcp_servers(conn)
        except Exception as exc:
            self._api_error(500, f"读取 MCP 服务器列表失败：{exc}")
            return
        finally:
            conn.close()
        items: list[dict] = []
        for server in servers:
            tool_count = 0
            error = ""
            if server.get("enabled"):
                try:
                    tools = mcp_client.list_tools(server)
                    tool_count = len(tools)
                except Exception as exc:  # 单个服务器连不上不影响整张列表
                    error = str(exc) or "连接失败"
            items.append(mcp_client.public_server(server, tool_count=tool_count, error=error))
        self._send_json({"ok": True, "servers": items, "items": items})

    def _mcp_create_server(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        try:
            fields = self._mcp_build_fields(data, None)
        except ValueError as exc:
            self._api_error(400, str(exc))
            return
        conn = self._connect()
        try:
            sid = db.create_mcp_server(
                conn,
                fields["name"],
                fields["transport"],
                fields["command"],
                fields["args"],
                fields["env"],
                fields["url"],
                fields["enabled"],
            )
            server = db.get_mcp_server(conn, sid)
        except ValueError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"新建 MCP 服务器失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        mcp_client.invalidate_server(sid)
        item = mcp_client.public_server(server or {"id": sid, **fields}, tool_count=0)
        self._send_json({"ok": True, "id": sid, "server": item})

    def _mcp_patch_server(self, server_id: str) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        conn = self._connect()
        try:
            existing = db.get_mcp_server(conn, server_id)
            if not existing:
                self._api_error(404, "MCP 服务器不存在")
                return
            try:
                fields = self._mcp_build_fields(data, existing)
            except ValueError as exc:
                self._api_error(400, str(exc))
                return
            try:
                db.update_mcp_server(
                    conn,
                    server_id,
                    name=fields["name"],
                    transport=fields["transport"],
                    command=fields["command"],
                    args=fields["args"],
                    env=fields["env"],
                    url=fields["url"],
                    enabled=fields["enabled"],
                )
            except ValueError as exc:
                self._api_error(400, str(exc))
                return
            server = db.get_mcp_server(conn, server_id)
        except Exception as exc:
            self._api_error(500, f"更新 MCP 服务器失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        mcp_client.invalidate_server(server_id)
        item = mcp_client.public_server(server or {}, tool_count=0)
        self._send_json({"ok": True, "server": item})

    def _mcp_delete_server(self, server_id: str) -> None:
        conn = self._connect()
        try:
            deleted = db.delete_mcp_server(conn, server_id)
        except Exception as exc:
            self._api_error(500, f"删除 MCP 服务器失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        if not deleted:
            self._api_error(404, "MCP 服务器不存在")
            return
        mcp_client.invalidate_server(server_id)
        self._send_json({"ok": True, "deleted_id": server_id})

    def _mcp_test_server(self, server_id: str) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        conn = self._connect()
        try:
            server = db.get_mcp_server(conn, server_id)
        finally:
            conn.close()
        if not server:
            self._api_error(404, "MCP 服务器不存在")
            return
        result = mcp_client.test_server(server)
        result["server_id"] = server_id
        self._send_json(result)

    # ---------- T51 插件库 ----------

    def _plugins_dir(self) -> Path:
        configured = getattr(self.server, "plugins_dir", None)
        return Path(configured) if configured else (cfgmod.app_dir() / "plugins")

    def _plugin_source_from_body(self, data: dict) -> str:
        raw = data.get("source")
        if not isinstance(raw, str) or not raw.strip():
            raise plugins.PluginError("请填写插件地址、本地路径或插件源里的插件 id")
        return raw.strip()

    def _plugins_list(self) -> None:
        conn = self._connect()
        try:
            items = plugins.list_plugins(conn)
        except Exception as exc:
            self._api_error(500, f"读取插件列表失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "plugins": items, "items": items})

    def _plugins_inspect(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        try:
            source = self._plugin_source_from_body(data)
        except plugins.PluginError as exc:
            self._api_error(exc.status, exc.message)
            return
        conn = self._connect()
        try:
            preview = plugins.inspect_source(conn, source)
        except plugins.PluginError as exc:
            self._api_error(exc.status, exc.message)
            return
        except Exception as exc:
            self._api_error(500, f"检查插件失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "plugin": preview, "item": preview})

    def _plugins_install(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        try:
            source = self._plugin_source_from_body(data)
        except plugins.PluginError as exc:
            self._api_error(exc.status, exc.message)
            return
        conn = self._connect()
        try:
            item = plugins.install_plugin(conn, source, self._plugins_dir())
        except plugins.PluginError as exc:
            self._api_error(exc.status, exc.message)
            return
        except Exception as exc:
            self._api_error(500, f"安装插件失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "plugin": item, "item": item}, status=201)

    def _plugins_set_enabled(self, plugin_id: str, enabled: bool) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        conn = self._connect()
        try:
            item = plugins.set_plugin_enabled(conn, plugin_id, enabled)
        except Exception as exc:
            self._api_error(500, f"切换插件状态失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        if item is None:
            self._api_error(404, "插件不存在")
            return
        self._send_json({"ok": True, "plugin": item, "item": item})

    def _plugins_delete(self, plugin_id: str) -> None:
        conn = self._connect()
        try:
            deleted = plugins.uninstall_plugin(conn, plugin_id, self._plugins_dir())
        except Exception as exc:
            self._api_error(500, f"卸载插件失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        if not deleted:
            self._api_error(404, "插件不存在")
            return
        self._send_json({"ok": True, "deleted_id": plugin_id})

    def _plugin_sources_get(self) -> None:
        conn = self._connect()
        try:
            catalog = plugins.source_catalog(conn)
        except Exception as exc:
            self._api_error(500, f"读取插件源失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        self._send_json(
            {
                "ok": True,
                "sources": catalog["sources"],
                "items": catalog["items"],
                "plugins": catalog["items"],
            }
        )

    def _plugin_sources_add(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        raw_url = data.get("url")
        if not isinstance(raw_url, str):
            self._api_error(400, "请填写插件源地址（一个 JSON 索引 URL）")
            return
        conn = self._connect()
        try:
            item = plugins.add_source(conn, raw_url)
        except plugins.PluginError as exc:
            self._api_error(exc.status, exc.message)
            return
        except Exception as exc:
            self._api_error(500, f"添加插件源失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        self._send_json(
            {"ok": True, "source": item, "item": item, "id": item.get("id", "")},
            status=201,
        )

    def _plugin_sources_delete(self, source_id: str = "") -> None:
        sid = str(source_id or "").strip()
        if not sid:
            query = parse_qs(urlsplit(self.path).query)
            sid = ((query.get("id") or [""])[0] or "").strip()
        if not sid:
            data = self._read_json(self._json_body_limit(), allow_empty=True)
            if data is None:
                return
            raw = data.get("id")
            sid = raw.strip() if isinstance(raw, str) else ""
        if not sid:
            self._api_error(400, "缺少插件源 id")
            return
        conn = self._connect()
        try:
            deleted = plugins.delete_source(conn, sid)
        except Exception as exc:
            self._api_error(500, f"删除插件源失败：{type(exc).__name__}")
            return
        finally:
            conn.close()
        if not deleted:
            self._api_error(404, "插件源不存在")
            return
        self._send_json({"ok": True, "deleted_id": sid})

    # ---------- T30 多智能体 ----------

    def _agents_list_get(self) -> None:
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            agents.ensure_agents(cfg, save=True)
            conn = self._connect()
            try:
                tasks = db.list_tasks(conn)
            finally:
                conn.close()
            items = agents.list_agents_public(cfg, tasks)
            self._send_json(
                {
                    "ok": True,
                    "default_id": agents.default_agent_id(cfg),
                    "items": items,
                }
            )
        except Exception as exc:
            self._api_error(500, f"读取智能体列表失败：{exc}")

    def _agents_candidates_get(self) -> None:
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            items = agents.list_candidates(cfg)
        except Exception as exc:
            self._api_error(500, f"读取候选 CLI 列表失败：{exc}")
            return
        self._send_json({"ok": True, "items": items})

    def _agent_create_post(self) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            agent = agents.create_agent(cfg, data, db_path=self._db_path())
        except agents.AgentError as exc:
            self._api_error(exc.status, str(exc))
            return
        except Exception as exc:
            # 异常详情里可能带请求内容（含 Key），只回类型名
            self._api_error(500, f"创建智能体失败：{type(exc).__name__}")
            return
        item = agents.agent_public(cfg, agent, detail=True)
        self._send_json({"ok": True, "agent": item})

    def _agent_patch(self, agent_id: str) -> None:
        data = self._read_json(self._json_body_limit())
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            agent = agents.update_agent(cfg, agent_id, data, db_path=self._db_path())
        except agents.AgentError as exc:
            self._api_error(exc.status, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"更新智能体失败：{type(exc).__name__}")
            return
        item = agents.agent_public(cfg, agent, detail=True)
        self._send_json({"ok": True, "agent": item})

    def _agent_delete(self, agent_id: str) -> None:
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            result = agents.delete_agent(cfg, agent_id)
        except agents.AgentError as exc:
            self._api_error(exc.status, str(exc))
            return
        except Exception as exc:
            self._api_error(500, f"删除智能体失败：{type(exc).__name__}")
            return
        self._send_json(result)

    def _agent_test_post(self, agent_id: str) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        cfg = self._load_cfg_or_error()
        if cfg is None:
            return
        try:
            result = agents.test_agent(cfg, agent_id)
        except agents.AgentError as exc:
            self._api_error(exc.status, str(exc))
            return
        except Exception as exc:  # 兜底：连通测试接口绝不抛错，也不带出 Key
            result = {
                "ok": False,
                "message": f"连接失败：发生了未知错误（{type(exc).__name__}）",
            }
        self._send_json(result)

    # ---------- T23「看懂它」：纯静态分析接口 ----------

    def _understand_run(self) -> None:
        data = self._read_json(self._json_body_limit(), allow_empty=True)
        if data is None:
            return
        if data.get("authorized") is not True:
            self._api_error(400, "需要先勾选授权确认")
            return
        target = data.get("target")
        if not isinstance(target, str) or not target.strip():
            self._api_error(400, "请填写要分析的文件路径或网址")
            return
        try:
            report = understand.analyze(target)
        except understand.UnderstandError as exc:
            self._api_error(400, str(exc))
            return
        except Exception as exc:  # 兜底：接口不把英文堆栈抛给前端
            self._api_error(500, f"分析失败：{type(exc).__name__}")
            return
        self._send_json({"ok": True, "id": report.get("id", ""), "report": report})

    def _understand_get(self, report_id: str) -> None:
        try:
            report = understand.load_report(report_id)
        except Exception as exc:
            self._api_error(500, f"读取分析报告失败：{type(exc).__name__}")
            return
        if report is None:
            self._api_error(404, "分析报告不存在")
            return
        self._send_json({"ok": True, "report": report})

    def _understand_list(self) -> None:
        try:
            items = understand.list_reports()
        except Exception as exc:
            self._api_error(500, f"读取分析列表失败：{type(exc).__name__}")
            return
        self._send_json({"ok": True, "items": items, "count": len(items)})

    # ---------- 响应 ----------

    def _api_error(self, status: int, message: str, send_body: bool = True) -> None:
        self._send_json({"error": message}, status=status, send_body=send_body)

    def _send_json(self, data: dict, status: int = 200, send_body: bool = True) -> None:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(
            status,
            "application/json; charset=utf-8",
            raw,
            send_body=send_body,
            cache_control="no-store",
        )

    def _send_text(self, status: int, message: str, send_body: bool = True) -> None:
        raw = (message + "\n").encode("utf-8")
        self._send_bytes(
            status,
            "text/plain; charset=utf-8",
            raw,
            send_body=send_body,
            cache_control="no-store",
        )

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        send_body: bool,
        cache_control: str,
        extra_headers: dict | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if send_body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # 默认会每条请求往 stderr 打印一行；这里交给 logging，默认不刷屏
        _logger.debug("%s - %s", self.address_string(), format % args)


class UIServer(ThreadingHTTPServer):
    """自带界面静态目录和会话数据目录的 ThreadingHTTPServer。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler] = UIRequestHandler,
        web_root: Path | str = WEB_DIR,
        db_path: Path | str | None = None,
        attachments_dir: Path | str | None = None,
        mobile_port: int | None = None,
        scheduler_tick_seconds: float = automation.SCHEDULER_TICK_SECONDS,
    ) -> None:
        root = Path(web_root)
        if not root.is_dir():
            raise OSError(f"界面文件目录不存在：{root}")
        self.web_root = root.resolve()
        self.db_path = Path(db_path) if db_path else None
        self.attachments_dir = Path(attachments_dir) if attachments_dir else None
        self.max_json_body = MAX_JSON_BODY
        self.max_attachment_bytes = ATTACHMENT_MAX_BYTES
        # T14a：手机入口默认关闭，点界面开关才起线程；测试可传 mobile_port=0
        self._notification_transport = None
        self.mobile_manager = mobile.MobileManager(
            db_path=self.db_path,
            port=mobile_port,
        )
        # T14b：远程主机 runner / 端口探测可注入（测试注入假的，绝不真连网）
        self._remote_runner = None
        self.remote_probe = None
        # T19b：安卓 adb runner 可注入（测试注入假的，绝不碰真机真模拟器）
        self._android_runner = None
        # T17 代码地图：后台构建任务登记表
        self.map_builds: dict[str, dict] = {}
        self.map_lock = threading.Lock()
        self.map_seq = 0
        # T28 转换任务登记表（内存里保留最近 100 条，接口返回最近 20 条）
        self.convert_jobs: dict[str, dict] = {}
        self.convert_job_order: list[str] = []
        self.convert_jobs_lock = threading.Lock()
        super().__init__(server_address, handler_cls)
        # T18：自动化调度器（后台线程每 15 秒 tick 一次；测试可调快）
        self.automation_scheduler = automation.Scheduler(
            self.db_path, tick_seconds=scheduler_tick_seconds
        )
        self.automation_scheduler.start()

    @property
    def notification_transport(self):
        return self._notification_transport

    @notification_transport.setter
    def notification_transport(self, value) -> None:
        self._notification_transport = value
        if value is not None:
            notifications.set_transport(value)

    @property
    def remote_runner(self):
        return self._remote_runner

    @remote_runner.setter
    def remote_runner(self, value) -> None:
        self._remote_runner = value
        remote_hosts.set_runner(value)

    @property
    def android_runner(self):
        return self._android_runner

    @android_runner.setter
    def android_runner(self, value) -> None:
        self._android_runner = value
        android.set_runner(value)

    def server_close(self) -> None:
        scheduler = getattr(self, "automation_scheduler", None)
        if scheduler is not None:
            try:
                scheduler.stop()
            except Exception:
                pass
        # 主服务关闭时顺手把手机入口停掉（线程级，不重启进程）
        manager = getattr(self, "mobile_manager", None)
        if manager is not None and manager.is_running():
            try:
                manager.stop()
            except Exception:
                pass
        if self._notification_transport is not None:
            notifications.clear_transport_if(self._notification_transport)
        if self._remote_runner is not None:
            remote_hosts.reset_runner()
        if self._android_runner is not None:
            android.reset_runner()
        super().server_close()


def create_server(
    host: str = "127.0.0.1",
    port: int = 8790,
    web_root: Path | str | None = None,
    db_path: Path | str | None = None,
    attachments_dir: Path | str | None = None,
    mobile_port: int | None = None,
    scheduler_tick_seconds: float = automation.SCHEDULER_TICK_SECONDS,
) -> UIServer:
    """创建界面服务；port 传 0 时由系统随机分配端口（测试用）。"""
    # 安全要求：只监听本机回环地址
    if host != "127.0.0.1":
        raise ValueError(f"界面服务只允许监听 127.0.0.1，不能绑定：{host}")
    root = WEB_DIR if web_root is None else web_root
    return UIServer(
        (host, int(port)),
        UIRequestHandler,
        root,
        db_path=db_path,
        attachments_dir=attachments_dir,
        mobile_port=mobile_port,
        scheduler_tick_seconds=scheduler_tick_seconds,
    )
