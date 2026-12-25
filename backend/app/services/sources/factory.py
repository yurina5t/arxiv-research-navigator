from __future__ import annotations

import sys
from functools import lru_cache
from typing import Literal

from ...config import PROJECT_ROOT, settings
from .base import PaperSource
from .test import TestSource


@lru_cache(maxsize=1)
def _live_source():
    # Поддерживает оба запуска: backend.app из корня и app из backend/.
    source_path = str(PROJECT_ROOT / "src")
    if source_path not in sys.path:
        sys.path.insert(0, source_path)
    from navigator.live import LiveArxivSource

    return LiveArxivSource(model_name=settings.embedding_model)


def get_source(mode: Literal["test", "production"]) -> PaperSource:
    if mode == "production":
        return _live_source()
    return TestSource(settings.papers_path, settings.chunks_path)
