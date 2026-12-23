# core/tools/loader.py

import importlib
import pkgutil
from logging import getLogger
from pathlib import Path

from core.tools.registry import DefaultToolRegistry, CustomToolRegistry

logger = getLogger(__name__)


def load_tools_from_directory(directory: Path):
    """
    Imports all `.py` tool files inside a directory.
    Each module must register tools using @default_tool or @custom_tool.
    """
    if not directory.exists():
        logger.warning(
            "Tools directory does not exist",
            extra={"directory": str(directory)},
        )
        return

    logger.debug(
        "Loading tools from directory",
        extra={"directory": str(directory)},
    )
    for module_info in pkgutil.iter_modules([str(directory)]):
        if module_info.name.startswith("_"):
            continue

        module_name = module_info.name
        full_module_path = f"tools.{directory.name}.{module_name}"

        try:
            importlib.import_module(full_module_path)
            logger.debug(
                "Tool module loaded",
                extra={
                    "directory": directory.name,
                    "tool_module": module_name,
                },
            )
        except Exception as e:
            logger.error(
                "Failed to load tool module",
                extra={
                    "directory": directory.name,
                    "tool_module": module_name,
                    "error": str(e),
                },
                exc_info=True,
            )


def load_custom_tools_from_directory(directory: Path):
    """
    Imports the user's own tool files (``*.py``, not starting with "_") from ``directory``, which lies outside the program (the user's data
    folder, so a packaged (MSIX) install can have one). Each is loaded by its file path under the name ``eva_custom_tools.<file>``. A missing folder is
    normal (it is never created): nothing is loaded and nothing is logged above debug. One broken file does not stop the others.
    """
    import importlib.util  # noqa: PLC0415
    import sys  # noqa: PLC0415
    if not directory.is_dir():
        logger.debug("No custom tools folder", extra={"directory": str(directory)})
        return
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        name = f"eva_custom_tools.{path.stem}"
        try:
            spec = importlib.util.spec_from_file_location(name, str(path))
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            logger.info("Custom tool file loaded", extra={"tool_module": path.name})
        except Exception as e:  # noqa: BLE001
            sys.modules.pop(name, None)
            logger.error("Failed to load custom tool file", extra={"tool_module": path.name, "error": str(e)}, exc_info=True)


def load_all_tools():
    """
    Loads tools from tools/default (part of the program) and the user's custom tools folder (config.settings.CUSTOM_TOOLS_DIR, if enabled
    and it exists).
    """
    import config.settings as _s  # noqa: PLC0415
    logger.info("Starting tool loading")
    root = Path(__file__).resolve().parents[2]   # project root
    tools_root = root / "tools"

    default_dir = tools_root / "default"

    load_tools_from_directory(default_dir)
    if _s.CUSTOM_TOOLS_ENABLED:
        load_custom_tools_from_directory(Path(_s.CUSTOM_TOOLS_DIR))
    else:
        logger.info("Custom tools are turned off (EVA_CUSTOM_TOOLS=0)")

    total = len(DefaultToolRegistry.all()) + len(CustomToolRegistry.all())
    logger.info(
        "Tool loading completed",
        extra={
            "default_tools": len(DefaultToolRegistry.all()),
            "custom_tools": len(CustomToolRegistry.all()),
            "total_tools": total,
        },
    )
