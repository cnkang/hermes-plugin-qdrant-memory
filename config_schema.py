"""Hermes directory-provider setup and dashboard discovery seam."""

import sys

if __package__ and __package__ in sys.modules:
    from .qdrant_memory.config_schema import CONFIG_SCHEMA as CONFIG_SCHEMA
    from .qdrant_memory.config_schema import get_config_schema as get_config_schema
    from .qdrant_memory.config_schema import save_config as save_config
else:
    # The dashboard loads this file by path, without a parent package.
    import importlib.util
    from pathlib import Path

    _path = Path(__file__).resolve().parent / "qdrant_memory" / "config_schema.py"
    _spec = importlib.util.spec_from_file_location("_qdrant_memory_directory_schema", _path)
    _module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_module)
    CONFIG_SCHEMA = _module.CONFIG_SCHEMA
    get_config_schema = _module.get_config_schema
    save_config = _module.save_config
