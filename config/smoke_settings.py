from pathlib import Path

from config.settings import *


DATABASES = {
    **DATABASES,
    "default": {
        **DATABASES["default"],
        "NAME": Path(
            r"C:\Users\juand\.copilot\session-state\371c3094-6ffe-4575-b934-6ea78f42de0a\files\browser-smoke.sqlite3"
        ),
    },
}
