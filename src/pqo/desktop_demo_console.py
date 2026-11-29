"""Poll Windows stdin without holding a blocking CRT read during ML imports."""

import os
import sys


class WindowsConsoleInput:
    def __init__(self, stream):
        import ctypes
        import msvcrt
        from ctypes import wintypes

        self.encoding = stream.encoding or "utf-8"
        self.descriptor = stream.fileno()
        self.handle = msvcrt.get_osfhandle(self.descriptor)
        self.terminal = stream.isatty()
        self.pending = bytearray()
        self.line = []
        self.extended_key = False
        self.keyboard = msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetFileType.argtypes = [wintypes.HANDLE]
        kernel.GetFileType.restype = wintypes.DWORD
        if not self.terminal and kernel.GetFileType(self.handle) != 3:  # FILE_TYPE_PIPE
            raise ValueError("Unsupported Windows input handle")
        self.peek = kernel.PeekNamedPipe
        self.peek.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
            wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD,
        ]
        self.peek.restype = wintypes.BOOL
        self.available = wintypes.DWORD()
        self.available_pointer = ctypes.byref(self.available)

    def poll(self):
        return self._read_keyboard() if self.terminal else self._read_pipe()

    def _read_pipe(self):
        if not self.peek(self.handle, None, 0, None, self.available_pointer, None):
            return []
        if not self.available.value:
            return []
        self.pending.extend(os.read(self.descriptor, min(self.available.value, 4096)))
        lines = self.pending.split(b"\n")
        self.pending = lines.pop()
        return [line.decode(self.encoding, errors="replace") for line in lines]

    def _read_keyboard(self):
        commands = []
        echo = []
        for _ in range(256):
            if not self.keyboard.kbhit():
                break
            char = self.keyboard.getwch()
            if self.extended_key:
                self.extended_key = False
            elif char in {"\0", "\xe0"}:
                self.extended_key = True
            elif char in {"\r", "\n"}:
                commands.append("".join(self.line))
                self.line.clear()
                echo.append("\n")
            elif char == "\b":
                if self.line:
                    self.line.pop()
                    echo.append("\b \b")
            elif char.isprintable() and len(self.line) < 256:
                self.line.append(char)
                echo.append(char)
        if echo:
            sys.stdout.write("".join(echo))
            sys.stdout.flush()
        return commands
