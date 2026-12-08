"""Optional extensions installed alongside Campaign MCP.

The public core works on its own with the user's own provider credentials.
A separately installed package can add tools, CLI commands, server
instructions, or a hosted sign-in broker by exposing a ``Plugin`` under the
``campaign_mcp.plugins`` entry point group, for example in its pyproject.toml:

    [project.entry-points."campaign_mcp.plugins"]
    my_extension = "my_package.plugin:PLUGIN"
"""

import argparse
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points

from .catalog import Tool

GROUP = "campaign_mcp.plugins"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Command:
    name: str
    help: str
    run: Callable[[argparse.Namespace], None]
    configure: Callable[[argparse.ArgumentParser], None] | None = None


@dataclass(frozen=True)
class Plugin:
    name: str
    # Added to the MCP server instructions.
    instructions: str = ""
    # Added to the tool catalog. A tool with a core tool's name replaces it.
    tools: tuple[Tool, ...] = ()
    commands: tuple[Command, ...] = ()
    # Runs once when the plugin loads, before the server is built.
    setup: Callable[[], None] | None = None
    metadata: dict = field(default_factory=dict)


def load_plugins() -> tuple[Plugin, ...]:
    plugins = []
    for entry in entry_points(group=GROUP):
        try:
            plugin = entry.load()
        except Exception:
            logger.warning("Could not load Campaign MCP plugin %s", entry.name, exc_info=True)
            continue
        if not isinstance(plugin, Plugin):
            logger.warning("Ignoring Campaign MCP plugin %s: expected a Plugin instance", entry.name)
            continue
        if plugin.setup is not None:
            plugin.setup()
        plugins.append(plugin)
    return tuple(plugins)
