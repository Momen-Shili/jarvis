"""Per-OS backends. ``windows*`` modules import Win32 APIs lazily; the pure tables
in ``win_keys`` can be imported (and tested) on any OS."""

import sys

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
OS_NAME = "windows" if IS_WINDOWS else "macos" if IS_MAC else sys.platform
