"""Publish rendered frames as NDI sources, through the repo's CNDIShim bridge."""
from __future__ import annotations

import ctypes
import threading

import numpy as np

from testing.tools.virtual_stage.paths import OUTPUT_ROOT


class NdiOutputs:
    """One NDI sender per camera name; frames are BGRA numpy arrays."""

    def __init__(self, names: list[str]) -> None:
        from testing.harness.ndi_fixture_sender import build_bridge

        lib = ctypes.CDLL(str(build_bridge(OUTPUT_ROOT / ".ndi-bridge")))
        lib.ndi_bridge_initialize.argtypes = [ctypes.c_char_p]
        lib.ndi_bridge_initialize.restype = ctypes.c_bool
        lib.ndi_bridge_last_error.restype = ctypes.c_char_p
        lib.ndi_bridge_sender_create.argtypes = [ctypes.c_char_p]
        lib.ndi_bridge_sender_create.restype = ctypes.c_void_p
        lib.ndi_bridge_sender_destroy.argtypes = [ctypes.c_void_p]
        lib.ndi_bridge_sender_connection_count.argtypes = [ctypes.c_void_p]
        lib.ndi_bridge_sender_connection_count.restype = ctypes.c_int
        lib.ndi_bridge_sender_send_bgra.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int,
                                                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int64]
        lib.ndi_bridge_sender_send_bgra.restype = ctypes.c_bool
        if not lib.ndi_bridge_initialize(None):
            raise RuntimeError((lib.ndi_bridge_last_error() or b"NDI unavailable").decode(errors="replace"))
        self.lib = lib
        self.lock = threading.Lock()
        self.senders: dict[str, int] = {}
        for name in names:
            sender = lib.ndi_bridge_sender_create(name.encode())
            if not sender:
                raise RuntimeError((lib.ndi_bridge_last_error() or b"sender failed").decode(errors="replace"))
            self.senders[name] = int(sender)
        self.sent = {name: 0 for name in names}

    def connections(self, name: str) -> int:
        return int(self.lib.ndi_bridge_sender_connection_count(self.senders[name]))

    def send(self, name: str, bgra: np.ndarray, *, fps: int = 30, timecode: int = 0) -> None:
        frame = np.ascontiguousarray(bgra)
        height, width = frame.shape[:2]
        buffer = frame.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8))
        with self.lock:
            if not self.lib.ndi_bridge_sender_send_bgra(self.senders[name], buffer, width, height, width * 4, fps, 1, timecode):
                raise RuntimeError((self.lib.ndi_bridge_last_error() or b"send failed").decode(errors="replace"))
        self.sent[name] += 1

    def close(self) -> None:
        with self.lock:
            for sender in self.senders.values():
                self.lib.ndi_bridge_sender_destroy(sender)
            self.senders.clear()
            self.lib.ndi_bridge_shutdown()
