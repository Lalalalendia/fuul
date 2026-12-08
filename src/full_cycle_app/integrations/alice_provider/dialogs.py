from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field


@dataclass
class DialogState:
    dialog_id: str
    last_request_id: str | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    @property
    def lock(self) -> asyncio.Lock:
        """Serialize wire requests that share one Alice dialog chain."""

        return self._lock

    def next_request_id(self) -> tuple[str, str | None]:
        request_id = str(uuid.uuid4())
        return request_id, self.last_request_id

    def commit(self, request_id: str) -> None:
        self.last_request_id = request_id


class DialogManager:
    """Small explicit holder for protocol conversation state.

    The library doesn't implement semantic memory. A dialog stores only the IDs
    required by the uniproxy request chain plus a lock that prevents concurrent
    callers from forking the same prev_req_id chain.
    """

    def __init__(self) -> None:
        self._dialogs: dict[str, DialogState] = {}

    def new(self, dialog_id: str | None = None) -> DialogState:
        state = DialogState(dialog_id=dialog_id or str(uuid.uuid4()))
        self._dialogs[state.dialog_id] = state
        return state

    def get(self, dialog_id: str) -> DialogState:
        return self._dialogs[dialog_id]

    def get_or_create(self, dialog_id: str | None = None) -> DialogState:
        if dialog_id and dialog_id in self._dialogs:
            return self._dialogs[dialog_id]
        return self.new(dialog_id)

    def reset(self, dialog_id: str) -> DialogState:
        self._dialogs.pop(dialog_id, None)
        return self.new(dialog_id)
