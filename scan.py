"""Find candidate files: fast NTFS table read (admin) or a normal folder walk."""
import ctypes
import json
import os
import struct
import subprocess
import sys
import tempfile
from ctypes import wintypes

KINDS = {
    "image": {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif"},
    "pdf": {".pdf"},
    "docx": {".docx"},
    "xlsx": {".xlsx", ".xlsm"},
    "csv": {".csv"},
}
KIND_OF = {ext: kind for kind, exts in KINDS.items() for ext in exts}

SKIP_ANYWHERE = {"appdata", "node_modules", ".git", "$recycle.bin", "system volume information"}
SKIP_AT_ROOT = {"windows", "program files", "program files (x86)", "programdata"}
# OneDrive and similar: opening such a file would download it.
CLOUD_ONLY = 0x1000 | 0x40000 | 0x400000

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
kernel32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                     wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                     wintypes.LPVOID]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]


def long_path(path):
    """Allow paths over 260 characters."""
    return "\\\\?\\" + path if path[1:3] == ":\\" else path


def kind_of(name):
    # "~$..." are lock files that Office leaves next to open documents
    return None if name.startswith("~$") else KIND_OF.get(os.path.splitext(name)[1].lower())


def is_drive(root):
    return len(root.rstrip("\\")) == 2 and root[1] == ":"


def fixed_drives():
    mask = kernel32.GetLogicalDrives()
    drives = [f"{chr(65 + i)}:\\" for i in range(26) if mask >> i & 1]
    return [d for d in drives if kernel32.GetDriveTypeW(d) == 3]  # DRIVE_FIXED


def is_ntfs(drive):
    name = ctypes.create_unicode_buffer(32)
    ok = kernel32.GetVolumeInformationW(drive, None, 0, None, None, None, name, 32)
    return bool(ok) and name.value == "NTFS"


def walk(root, kinds):
    """Yield (path, kind, mtime_ns, size) below root."""
    root = os.path.join(root, "")
    stack = [root]
    while stack:
        folder = stack.pop()
        skip = SKIP_ANYWHERE | SKIP_AT_ROOT if is_drive(folder) else SKIP_ANYWHERE
        try:
            with os.scandir(long_path(folder)) as entries:
                for entry in entries:
                    try:
                        path = os.path.join(folder, entry.name)
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() not in skip and not entry.is_junction():
                                stack.append(path)
                        elif (kind := kind_of(entry.name)) in kinds:
                            st = entry.stat(follow_symlinks=False)
                            if not st.st_file_attributes & CLOUD_ONLY:
                                yield path, kind, st.st_mtime_ns, st.st_size
                    except OSError:
                        continue
        except OSError:  # no permission, or the folder is gone
            continue


def read_mft(drive):
    """List paths of supported files on an NTFS drive ('C:\\'). Needs admin rights."""
    handle = kernel32.CreateFileW(f"\\\\.\\{drive[:2]}", 0x80000000, 7, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    dirs, files = {}, []
    header = struct.Struct("<IHHQQqqIIIIHH")
    out = ctypes.create_string_buffer(1 << 20)
    got = wintypes.DWORD()
    next_id = 0
    try:
        while True:
            request = struct.pack("<Qqq", next_id, 0, 0x7FFFFFFFFFFFFFFF)
            if not kernel32.DeviceIoControl(handle, 0x900B3, request, len(request), out, len(out),
                                            ctypes.byref(got), None):  # FSCTL_ENUM_USN_DATA
                if ctypes.get_last_error() == 38:  # ERROR_HANDLE_EOF
                    break
                raise ctypes.WinError(ctypes.get_last_error())
            data = out.raw[:got.value]
            next_id = struct.unpack_from("<Q", data)[0]
            pos = 8
            while pos < len(data):
                rec = header.unpack_from(data, pos)
                start = pos + rec[12]
                name = data[start:start + rec[11]].decode("utf-16-le", "surrogatepass")
                if rec[10] & 0x10:  # directory
                    dirs[rec[3]] = (rec[4], name)
                elif kind_of(name):
                    files.append((rec[4], name))
                pos += rec[0]
    finally:
        kernel32.CloseHandle(handle)

    resolved = {}

    def folder(ref):
        """Full folder path with trailing backslash, or None if skipped."""
        chain = []
        while ref not in resolved:
            if ref & 0xFFFFFFFFFFFF == 5:  # record 5 is always the drive root
                resolved[ref] = drive[:2] + "\\"
            elif ref not in dirs:
                resolved[ref] = None
            else:
                chain.append(ref)
                ref = dirs[ref][0]
        path = resolved[ref]
        for ref in reversed(chain):
            name = dirs[ref][1]
            skip = SKIP_ANYWHERE | SKIP_AT_ROOT if path and is_drive(path) else SKIP_ANYWHERE
            path = None if path is None or name.lower() in skip else f"{path}{name}\\"
            resolved[ref] = path
        return path

    return [base + name for parent, name in files if (base := folder(parent))]


def mft_helper(out_path, drives):
    """Entry point of the elevated process: writes {drive: [paths]} and exits."""
    result = {}
    for drive in drives:
        try:
            result[drive] = read_mft(drive)
        except OSError:
            pass  # a missing drive makes the caller walk it instead
    with open(out_path, "w", encoding="ascii") as f:
        json.dump(result, f)


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def list_elevated(drives, hwnd=None):
    """Run mft_helper behind a UAC prompt. Returns {} if the user declines."""
    fd, out_path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    args = ["--mft", out_path, *drives]
    if not getattr(sys, "frozen", False):
        args.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py"))
    # "C:\" would escape the closing quote, so drives travel as "C:"
    args = [a.rstrip("\\") for a in args]
    info = _ShellExecuteInfo(fMask=0x40, hwnd=hwnd, lpVerb="runas", lpFile=sys.executable,
                             lpParameters=subprocess.list2cmdline(args))
    info.cbSize = ctypes.sizeof(info)
    try:
        if not ctypes.WinDLL("shell32").ShellExecuteExW(ctypes.byref(info)):
            return {}
        kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
        kernel32.CloseHandle(info.hProcess)
        with open(out_path, encoding="ascii") as f:
            return {drive + "\\": paths for drive, paths in json.load(f).items()}
    except ValueError:  # helper died before writing
        return {}
    finally:
        os.unlink(out_path)


def find(roots, kinds, use_admin=False, hwnd=None):
    """Yield (path, kind, mtime_ns, size) for every root."""
    fast = [r for r in roots if is_drive(r) and is_ntfs(r)] if use_admin else []
    listed = list_elevated(fast, hwnd) if fast else {}
    for root in roots:
        if root not in listed:
            yield from walk(root, kinds)
            continue
        for path in listed[root]:
            kind = kind_of(path.rsplit("\\", 1)[1])
            if kind not in kinds:
                continue
            try:
                st = os.stat(long_path(path), follow_symlinks=False)
            except OSError:  # deleted meanwhile, or this user may not read it
                continue
            if not st.st_file_attributes & CLOUD_ONLY:
                yield path, kind, st.st_mtime_ns, st.st_size
