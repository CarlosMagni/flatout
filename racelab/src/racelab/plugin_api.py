"""What a python plugin's `register(api)` gets (docs/superpowers/specs/2026-12-14-plugins-design.md, section 2).

Everything a plugin adds exists only while it is on: its ops answer "<id> is off", its state / meta keys and
its session types are absent. The plugin's code stays loaded (no unloading at run time); it just stops showing.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .errors import OpError

if TYPE_CHECKING:
    from .app import RaceLabApp


class PluginAPI:
    def __init__(self, app: RaceLabApp, pid: str):
        self.app = app  # trusted code: the bots plugin reaches the BotManager through it
        self.id = pid
        # filled by register(), merged into the app only once it returns: a plugin that fails half-way adds nothing
        self.ops: dict[str, Callable[..., Any]] = {}
        self.long_ops: set[str] = set()
        self.states: dict[str, Callable[[], Any]] = {}
        self.metas: dict[str, Callable[[], Any]] = {}
        self.types: list[str] = []

    @property
    def on(self) -> bool:
        return self.app.plugin_on(self.id)

    def op(self, name: str, fn: Callable[[dict, str], Any]) -> None:
        """An op `fn(args, client)` (may be async), refused while the plugin is off."""
        @functools.wraps(fn)  # its docstring for ops.list
        def guarded(app, args, client):
            if not self.on:
                raise OpError(f"{self.id} is off")
            return fn(args, client)

        self.ops[name] = guarded
        if inspect.iscoroutinefunction(fn):
            self.long_ops.add(name)  # answered in the background, like the core's slow ops (STOP never waits)

    def state(self, key: str, fn: Callable[[], Any]) -> None:
        self.states[key] = fn

    def meta(self, key: str, fn: Callable[[], Any]) -> None:
        self.metas[key] = fn

    def session_types(self, keys: list[str]) -> None:
        """Keys of race.modes.SESSION_TYPES listed and accepted by race.setup only while the plugin is on."""
        self.types += keys
