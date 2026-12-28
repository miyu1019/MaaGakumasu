import os
import sys

try:
    from loguru import logger as _logger

    _VALID_LOG_LEVELS = frozenset({"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"})

    def _resolve_file_log_level(file_level=None) -> str:
        raw = file_level if file_level is not None else os.environ.get("HIF_LOG_LEVEL", "INFO")
        level = str(raw or "").strip().upper()
        return level if level in _VALID_LOG_LEVELS else "INFO"

    def setup_logger(log_dir="debug/custom", console_level="INFO", file_level=None):
        """配置 loguru 控制台与文件日志（文件默认 INFO，可用 HIF_LOG_LEVEL 切换为 DEBUG）。"""
        os.makedirs(log_dir, exist_ok=True)
        _logger.remove()

        def format_level(record):
            level_map = {
                "INFO": "info",
                "ERROR": "err",
                "WARNING": "warn",
                "DEBUG": "debug",
                "CRITICAL": "critical",
                "SUCCESS": "success",
                "TRACE": "trace",
            }
            record["extra"]["level_short"] = level_map.get(
                record["level"].name, record["level"].name.lower()
            )
            return True

        _logger.add(
            sys.stderr,
            format="<level>{extra[level_short]}</level>:<level>{message}</level>",
            colorize=True,
            level=console_level,
            filter=format_level,
        )
        _logger.add(
            f"{log_dir}/{{time:YYYY-MM-DD}}.log",
            rotation="00:00",
            retention="2 weeks",
            compression="zip",
            level=_resolve_file_log_level(file_level),
            format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line} | {message}",
            encoding="utf-8",
            enqueue=True,
            backtrace=True,
            diagnose=False,
        )
        return _logger


    def change_console_level(level="DEBUG"):
        """动态修改控制台日志等级"""
        setup_logger(console_level=level)
        _logger.info(f"控制台日志等级已更改为: {level}")


    logger = setup_logger()
except ImportError:
    import logging


    class ShortLevelFormatter(logging.Formatter):
        level_map = {
            "INFO": "info",
            "ERROR": "err",
            "WARNING": "warn",
            "DEBUG": "debug",
            "CRITICAL": "critical",
        }

        def format(self, record):
            record.level_short = self.level_map.get(
                record.levelname, record.levelname.lower()
            )
            return super().format(record)


    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(ShortLevelFormatter("%(level_short)s:%(message)s"))
    logging.root.addHandler(handler)
    _fallback_level = os.environ.get("HIF_LOG_LEVEL", "INFO").strip().upper()
    logging.root.setLevel(getattr(logging, _fallback_level, logging.INFO))
    logger = logging
