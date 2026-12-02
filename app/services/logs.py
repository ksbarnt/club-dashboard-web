"""File logging for everything under the ``app`` logger.

Written to instance/logs/club_dashboard.log, rotated weekly with the four
most recent prior files kept. Rotation is single-process only, like the
scheduler.
"""

from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from flask import Flask

LOG_PATH = Path(__file__).resolve().parents[2] / "instance" / "logs" / "club_dashboard.log"
BACKUP_COUNT = 4


def init_app(app: Flask) -> None:
    # Touching app.logger first lets Flask attach its console handler; once
    # ours is attached it would skip that and nothing would reach stderr.
    logger = app.logger
    logger.setLevel(logging.INFO)
    if any(isinstance(h, TimedRotatingFileHandler) for h in logger.handlers):
        return

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Weekly on Monday at midnight rather than "7 days after startup": an
    # elapsed-time interval would be pushed back by every restart.
    handler = TimedRotatingFileHandler(
        LOG_PATH, when="W0", backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
