import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import redact


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class ConsoleFormatter(RedactingFormatter):
    """One line per problem on screen. The traceback is in the log file."""

    def formatException(self, exc_info) -> str:
        return ""

    def format(self, record: logging.LogRecord) -> str:
        record.exc_text = None  # set by the file handler
        return super().format(record).strip()


def setup_logging(home: Path, verbose: bool = False) -> None:
    folder = home / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    formatter = RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(
        folder / "jobradar.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    console = logging.StreamHandler()
    console.setLevel(logging.INFO if verbose else logging.WARNING)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)
    console.setFormatter(ConsoleFormatter("%(levelname)s: %(message)s"))
    for handler in (file_handler, console):
        root.addHandler(handler)
    # These log full request URLs, and the Telegram URL contains the bot token.
    for noisy in ("httpx", "httpx2", "httpcore", "httpcore2", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
