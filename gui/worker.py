"""QThread wrapper around :func:`core.pipeline.run_scan`.

The scan runs entirely off the GUI thread; the only communication back is via
signals, and cancellation is a flag the worker polls between files.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMutex, QMutexLocker, QThread, Signal

from core.cache import HashCache
from core.deletion import DeletionOutcome, DeletionPlan, execute_plan
from core.models import ScanResult
from core.pipeline import run_scan


class ScanWorker(QThread):
    """Runs one scan and emits the result."""

    progress = Signal(str, int, int)   # phase, current, total
    finished_scan = Signal(object)     # ScanResult
    failed = Signal(str)

    def __init__(
        self, root: Path, *, use_cache: bool = True, workers: int | None = None, parent=None
    ) -> None:
        super().__init__(parent)
        self.root = Path(root)
        self.use_cache = use_cache
        self.workers = workers
        self._mutex = QMutex()
        self._cancelled = False

    def cancel(self) -> None:
        """Ask the scan to stop.  Safe to call from the GUI thread."""
        with QMutexLocker(self._mutex):
            self._cancelled = True

    def is_cancelled(self) -> bool:
        with QMutexLocker(self._mutex):
            return self._cancelled

    def run(self) -> None:  # noqa: D102 - QThread entry point
        cache: HashCache | None = None
        try:
            if self.use_cache:
                # SQLite connections are thread-affine, so the cache is opened
                # here, inside the worker thread, not in __init__.
                cache = HashCache()
            result: ScanResult = run_scan(
                self.root,
                cache=cache,
                use_cache=self.use_cache,
                workers=self.workers,
                progress=lambda phase, current, total: self.progress.emit(phase, current, total),
                should_cancel=self.is_cancelled,
            )
            self.finished_scan.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if cache is not None:
                cache.close()


class DeletionWorker(QThread):
    """Moves a plan's files to the Recycle Bin without blocking the window.

    The confirmation itself stays in the GUI: this worker is only ever handed a
    plan the Final Confirmation dialog has already approved.
    """

    progress = Signal(int, int, str)     # done, total, current path
    finished_deletion = Signal(object)   # DeletionOutcome
    failed = Signal(str)

    def __init__(self, plan: DeletionPlan, *, parent=None) -> None:
        super().__init__(parent)
        self.plan = plan
        self._mutex = QMutex()
        self._cancelled = False

    def cancel(self) -> None:
        """Stop after the file currently in flight."""
        with QMutexLocker(self._mutex):
            self._cancelled = True

    def is_cancelled(self) -> bool:
        with QMutexLocker(self._mutex):
            return self._cancelled

    def run(self) -> None:  # noqa: D102 - QThread entry point
        try:
            outcome: DeletionOutcome = execute_plan(
                self.plan,
                confirmed=True,
                progress=lambda done, total, path: self.progress.emit(done, total, str(path)),
                should_cancel=self.is_cancelled,
            )
            self.finished_deletion.emit(outcome)
        except Exception as exc:
            self.failed.emit(str(exc))
