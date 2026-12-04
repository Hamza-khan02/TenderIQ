"""Server-sent events: a worker thread emits events, the HTTP response streams them."""
from __future__ import annotations

import json
import logging
import queue
import threading
from typing import Callable, Iterator

_DONE = object()
log = logging.getLogger("dgmarket_ai.events")


class EventStream:
    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue()
        self.closed = threading.Event()

    def emit(self, event: str, **data) -> None:
        if not self.closed.is_set():
            self._queue.put((event, data))

    def close(self) -> None:
        if not self.closed.is_set():
            self._queue.put(_DONE)
            self.closed.set()

    def iter_sse(self, keepalive: float = 15.0) -> Iterator[str]:
        while True:
            try:
                item = self._queue.get(timeout=keepalive)
            except queue.Empty:
                yield ": keep-alive\n\n"
                continue
            if item is _DONE:
                return
            event, data = item
            yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def run_in_thread(stream: EventStream, target: Callable[[EventStream], None]) -> None:
    """Run ``target(stream)`` in a daemon thread; always close the stream, report crashes as an event."""
    def runner() -> None:
        try:
            target(stream)
        except Exception as exc:  # pragma: no cover - last-resort guard
            log.exception("chat turn failed")
            stream.emit("error", message=f"Internal error: {type(exc).__name__}")
        finally:
            stream.emit("done")
            stream.close()

    threading.Thread(target=runner, daemon=True).start()
