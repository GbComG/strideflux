"""Host the pinned Garmin authorization CLI in a Windows pseudoconsole."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as w
from pathlib import Path
import subprocess
from threading import Thread


class _Coord(ct.Structure):
    _fields_ = [("x", ct.c_short), ("y", ct.c_short)]


class _StartupInfo(ct.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
        ("x", w.DWORD), ("y", w.DWORD), ("width", w.DWORD), ("height", w.DWORD),
        ("cols", w.DWORD), ("rows", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
        ("show", w.WORD), ("reserved_size", w.WORD), ("reserved_data", ct.c_void_p),
        ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE),
    ]


class _StartupInfoEx(ct.Structure):
    _fields_ = [("startup", _StartupInfo), ("attributes", ct.c_void_p)]


class _ProcessInfo(ct.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


def _windows_api():
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    handle_p = ct.POINTER(w.HANDLE)
    size_p = ct.POINTER(ct.c_size_t)
    dword_p = ct.POINTER(w.DWORD)
    signatures = {
        "CreatePipe": (w.BOOL, handle_p, handle_p, ct.c_void_p, w.DWORD),
        "CreatePseudoConsole": (ct.c_long, _Coord, w.HANDLE, w.HANDLE, w.DWORD, handle_p),
        "ClosePseudoConsole": (None, w.HANDLE),
        "InitializeProcThreadAttributeList": (w.BOOL, ct.c_void_p, w.DWORD, w.DWORD, size_p),
        "UpdateProcThreadAttribute": (w.BOOL, ct.c_void_p, w.DWORD, ct.c_size_t, ct.c_void_p,
                                      ct.c_size_t, ct.c_void_p, size_p),
        "DeleteProcThreadAttributeList": (None, ct.c_void_p),
        "CreateProcessW": (w.BOOL, w.LPCWSTR, w.LPWSTR, ct.c_void_p, ct.c_void_p, w.BOOL,
                           w.DWORD, ct.c_void_p, w.LPCWSTR, ct.POINTER(_StartupInfoEx), ct.POINTER(_ProcessInfo)),
        "WaitForSingleObject": (w.DWORD, w.HANDLE, w.DWORD),
        "GetExitCodeProcess": (w.BOOL, w.HANDLE, dword_p),
        "TerminateProcess": (w.BOOL, w.HANDLE, w.UINT),
        "CloseHandle": (w.BOOL, w.HANDLE),
        "ReadFile": (w.BOOL, w.HANDLE, ct.c_void_p, w.DWORD, dword_p, ct.c_void_p),
        "WriteFile": (w.BOOL, w.HANDLE, ct.c_void_p, w.DWORD, dword_p, ct.c_void_p),
    }
    for name, (result, *args) in signatures.items():
        function = getattr(kernel, name)
        function.restype = result
        function.argtypes = args
    return kernel


def _check(ok):
    if not ok:
        raise ct.WinError(ct.get_last_error())


class Pseudoconsole:
    def __init__(self, exe: Path, args, env, cwd: Path, on_output):
        self.api = _windows_api()
        self.exe = exe
        self.returncode = None
        self._handle = None
        self.console = w.HANDLE()
        self.tx = w.HANDLE()
        self.rx = w.HANDLE()
        input_end = w.HANDLE()
        output_end = w.HANDLE()
        self.reader = None
        try:
            _check(self.api.CreatePipe(ct.byref(input_end), ct.byref(self.tx), None, 0))
            _check(self.api.CreatePipe(ct.byref(self.rx), ct.byref(output_end), None, 0))
            result = self.api.CreatePseudoConsole(_Coord(100, 30), input_end, output_end, 0,
                                                  ct.byref(self.console))
            if result < 0:
                raise OSError(f"CreatePseudoConsole HRESULT {result:#x}")
            self._spawn(args, env, cwd)
            self.reader = Thread(target=self._read, args=(on_output,), name="Garmin console drain", daemon=True)
            self.reader.start()
        except BaseException:
            self.close()
            raise
        finally:
            if input_end:
                self.api.CloseHandle(input_end)
            if output_end:
                self.api.CloseHandle(output_end)

    def _spawn(self, args, env, cwd):
        startup = _StartupInfoEx()
        startup.startup.cb = ct.sizeof(startup)
        attr_size = ct.c_size_t()
        self.api.InitializeProcThreadAttributeList(None, 1, 0, ct.byref(attr_size))
        attributes = ct.create_string_buffer(attr_size.value)
        startup.attributes = ct.addressof(attributes)
        _check(self.api.InitializeProcThreadAttributeList(startup.attributes, 1, 0, ct.byref(attr_size)))
        try:
            pseudo_console_attribute = 0x00020016
            _check(self.api.UpdateProcThreadAttribute(
                startup.attributes, 0, pseudo_console_attribute, self.console, ct.sizeof(self.console), None, None))
            command = ct.create_unicode_buffer(subprocess.list2cmdline([str(self.exe), *args]))
            variables = "\0".join(f"{key}={value}" for key, value in sorted(env.items(), key=lambda pair: pair[0].upper()))
            environment = ct.create_unicode_buffer(variables + "\0")
            info = _ProcessInfo()
            extended_startup_unicode_env = 0x00080000 | 0x00000400
            _check(self.api.CreateProcessW(str(self.exe), command, None, None, False,
                                           extended_startup_unicode_env, environment, str(cwd),
                                           ct.byref(startup), ct.byref(info)))
            self._handle = info.process
            self.pid = info.pid
            self.api.CloseHandle(info.thread)
        finally:
            self.api.DeleteProcThreadAttributeList(startup.attributes)

    def _read(self, on_output):
        buffer = ct.create_string_buffer(4096)
        count = w.DWORD()
        while self.api.ReadFile(self.rx, buffer, len(buffer), ct.byref(count), None):
            if not count.value:
                break
            on_output(buffer.raw[:count.value])

    def send(self, text):
        if not text or any(ord(character) < 32 or ord(character) == 127 for character in text):
            raise ValueError("Invalid Garmin dialog input")
        data = (text + "\r").encode("utf-8")
        size = w.DWORD()
        _check(self.api.WriteFile(self.tx, data, len(data), ct.byref(size), None))
        if size.value != len(data):
            raise OSError("Incomplete pseudoconsole write")

    def poll(self):
        if self.returncode is None and self._handle and self.api.WaitForSingleObject(self._handle, 0) == 0:
            code = w.DWORD()
            _check(self.api.GetExitCodeProcess(self._handle, ct.byref(code)))
            self.returncode = code.value
        return self.returncode

    def terminate(self):
        if self._handle and self.poll() is None:
            self.api.TerminateProcess(self._handle, 1)

    kill = terminate

    def wait(self, timeout=None):
        if self.returncode is None and self._handle:
            result = self.api.WaitForSingleObject(self._handle, 0xFFFFFFFF if timeout is None else int(timeout * 1000))
            if result == 258:
                raise subprocess.TimeoutExpired(str(self.exe), timeout)
            _check(result == 0)
        return self.poll()

    def close(self):
        self.terminate()
        try:
            if self._handle:
                self.wait(timeout=3)
        finally:
            if self.console:
                self.api.ClosePseudoConsole(self.console)
                self.console = None
            if self.reader and self.reader.ident is not None:
                self.reader.join(timeout=2)
            for attr in ("rx", "tx", "_handle"):
                handle = getattr(self, attr)
                if handle:
                    self.api.CloseHandle(handle)
                    setattr(self, attr, None)

