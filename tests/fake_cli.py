"""测试用的假命令行智能体：打印一串 stream-json 事件，不调用任何模型。

按任务文本里的关键字选场景：
- 含「慢」：打印一步后长时间 sleep（测停止 / 超时）
- 含「失败」：打印两步后以退出码 3 结束
- 含「写文件 <相对路径>」：在当前工作目录写文件，可再带「睡<秒数>」延时（测并行/工作区）
- 其它：完整走一遍工具调用、结果、最终答复和用量
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time


def emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def main() -> int:
    # Windows 控制台/管道默认可能是 gbk，统一按 utf-8 输出
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    argv = sys.argv[1:]
    prompt = ""
    for i, arg in enumerate(argv):
        if arg == "-p" and i + 1 < len(argv):
            prompt = argv[i + 1]
            break

    # T10：测试要验证传了哪些参数/批注文字时，用 FAKE_CLI_LOG 指定记录文件
    log_path = os.environ.get("FAKE_CLI_LOG")
    if log_path:
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {"argv": argv, "prompt": prompt, "cwd": os.getcwd()},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except OSError:
            pass

    emit({"type": "system", "subtype": "init", "session_id": "fake"})

    # T16：说话档位测试——返回一段带客套、空行、代码块、命令、报错和总结尾巴的回复
    if "说话档位测试" in prompt:
        reply = (
            "好的，没问题，我来处理一下。\n"
            "\n"
            "\n"
            "请  看 `a  b` 这个文件，路径 src/agent_router/voice.py。\n"
            "\n"
            "```python\n"
            "def  f( x ):\n"
            "    return  x  +  1\n"
            "```\n"
            "\n"
            "$ python3 -m unittest discover -s tests\n"
            "Traceback (most recent call last):\n"
            '  File "src/agent_router/voice.py", line 12, in <module>\n'
            "ValueError: 出错了  42\n"
            "\n"
            "总结一下：已经修好了。\n"
            "希望对你有帮助！如果还有问题随时告诉我。\n"
        )
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": reply}],
                },
            }
        )
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": reply,
                "total_cost_usd": 0.001,
                "num_turns": 1,
                "duration_ms": 20,
                "usage": {"input_tokens": 20, "output_tokens": 10},
            }
        )
        return 0

    # T15：省 token 引擎集成测试——通过 SHELL 跑一条会输出大量重复行的命令，
    # 压缩开着时 shell 垫片会把输出压短，关着时拿到原文；用量 token 按收到的字符数算。
    if "压缩测试" in prompt:
        shell = os.environ.get("SHELL") or ""
        if os.name != "nt" and (not shell or not os.path.exists(shell)):
            shell = shutil.which("bash") or shutil.which("sh") or "/bin/sh"
        with tempfile.NamedTemporaryFile(
            "w", suffix=".py", delete=False, encoding="utf-8"
        ) as fh:
            fh.write(
                "import sys\n"
                "if hasattr(sys.stdout, 'reconfigure'):\n"
                "    sys.stdout.reconfigure(encoding='utf-8')\n"
                "for _ in range(60):\n"
                "    print('重复日志行 repeat-abcdef')\n"
                "print('最后一行：真实输出保留')\n"
            )
            script_path = fh.name
        try:
            if os.name == "nt":
                inner = f'"{sys.executable}" "{script_path}"'
                # Windows：直接叫垫片的 python 入口（.cmd 再套 cmd 会把引号当命令名）
                entry = os.path.join(os.path.dirname(shell), "ar_shim.py") if shell else ""
                if entry and os.path.exists(entry):
                    argv = [sys.executable, entry, "-c", inner]
                else:
                    argv = [os.environ.get("COMSPEC") or "cmd.exe", "/s", "/c", inner]
            else:
                inner = shlex.quote(sys.executable) + " " + shlex.quote(script_path)
                argv = [shell, "-c", inner]
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=os.environ,
            )
            content = proc.stdout or ""
            if proc.stderr:
                content += ("" if not content or content.endswith("\n") else "\n") + proc.stderr
        finally:
            try:
                os.unlink(script_path)
            except OSError:
                pass
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tool_compress",
                            "name": "Bash",
                            "input": {"command": "python 输出重复日志"},
                        }
                    ],
                },
            }
        )
        emit(
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tool_compress",
                            "content": content,
                        }
                    ],
                },
            }
        )
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "text",
                            "text": "压缩测试完成，收到 " + str(len(content)) + " 字符",
                        }
                    ],
                },
            }
        )
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "压缩测试完成，收到 " + str(len(content)) + " 字符",
                "total_cost_usd": 0.001,
                "num_turns": 1,
                "duration_ms": 20,
                "usage": {
                    "input_tokens": max(1, len(content) // 4),
                    "output_tokens": 5,
                },
            }
        )
        return 0

    if "慢" in prompt:
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tool_slow",
                            "name": "Read",
                            "input": {"file_path": "slow.py"},
                        }
                    ],
                },
            }
        )
        time.sleep(60)
        return 0

    if "失败" in prompt:
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tool_fail",
                            "name": "Bash",
                            "input": {"command": "echo fail"},
                        }
                    ],
                },
            }
        )
        emit(
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tool_fail",
                            "content": "failed!",
                            "is_error": True,
                        }
                    ],
                },
            }
        )
        sys.exit(3)

    # T8：并行/工作区测试用——提示里写「写文件 <相对路径>」就在当前工作目录写文件，
    # 可再带「睡<秒数>」让任务多跑一会儿，方便验证并发与排队。
    write_match = re.search(r"写文件\s+([A-Za-z0-9_.\-/]+)", prompt)
    if write_match:
        rel = write_match.group(1)
        target = os.path.join(os.getcwd(), rel)
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(prompt + "\n")
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tool_write",
                            "name": "Write",
                            "input": {"file_path": rel},
                        }
                    ],
                },
            }
        )
        emit(
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tool_write",
                            "content": "已写入 " + rel,
                        }
                    ],
                },
            }
        )
        sleep_match = re.search(r"睡\s*([0-9]+(?:\.[0-9]+)?)", prompt)
        if sleep_match:
            time.sleep(float(sleep_match.group(1)))
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "写好了：" + rel}],
                },
            }
        )
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "写好了：" + rel,
                "total_cost_usd": 0.001,
                "num_turns": 1,
                "duration_ms": 50,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }
        )
        return 0

    long_command = "pytest -q " + ("x" * 120)
    emit(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "先读一下配置，再跑个命令。"},
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Read",
                        "input": {"file_path": "src/config.py"},
                    },
                    {
                        "type": "tool_use",
                        "id": "t2",
                        "name": "Bash",
                        "input": {"command": long_command},
                    },
                ],
            },
        }
    )
    emit(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "content": "甲" * 300,
                    },
                    {
                        "type": "tool_result",
                        "tool_use_id": "t2",
                        "content": [{"type": "text", "text": "测试通过"}],
                    },
                ],
            },
        }
    )

    emit(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "再改文件和搜一下内容。"},
                    {
                        "type": "tool_use",
                        "id": "t3",
                        "name": "Edit",
                        "input": {"file_path": "src/app.py"},
                    },
                    {
                        "type": "tool_use",
                        "id": "t4",
                        "name": "Grep",
                        "input": {"pattern": "TODO", "path": "src"},
                    },
                    {
                        "type": "tool_use",
                        "id": "t5",
                        "name": "Glob",
                        "input": {"pattern": "*.py"},
                    },
                    {
                        "type": "tool_use",
                        "id": "t6",
                        "name": "TodoWrite",
                        "input": {"todos": [{"content": "第一步"}, {"content": "第二步"}]},
                    },
                    {
                        "type": "tool_use",
                        "id": "t7",
                        "name": "Task",
                        "input": {"description": "检查测试"},
                    },
                    {
                        "type": "tool_use",
                        "id": "t8",
                        "name": "WebFetch",
                        "input": {"url": "https://example.com/doc"},
                    },
                    {
                        "type": "tool_use",
                        "id": "t9",
                        "name": "WebSearch",
                        "input": {"query": "今日天气"},
                    },
                    {
                        "type": "tool_use",
                        "id": "t10",
                        "name": "CustomTool",
                        "input": {"path": "abc"},
                    },
                ],
            },
        }
    )
    emit(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t3", "content": "已修改"},
                    {"type": "tool_result", "tool_use_id": "t4", "content": "src/a.py:1"},
                    {"type": "tool_result", "tool_use_id": "t5", "content": "a.py\nb.py"},
                    {"type": "tool_result", "tool_use_id": "t6", "content": "计划已更新"},
                    {"type": "tool_result", "tool_use_id": "t7", "content": "子任务完成"},
                    {"type": "tool_result", "tool_use_id": "t8", "content": "网页内容"},
                    {"type": "tool_result", "tool_use_id": "t9", "content": "晴天"},
                    {"type": "tool_result", "tool_use_id": "t10", "content": "自定义工具结果"},
                ],
            },
        }
    )
    emit(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "全部搞定。"}]},
        }
    )
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "任务完成啦：测试通过",
            "total_cost_usd": 0.0123,
            "num_turns": 4,
            "duration_ms": 2345,
            "usage": {
                "input_tokens": 1234,
                "output_tokens": 567,
                "cache_read_input_tokens": 89,
                "cache_creation_input_tokens": 10,
            },
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
