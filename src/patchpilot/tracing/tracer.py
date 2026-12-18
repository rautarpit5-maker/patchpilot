"""Structured trace recorder writing to SQLite, JSONL, and live event listeners."""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from patchpilot.schemas import TraceSpan
from patchpilot.storage.sqlite_store import SQLiteStore

EventListener = Callable[[dict[str, Any]], None]


class TraceBus:
    """In-process pub/sub bus so the FastAPI SSE endpoint streams spans in real time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._listeners: dict[str, list[EventListener]] = defaultdict(list)

    def subscribe(self, run_id: str, listener: EventListener) -> None:
        with self._lock:
            self._listeners[run_id].append(listener)

    def unsubscribe(self, run_id: str, listener: EventListener) -> None:
        with self._lock:
            if run_id in self._listeners and listener in self._listeners[run_id]:
                self._listeners[run_id].remove(listener)

    def publish(self, run_id: str, event: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._listeners.get(run_id, []))
        for fn in listeners:
            try:
                fn(event)
            except Exception:
                pass


class Tracer:
    def __init__(self, store: SQLiteStore, traces_dir: Path, bus: TraceBus | None = None) -> None:
        self.store = store
        self.traces_dir = Path(traces_dir)
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        self.bus = bus or TraceBus()
        self._lock = threading.Lock()

    def record_span(self, span: TraceSpan) -> TraceSpan:
        saved = self.store.add_span(span)
        jsonl_path = self.traces_dir / f"{span.run_id}.jsonl"
        with self._lock:
            with jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(saved.model_dump()) + "\n")
        self.bus.publish(span.run_id, {"type": "span", "data": saved.model_dump()})
        return saved

    def emit_event(self, run_id: str, event_type: str, data: dict[str, Any]) -> None:
        self.bus.publish(run_id, {"type": event_type, "data": data})
