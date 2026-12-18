"""Shared deterministic building blocks for OpenBot generic skills.

Modules are grouped by concept and boundary. The query/action distinction is
kept inside each module: read functions never write, and write functions have
explicit names such as ``save``, ``write_state`` or ``run_setup``.

Every module uses only the Python standard library and works on Linux, macOS
and Windows: ``pathlib`` and ``tempfile`` for locations, UTF-8 explicitly for
text, ``os.replace`` for atomic writes, guarded ``chmod`` and a Windows-safe
directory remover.
"""

__version__ = "1.2.0"
SKILLKIT_API = 1
