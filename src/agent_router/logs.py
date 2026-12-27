"""日志配置：写到数据目录的 logs/ 下，按大小滚动。

- 默认单文件 5MB，保留 3 份历史（agent-router.log.1 ~ .3）
- 编码固定 UTF-8，中文日志不乱码
- 只用标准库 logging.handlers.RotatingFileHandler
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import config as cfgmod

LOGGER_NAME = "agent_router"
LOG_FILE_NAME = "agent-router.log"
# 默认 5MB x 3 份
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 3
# 给处理器的自定义标记，方便重复配置时认出自己加的那个
_HANDLER_MARK = "_agent_router_file_handler"

# 日志级别显示成中文，保证整条日志都是中文
_LEVEL_NAMES_CN = {
    "DEBUG": "调试",
    "INFO": "信息",
    "WARNING": "警告",
    "ERROR": "错误",
    "CRITICAL": "严重",
}


class ChineseFormatter(logging.Formatter):
    """把级别名换成中文的格式化器（不改 record 原值，避免影响到别处）。"""

    def format(self, record: logging.LogRecord) -> str:
        original = record.levelname
        record.levelname = _LEVEL_NAMES_CN.get(original, original)
        try:
            return super().format(record)
        finally:
            record.levelname = original


def default_log_dir() -> Path:
    """数据目录下的 logs/。"""
    return cfgmod.app_dir() / "logs"


def configure_logging(
    log_dir: Path | str | None = None,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backup_count: int = DEFAULT_BACKUP_COUNT,
    level: str | int = "INFO",
    force: bool = False,
) -> Path:
    """配置并返回日志文件路径。

    force=False 时如果已经配置过就直接复用；force=True 会先关掉旧处理器再重建
    （测试、或数据目录切换时用）。
    """
    directory = Path(log_dir) if log_dir else default_log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / LOG_FILE_NAME

    logger = logging.getLogger(LOGGER_NAME)
    logger.propagate = False  # 不往根 logger 冒，避免重复打印/写文件
    logger.setLevel(level if isinstance(level, int) else getattr(logging, str(level).upper(), logging.INFO))

    existing = [h for h in logger.handlers if getattr(h, _HANDLER_MARK, False)]
    if existing and not force:
        # 已经配置过，沿用现有处理器
        return Path(existing[0].baseFilename)

    shutdown_logging()
    # 关掉之前可能存在的所有处理器，避免两条流同时写
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    handler = RotatingFileHandler(
        log_path,
        maxBytes=max(1, int(max_bytes)),
        backupCount=max(0, int(backup_count)),
        encoding="utf-8",
        delay=False,
    )
    handler.setFormatter(
        ChineseFormatter(
            "%(asctime)s [%(levelname)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    setattr(handler, _HANDLER_MARK, True)
    logger.addHandler(handler)
    return log_path


def shutdown_logging() -> None:
    """移除并关闭本项目加的日志处理器（测试收尾、退出前用）。"""
    logger = logging.getLogger(LOGGER_NAME)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
