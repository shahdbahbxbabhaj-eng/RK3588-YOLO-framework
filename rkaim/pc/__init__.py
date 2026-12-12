"""PC side: capture, stream, hotkeys."""

from .capture import enable_dpi_awareness, open_grabber
from .hotkeys import DEFAULT_BINDINGS, Hotkeys
from .streamer import Streamer, encode_jpeg, http_action, http_patch, http_state

__all__ = [
    "open_grabber", "enable_dpi_awareness",
    "Streamer", "encode_jpeg", "http_state", "http_patch", "http_action",
    "Hotkeys", "DEFAULT_BINDINGS",
]
