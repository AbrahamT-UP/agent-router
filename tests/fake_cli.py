"""测试用的假命令行智能体：打印一串 stream-json 事件，不调用任何模型。

按任务文本里的关键字选场景：
- 含「慢」：打印一步后长时间 sleep（测停止 / 超时）
- 含「失败」：打印两步后以退出码 3 结束
- 其它：完整走一遍工具调用、结果、最终答复和用量
"""

from __future__ import annotations

import json
import sys
import time


def emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def main() -> int:
    argv = sys.argv[1:]
    prompt = ""
    for i, arg in enumerate(argv):
        if arg == "-p" and i + 1 < len(argv):
            prompt = argv[i + 1]
            break

    emit({"type": "system", "subtype": "init", "session_id": "fake"})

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
