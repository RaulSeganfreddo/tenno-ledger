"""Applies progress edits and remembers how to undo them.

Every edit in the interface goes through ProgressEditor, so each one is
saved at once and can be reversed with a single step. The stored rows are
compared and restored by the db module; no Mastery rule lives here.
"""

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from tenno_ledger import db as database

MAX_STEPS = 100
# Steps of one edit follow each other within this time.
MERGE_SECONDS = 3.0


@dataclass
class _Step:
    label: str
    before: database.StoredProgress
    after: database.StoredProgress
    merge_key: str | None
    at: float


class ProgressEditor(QObject):
    """Runs edits against the database and keeps an undo history."""

    # Item ids whose stored progress changed.
    changed = Signal(list)
    # A finished edit worth announcing, in words.
    announced = Signal(str)
    # The label of the next step to undo, or "" when there is none.
    history_changed = Signal(str)

    def __init__(self, connection, parent=None):
        super().__init__(parent)
        self._connection = connection
        self._steps: list[_Step] = []

    def apply(
        self,
        label: str,
        item_ids: Iterable[str],
        operation: Callable[[], object],
        *,
        announce: bool = False,
        merge_key: str | None = None,
    ) -> bool:
        """Run one database operation; return whether anything changed.

        Failures propagate before anything is recorded: the operations
        are atomic, so there is nothing to undo. Edits with the same
        merge_key in quick succession (typing a note, stepping a rank)
        become one undo step.
        """
        ids = list(item_ids)
        before = database.read_stored_progress(self._connection, ids)
        operation()
        after = database.read_stored_progress(self._connection, ids)
        if database.same_progress(before, after):
            return False
        now = time.monotonic()
        last = self._steps[-1] if self._steps else None
        if (
            merge_key is not None
            and last is not None
            and last.merge_key == merge_key
            and now - last.at <= MERGE_SECONDS
            and database.same_progress(last.after, before)
        ):
            last.after = after
            last.label = label
            last.at = now
            if database.same_progress(last.before, after):
                # Stepped back to where it started: nothing left to undo.
                self._steps.pop()
                label = self._steps[-1].label if self._steps else ""
        else:
            self._steps.append(_Step(label, before, after, merge_key, now))
            del self._steps[:-MAX_STEPS]
        self.changed.emit(ids)
        self.history_changed.emit(label)
        if announce:
            self.announced.emit(label)
        return True

    def undo(self) -> str | None:
        """Reverse the latest edit; return its label, or None.

        The step is dropped without writing if the rows no longer look
        the way that edit left them, because restoring them would discard
        a change made somewhere else. A database failure propagates and
        keeps the step, so the undo can be tried again.
        """
        if not self._steps:
            return None
        step = self._steps[-1]
        unchanged = database.restore_stored_progress(
            self._connection, step.before, expected=step.after
        )
        self._steps.pop()
        if self._steps:
            # A new edit is not a continuation of the one before the undo.
            self._steps[-1].merge_key = None
        self.history_changed.emit(self._steps[-1].label if self._steps else "")
        if not unchanged:
            return None
        self.changed.emit(list(step.before))
        return step.label

    def clear(self) -> None:
        """Forget the history, after an import or a restore."""
        self._steps.clear()
        self.history_changed.emit("")
