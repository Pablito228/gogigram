import importlib
import pkgutil
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from . import modules


@dataclass(frozen=True)
class Request:
    text: str
    reply: str | None
    scope: str


@dataclass(frozen=True)
class Result:
    text: str
    quote: bool = False


Handler = Callable[[Request, re.Match[str]], Awaitable[Result]]
ToolHandler = Callable[[Request, dict], Awaitable[Result]]


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    examples: tuple[str, ...]
    pattern: str
    handle: Handler
    status: str | None = None
    ordered: bool = False
    needs_reply: bool = False


@dataclass(frozen=True)
class Action:
    name: str
    description: str
    properties: dict
    handle: ToolHandler
    status: str


@dataclass(frozen=True)
class Module:
    commands: tuple[Command, ...]
    actions: tuple[Action, ...] = ()


class Catalog:
    def __init__(self):
        self.commands: dict[str, Command] = {}
        self.actions: dict[str, Action] = {}
        self._patterns: list[tuple[re.Pattern[str], Command]] = []

    def add(self, module: Module):
        for command in module.commands:
            if command.name in self.commands:
                raise ValueError(f"повтор команды {command.name}")
            self.commands[command.name] = command
            self._patterns.append((re.compile(command.pattern, re.IGNORECASE), command))
        for action in module.actions:
            if action.name in self.actions:
                raise ValueError(f"повтор действия {action.name}")
            self.actions[action.name] = action

    def match(self, text: str):
        for pattern, command in self._patterns:
            if match := pattern.fullmatch(text):
                return command, match
        return None

    def describe(self) -> str:
        return "\n".join(
            f"{', '.join(command.examples)} — {command.description}"
            for command in self.commands.values()
        )

    def load_modules(self, ai):
        for info in sorted(pkgutil.iter_modules(modules.__path__), key=lambda item: item.name):
            if not info.ispkg or info.name.startswith("_"):
                continue
            module = importlib.import_module(f"{modules.__name__}.{info.name}")
            self.add(module.build(ai))
