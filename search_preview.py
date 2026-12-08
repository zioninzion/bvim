"""Run live reader searches on a separate SQLite connection."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import library


def matching_rows(db, versions, query, scope, sort):
    hits = library.search(db, versions, query, scope, highlight=True, sort=sort)
    return hits, library.SearchCounts.from_highlights(hits)


class PreviewWorker:
    def __init__(self, path):
        self.path = path
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.cancelled = None

    def cancel(self):
        if self.future is not None:
            self.cancelled.set()
            self.future.cancel()
            self.future = None

    def start(self, versions, query, scope, sort):
        self.cancel()
        self.cancelled = Event()
        self.future = self.executor.submit(
            self._search, self.cancelled, versions, query, scope, sort
        )

    def _search(self, cancelled, versions, query, scope, sort):
        # Coalesce typing bursts before opening a connection. A progress handler
        # also interrupts an obsolete query after SQLite has started scanning.
        if cancelled.wait(0.045):
            return [], library.SearchCounts(0, 0)
        with closing(library.connect(self.path)) as db:
            db.set_progress_handler(cancelled.is_set, 500)
            return matching_rows(db, versions, query, scope, sort)

    def close(self):
        self.cancel()
        self.executor.shutdown(wait=True)
