"""Stable ASGI entrypoint for the authentication recovery image.

Keep this entrypoint bound to the current session-based application. The
recovery image is intentionally not a copy of the pre-release JWT service.
"""

from main import app

