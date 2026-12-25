"""Логи приложения и одна итоговая строка на запрос: время шагов, объём результата, код ошибки.

Текст вопроса и ответа в итоговую строку не пишем.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from typing import Any, Callable

logger = logging.getLogger(__name__)


def setup_logging() -> None:
    """Uvicorn настраивает только свои логи, поэтому INFO приложения без этого не видно."""
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        level = "INFO"
    package = __name__.rsplit(".utils.", 1)[0]  # app или backend.app — зависит от способа запуска
    for name in (package, "navigator"):
        app_logger = logging.getLogger(name)
        app_logger.setLevel(level)
        if not app_logger.handlers and not logging.getLogger().handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            app_logger.addHandler(handler)


def timed(name: str, node: Callable[[dict], dict]) -> Callable[[dict], dict]:
    """Записать длительность шага графа в state["timings"], в том числе если шаг упал."""

    def run(state: dict) -> dict:
        started = time.monotonic()
        try:
            return node(state)
        finally:
            state.setdefault("timings", {})[name] = round(time.monotonic() - started, 2)

    return run


class QueryLog:
    """Ровно одна итоговая строка на запрос: её пишет тот, кто закончил первым, — граф или дедлайн."""

    def __init__(self, mode: str) -> None:
        self.id = uuid.uuid4().hex[:8]
        self.mode = mode
        self.started = time.monotonic()
        self._lock = threading.Lock()
        self._written = False

    def finish(self, state: dict[str, Any], error: BaseException | None = None) -> None:
        with self._lock:
            if self._written:
                return
            self._written = True
        try:
            self._write(state, error)
        except Exception as log_error:  # сбой лога не должен влиять на ответ пользователю
            logger.warning("query id=%s: log line failed (%s)", self.id, type(log_error).__name__)

    def _write(self, state: dict[str, Any], error: BaseException | None) -> None:
        claims, rows = state.get("claims") or [], state.get("table") or []
        cells = [
            ok
            for row in rows
            for field, ok in (row.get("field_verification") or {}).items()
            if row.get(field) and (row.get("field_match_levels") or {}).get(field) != "empty"  # N/A — не факт
        ]
        steps = " ".join(f"{name}={seconds}s" for name, seconds in (state.get("timings") or {}).items())
        status = f"error:{type(error).__name__}" if error else "degraded" if state.get("degraded") else "ok"
        logger.log(
            logging.WARNING if status != "ok" else logging.INFO,
            "query id=%s mode=%s status=%s code=%s total=%.1fs %s papers=%d chunks=%d claims=%d/%d cells=%d/%d",
            self.id, self.mode, status, state.get("error_code") or "-", time.monotonic() - self.started,
            steps or "steps=-", len(state.get("retrieved_papers") or []), len(state.get("retrieved_chunks") or []),
            sum(bool(claim.get("verified")) for claim in claims), len(claims), sum(map(bool, cells)), len(cells),
        )
