"""Optional observer for the current account worker process."""
from typing import Callable

before_device_command: Callable | None = None
on_battle_clear: Callable | None = None


def battle_cleared():
    if on_battle_clear is not None:
        on_battle_clear()
