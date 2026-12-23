"""The Windows backend of theseed.fs: below a pinned root, every open is relative to the handle of the directory before.

`open_root(path)` opens the trusted directory once (CreateFileW with FILE_FLAG_BACKUP_SEMANTICS, which a directory needs):
like the posix backend's root descriptor, the path is its owner's trust declaration and is resolved once, links included.
Everything below it is reached the way the posix backend walks with openat: NtCreateFile with
OBJECT_ATTRIBUTES.RootDirectory set to the handle of the directory before, one component at a time, each opened with
FILE_OPEN_REPARSE_POINT, so that a reparse point is opened as itself and never followed, and then refused: symbolic links,
junctions, mount points and every other kind of reparse point alike (a listing reports each of them as a "link"). A file is
checked by its attributes (not a directory, not a reparse point) and its type (GetFileType: a disk file) before a byte of
it is read. Renaming or replacing the root, an ancestor of it or a directory on the way after it was opened therefore
redirects nothing: no name below the root is ever resolved as a path.

A component is also a plain name in the Windows sense: `..`, `.`, an empty name, one holding `/` or `\\`, `:` (which would
name an alternate data stream), a character Windows refuses in a name (`<>"|?*` and the controls), a trailing dot or space
(the Win32 layer strips them, so the name would mean another file) or a reserved device name (CON, PRN, AUX, NUL, COM1-9,
LPT1-9 and their superscript forms, CONIN$, CONOUT$, with any extension) is refused before anything is opened (EINVAL).

What a SaveRoot or a Scratch creates gets a protected DACL granting the current user alone full access: the Windows form
of 0700 and 0600, set by the create itself, so the inherited ACL never applies in between. A file is replaced by a new one
created exclusively next to it and renamed over it through its own handle (FileRenameInformationEx with POSIX semantics,
else FileRenameInformation, a bare name: the rename stays in the directory the file was created in). Removal sets the
delete disposition on a handle opened without following, so a link is removed itself.

Residuals, the same in kind as the posix backend's unless said otherwise:

* The root (and a Scratch's parent, a report's directory) is resolved by name once, when it is opened.
* A hard link inside a pack to a file elsewhere is read like any file (creating one needs write access to that file).
* CreateFileW opens a directory with backup semantics: a process whose token has SeBackupPrivilege enabled (an elevated
  administrator) is not access-checked for that one open of the root. Every open below the root is a normal access check.
* Every reparse point is refused, so a pack whose files are cloud placeholders (OneDrive Files On-Demand) or deduplicated
  cannot be read: copy it to a plain directory first.
* Names are matched as Windows matches them: without regard to case, and a short (8.3) name reaches the same entry.
"""

from __future__ import annotations

import contextlib
import errno
import os
import struct

from ._posix import check_spelling

NAME = "windows"
IS_WINDOWS = os.name == "nt"

_SUPERSCRIPTS = "¹²³"
RESERVED_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
                           | {f"COM{d}" for d in "123456789" + _SUPERSCRIPTS}
                           | {f"LPT{d}" for d in "123456789" + _SUPERSCRIPTS})
_REFUSED_CHARACTERS = frozenset('<>:"/\\|?*') | {chr(c) for c in range(32)}


def name_problem(name) -> str | None:
    """Why `name` cannot be one component of a path below a root on Windows (None when it can)."""
    if not isinstance(name, str) or name in ("", ".", ".."):
        return "is empty, `.` or `..`"
    refused = sorted(set(name) & _REFUSED_CHARACTERS)
    if refused:
        return "holds " + ("a separator" if set(refused) & {"/", "\\"} else "an alternate data stream marker" if ":" in refused
                           else "a character Windows refuses in a name")
    if name[-1] in ". ":
        return "ends in a dot or a space, which Windows strips"
    if name.split(".")[0].rstrip(" ").upper() in RESERVED_NAMES:
        return "is a device name Windows reserves"
    return None


def check_name(name) -> str:
    """`name` when it is a plain Windows name, else OSError EINVAL (nothing is opened)."""
    problem = name_problem(name)
    if problem is not None:
        raise OSError(errno.EINVAL, f"not a plain path below the root: a component {problem}")
    return name


def available() -> bool:
    """Whether this backend serves the running platform: Windows, with the system calls it needs."""
    return IS_WINDOWS and _LOADED


_LOADED = False

if IS_WINDOWS:     # pragma: no cover - exercised on Windows only
    import ctypes
    from ctypes import wintypes

    try:
        _ntdll = ctypes.WinDLL("ntdll")
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        _LOADED = True
    except OSError:
        _LOADED = False

if _LOADED:        # pragma: no cover - exercised on Windows only
    import msvcrt

    SYNCHRONIZE = 0x00100000
    DELETE = 0x00010000
    READ_CONTROL = 0x00020000
    FILE_READ_DATA = FILE_LIST_DIRECTORY = 0x0001
    FILE_WRITE_DATA = FILE_ADD_FILE = 0x0002
    FILE_APPEND_DATA = FILE_ADD_SUBDIRECTORY = 0x0004
    FILE_TRAVERSE = 0x0020
    FILE_READ_ATTRIBUTES = 0x0080
    FILE_WRITE_ATTRIBUTES = 0x0100
    SHARE_ALL = 0x1 | 0x2 | 0x4                     # read, write, delete: a pinned handle never locks anyone out
    FILE_OPEN, FILE_CREATE, FILE_OPEN_IF = 1, 2, 3
    FILE_DIRECTORY_FILE = 0x0001
    FILE_SYNCHRONOUS_IO_NONALERT = 0x0020
    FILE_NON_DIRECTORY_FILE = 0x0040
    FILE_OPEN_REPARSE_POINT = 0x00200000
    OBJ_CASE_INSENSITIVE = 0x0040
    FILE_ATTRIBUTE_DIRECTORY = 0x0010
    FILE_ATTRIBUTE_NORMAL = 0x0080
    FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    FILE_TYPE_DISK = 1
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    FileStandardInfo, FileAttributeTagInfo, FileFullDirectoryInfo, FileIdInfo = 1, 9, 14, 18
    FileRenameInformation, FileDispositionInformation = 10, 13
    FileDispositionInformationEx, FileRenameInformationEx = 64, 65
    FILE_RENAME_REPLACE_IF_EXISTS, FILE_RENAME_POSIX_SEMANTICS = 0x1, 0x2
    FILE_DISPOSITION_DELETE, FILE_DISPOSITION_POSIX_SEMANTICS = 0x1, 0x2
    FILE_DISPOSITION_IGNORE_READONLY_ATTRIBUTE = 0x10
    ERROR_NO_MORE_FILES = 18
    ERROR_ALREADY_EXISTS = 183
    TOKEN_QUERY, TokenUser = 0x0008, 1
    SE_FILE_OBJECT = 1
    OWNER_SECURITY_INFORMATION, DACL_SECURITY_INFORMATION = 0x1, 0x4
    SDDL_REVISION_1 = 1
    DIRECTORY_ACCESS = FILE_LIST_DIRECTORY | FILE_TRAVERSE | FILE_READ_ATTRIBUTES | SYNCHRONIZE
    LOOK_ACCESS = FILE_READ_ATTRIBUTES | SYNCHRONIZE      # attribute-only: no share mode can refuse it
    _UNSUPPORTED_CLASS = {0xC0000003, 0xC000000D, 0xC00000BB, 0xC0000002}  # invalid info class / parameter, not supported

    NTSTATUS = ctypes.c_long

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_wchar_p)]

    class OBJECT_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE),
                    ("ObjectName", ctypes.POINTER(UNICODE_STRING)), ("Attributes", wintypes.ULONG),
                    ("SecurityDescriptor", ctypes.c_void_p), ("SecurityQualityOfService", ctypes.c_void_p)]

    class IO_STATUS_BLOCK(ctypes.Structure):
        _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]

    class FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
        _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]

    class FILE_STANDARD_INFO(ctypes.Structure):
        _fields_ = [("AllocationSize", ctypes.c_longlong), ("EndOfFile", ctypes.c_longlong),
                    ("NumberOfLinks", wintypes.DWORD), ("DeletePending", wintypes.BOOLEAN),
                    ("Directory", wintypes.BOOLEAN)]

    class FILE_ID_INFO(ctypes.Structure):
        _fields_ = [("VolumeSerialNumber", ctypes.c_ulonglong), ("FileId", ctypes.c_ubyte * 16)]

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [("dwFileAttributes", wintypes.DWORD), ("ftCreationTime", wintypes.FILETIME),
                    ("ftLastAccessTime", wintypes.FILETIME), ("ftLastWriteTime", wintypes.FILETIME),
                    ("dwVolumeSerialNumber", wintypes.DWORD), ("nFileSizeHigh", wintypes.DWORD),
                    ("nFileSizeLow", wintypes.DWORD), ("nNumberOfLinks", wintypes.DWORD),
                    ("nFileIndexHigh", wintypes.DWORD), ("nFileIndexLow", wintypes.DWORD)]

    class FILE_RENAME_INFORMATION(ctypes.Structure):
        _fields_ = [("Flags", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE), ("FileNameLength", wintypes.ULONG),
                    ("FileName", wintypes.WCHAR * 1)]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", wintypes.BOOL)]

    def _prototype(function, restype, *argtypes):
        function.restype, function.argtypes = restype, list(argtypes)
        return function

    _NtCreateFile = _prototype(_ntdll.NtCreateFile, NTSTATUS, ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG,
                               ctypes.POINTER(OBJECT_ATTRIBUTES), ctypes.POINTER(IO_STATUS_BLOCK), ctypes.c_void_p,
                               wintypes.ULONG, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p,
                               wintypes.ULONG)
    _NtSetInformationFile = _prototype(_ntdll.NtSetInformationFile, NTSTATUS, wintypes.HANDLE,
                                       ctypes.POINTER(IO_STATUS_BLOCK), ctypes.c_void_p, wintypes.ULONG, ctypes.c_int)
    _RtlNtStatusToDosError = _prototype(_ntdll.RtlNtStatusToDosError, wintypes.ULONG, NTSTATUS)
    _CreateFileW = _prototype(_kernel32.CreateFileW, wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD,
                              wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _CloseHandle = _prototype(_kernel32.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
    _ReadFile = _prototype(_kernel32.ReadFile, wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                           ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
    _WriteFile = _prototype(_kernel32.WriteFile, wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
    _GetFileInformationByHandleEx = _prototype(_kernel32.GetFileInformationByHandleEx, wintypes.BOOL, wintypes.HANDLE,
                                               ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _GetFileInformationByHandle = _prototype(_kernel32.GetFileInformationByHandle, wintypes.BOOL, wintypes.HANDLE,
                                             ctypes.POINTER(BY_HANDLE_FILE_INFORMATION))
    _GetFileType = _prototype(_kernel32.GetFileType, wintypes.DWORD, wintypes.HANDLE)
    _CreateDirectoryW = _prototype(_kernel32.CreateDirectoryW, wintypes.BOOL, wintypes.LPCWSTR, ctypes.c_void_p)
    _GetCurrentProcess = _prototype(_kernel32.GetCurrentProcess, wintypes.HANDLE)
    _LocalFree = _prototype(_kernel32.LocalFree, ctypes.c_void_p, ctypes.c_void_p)
    _OpenProcessToken = _prototype(_advapi32.OpenProcessToken, wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
                                   ctypes.POINTER(wintypes.HANDLE))
    _GetTokenInformation = _prototype(_advapi32.GetTokenInformation, wintypes.BOOL, wintypes.HANDLE, ctypes.c_int,
                                      ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    _ConvertSidToStringSidW = _prototype(_advapi32.ConvertSidToStringSidW, wintypes.BOOL, ctypes.c_void_p,
                                         ctypes.POINTER(ctypes.c_void_p))
    _ConvertStringSecurityDescriptorToSecurityDescriptorW = _prototype(
        _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW, wintypes.BOOL, wintypes.LPCWSTR,
        wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG))
    _GetSecurityInfo = _prototype(_advapi32.GetSecurityInfo, wintypes.DWORD, wintypes.HANDLE, ctypes.c_int,
                                  wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                  ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                  ctypes.POINTER(ctypes.c_void_p))
    _ConvertSecurityDescriptorToStringSecurityDescriptorW = _prototype(
        _advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW, wintypes.BOOL, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG))

    class ACL_SIZE_INFORMATION(ctypes.Structure):
        _fields_ = [("AceCount", wintypes.DWORD), ("AclBytesInUse", wintypes.DWORD), ("AclBytesFree", wintypes.DWORD)]

    _GetAclInformation = _prototype(_advapi32.GetAclInformation, wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p,
                                    wintypes.DWORD, ctypes.c_int)
    _GetAce = _prototype(_advapi32.GetAce, wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD,
                         ctypes.POINTER(ctypes.c_void_p))

    # ------------------------------------------------------------------ errors

    _STATUS_ERRNO = {0xC0000034: errno.ENOENT, 0xC000003A: errno.ENOENT, 0xC0000056: errno.ENOENT,
                     0xC0000035: errno.EEXIST, 0xC0000033: errno.EINVAL, 0xC000000D: errno.EINVAL,
                     0xC00000BA: errno.EISDIR, 0xC0000103: errno.ENOTDIR, 0xC0000022: errno.EACCES,
                     0xC0000043: errno.EACCES, 0xC0000121: errno.EACCES, 0xC0000101: errno.ENOTEMPTY,
                     0xC0000106: errno.ENAMETOOLONG, 0xC000007F: errno.ENOSPC, 0xC000050B: errno.ELOOP,
                     0xC0000279: errno.ELOOP, 0xC0000061: errno.EPERM}
    _WIN32_ERRNO = {2: errno.ENOENT, 3: errno.ENOENT, 5: errno.EACCES, 32: errno.EACCES, 80: errno.EEXIST,
                    183: errno.EEXIST, 123: errno.EINVAL, 87: errno.EINVAL, 267: errno.ENOTDIR, 145: errno.ENOTEMPTY,
                    206: errno.ENAMETOOLONG, 112: errno.ENOSPC, 1921: errno.ELOOP}

    def _error(code: int | None, winerror: int, name=None) -> OSError:
        """An OSError whose errno says what happened (ENOENT, EEXIST, ...), with the standard English message for it."""
        if code is not None:
            return OSError(code, os.strerror(code), name)
        return OSError(0, ctypes.FormatError(winerror).strip(), name, winerror)

    def _status_error(status: int, name=None) -> OSError:
        status &= 0xFFFFFFFF
        return _error(_STATUS_ERRNO.get(status), _RtlNtStatusToDosError(status - (1 << 32) if status >= 1 << 31 else status),
                      name)

    def _last_error(name=None) -> OSError:
        code = ctypes.get_last_error()
        return _error(_WIN32_ERRNO.get(code), code, name)

    # ------------------------------------------------------------------ handles

    class Handle:
        """An open Windows handle, closed once (a context manager; one never closed is closed when collected)."""

        __slots__ = ("value",)

        def __init__(self, value: int):
            self.value = value

        def close(self) -> None:
            value, self.value = self.value, None
            if value is not None:
                _CloseHandle(value)

        def detach(self) -> int:
            value, self.value = self.value, None
            return value

        def __enter__(self) -> "Handle":
            return self

        def __exit__(self, *exc) -> None:
            self.close()

        def __del__(self):
            try:
                self.close()
            except Exception:           # the interpreter is shutting down
                pass

    class Borrowed:
        """A handle owned by something else (a C runtime descriptor): used, never closed here."""

        __slots__ = ("value",)

        def __init__(self, value: int):
            self.value = value

    _OBJECT_ATTRIBUTES_SIZE = ctypes.sizeof(OBJECT_ATTRIBUTES)

    def _nt_open(parent: Handle | None, name: str, access: int, *, disposition: int = FILE_OPEN, options: int = 0,
                 follow: bool = False, security=None) -> Handle:
        """NtCreateFile of `name` relative to `parent` (no parent: `name` is an NT path). Without `follow` the last
        component is opened with FILE_OPEN_REPARSE_POINT: a reparse point is opened as itself."""
        size = 2 * (len(name) + sum(1 for ch in name if ch > "\uffff"))      # UTF-16 code units, in bytes
        if size > 0xFFF0:
            raise OSError(errno.ENAMETOOLONG, os.strerror(errno.ENAMETOOLONG), name)
        text = UNICODE_STRING(size, size + 2, name)            # the structure keeps the converted buffer alive
        attributes = OBJECT_ATTRIBUTES(_OBJECT_ATTRIBUTES_SIZE, parent.value if parent is not None else None,
                                       ctypes.pointer(text), OBJ_CASE_INSENSITIVE, security, None)
        status_block = IO_STATUS_BLOCK()
        handle = wintypes.HANDLE()
        status = _NtCreateFile(ctypes.byref(handle), access | SYNCHRONIZE, ctypes.byref(attributes),
                               ctypes.byref(status_block), None, FILE_ATTRIBUTE_NORMAL, SHARE_ALL, disposition,
                               options | FILE_SYNCHRONOUS_IO_NONALERT | (0 if follow else FILE_OPEN_REPARSE_POINT),
                               None, 0)
        if status < 0:
            raise _status_error(status, name)
        return Handle(handle.value)

    def _information(handle: Handle, info_class: int, structure):
        info = structure()
        if not _GetFileInformationByHandleEx(handle.value, info_class, ctypes.byref(info), ctypes.sizeof(info)):
            raise _last_error()
        return info

    def attributes(handle: Handle) -> tuple[int, int]:
        """(attributes, reparse tag) of an open handle."""
        info = _information(handle, FileAttributeTagInfo, FILE_ATTRIBUTE_TAG_INFO)
        return info.FileAttributes, info.ReparseTag

    def kind_of(attrs: int) -> str:
        """"link" for a reparse point of any kind, "dir", or "file"."""
        if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
            return "link"
        return "dir" if attrs & FILE_ATTRIBUTE_DIRECTORY else "file"

    def identity(handle: Handle) -> tuple:
        """What an open file is, whatever its name: the volume serial number and the file ID."""
        try:
            info = _information(handle, FileIdInfo, FILE_ID_INFO)
            return info.VolumeSerialNumber, bytes(info.FileId)
        except OSError:
            info = BY_HANDLE_FILE_INFORMATION()
            if not _GetFileInformationByHandle(handle.value, ctypes.byref(info)):
                raise _last_error() from None
            return info.dwVolumeSerialNumber, (info.nFileIndexHigh << 32) | info.nFileIndexLow

    def fstat(handle: Handle) -> os.stat_result:
        """os.fstat of what `handle` is open on, through a C runtime descriptor of a new handle on it (closed again):
        its device and inode exactly as os.stat reports them for its path (what a report's walk compares with), read
        from the handle, never by a name."""
        fd = as_fd(reopen(handle, FILE_READ_ATTRIBUTES), os.O_RDONLY)
        try:
            return os.fstat(fd)
        finally:
            os.close(fd)

    def link_count(handle: Handle) -> int:
        """How many names (hard links) the file behind an open handle has."""
        return int(_information(handle, FileStandardInfo, FILE_STANDARD_INFO).NumberOfLinks)

    def deleted(handle: Handle) -> bool:
        """Whether the file or directory behind an open handle has been deleted (or is being deleted)."""
        try:
            info = _information(handle, FileStandardInfo, FILE_STANDARD_INFO)
        except OSError:
            return True
        return bool(info.DeletePending) or info.NumberOfLinks == 0

    def _refuse(kind: str, name) -> OSError:
        if kind == "link":
            return OSError(errno.ELOOP, "reparse points (symbolic links, junctions) are refused", name)
        if kind == "dir":
            return OSError(errno.EISDIR, os.strerror(errno.EISDIR), name)
        return OSError(errno.EINVAL, "not a regular file", name)

    # ------------------------------------------------------------------ the private ACL

    _SECURITY: dict[bool, ctypes.c_void_p] = {}

    def _sid_text(sid: int) -> str:
        text = ctypes.c_void_p()
        if not _ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise _last_error()
        try:
            return ctypes.wstring_at(text.value)
        finally:
            _LocalFree(text)

    def _token_sid(info_class: int) -> str:
        """The SID a token information class of this process names first (TokenUser, TokenOwner), as a string."""
        token = wintypes.HANDLE()
        if not _OpenProcessToken(_GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            raise _last_error()
        try:
            size = wintypes.DWORD()
            _GetTokenInformation(token, info_class, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            if not _GetTokenInformation(token, info_class, buffer, size, ctypes.byref(size)):
                raise _last_error()
            return _sid_text(ctypes.c_void_p.from_buffer(buffer).value)
        finally:
            _CloseHandle(token)

    def current_user_sid() -> str:
        """The SID of the user this process runs as, as a string."""
        return _token_sid(TokenUser)

    TokenOwner = 4
    INHERIT_ONLY_ACE = 0x08
    _ALLOW_TYPES = {0, 9}                       # ACCESS_ALLOWED_ACE, ACCESS_ALLOWED_CALLBACK_ACE: the SID at offset 8
    _OBJECT_ALLOW_TYPES = {5, 11}               # their object forms: never on a file system, refused if they are
    #: What lets another account read or change a file or what a directory holds: read, write and append data (list,
    #: add a file, add a directory), delete a child (whatever the child's own list says), delete, change the access list
    #: or the owner, and the generic rights that include them.
    _REACH = (0x0001 | 0x0002 | 0x0004 | 0x0040 | 0x00010000 | 0x00040000 | 0x00080000 | 0x10000000 | 0x40000000
              | 0x80000000)
    _TRUSTED = {"S-1-5-18", "S-1-5-32-544"}    # SYSTEM, Administrators
    #: OWNER RIGHTS: whoever owns the thing, and nobody else. What `os.mkdir(path, 0o700)` and `tempfile.mkdtemp` give since
    #: Python 3.12.4, instead of the user's own name
    _OWNER_RIGHTS = "S-1-3-4"

    def privacy_problem(handle: Handle) -> str | None:
        """Why what `handle` is open on is not this user's alone (None when it is): owned by another account than the
        user or the owner this process gives what it makes, no access list at all, or an allow entry that lets an
        account other than those, SYSTEM and Administrators read or change it."""
        descriptor = ctypes.c_void_p()
        owner, group, dacl, sacl = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        with reopen(handle, READ_CONTROL | FILE_READ_ATTRIBUTES) as readable:
            code = _GetSecurityInfo(readable.value, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                                    ctypes.byref(owner), ctypes.byref(group), ctypes.byref(dacl), ctypes.byref(sacl),
                                    ctypes.byref(descriptor))
        if code:
            raise _error(_WIN32_ERRNO.get(code), code)
        try:
            mine = {current_user_sid(), _token_sid(TokenOwner)}
            found = _sid_text(owner.value)
            if found not in mine:
                return f"it is owned by another account ({found})"
            mine.add(_OWNER_RIGHTS)                    # (the owner is this user's, so these rights are)
            if not dacl.value:
                return "it has no access list, which lets everyone in"
            size = ACL_SIZE_INFORMATION()
            if not _GetAclInformation(dacl.value, ctypes.byref(size), ctypes.sizeof(size), 2):     # AclSizeInformation
                raise _last_error()
            for index in range(size.AceCount):
                ace = ctypes.c_void_p()
                if not _GetAce(dacl.value, index, ctypes.byref(ace)):
                    raise _last_error()
                kind, flags = ctypes.c_ubyte.from_address(ace.value).value, ctypes.c_ubyte.from_address(ace.value + 1).value
                if flags & INHERIT_ONLY_ACE:
                    continue
                if kind in _OBJECT_ALLOW_TYPES:
                    return "its access list holds an object entry"
                if kind not in _ALLOW_TYPES:
                    continue
                if not wintypes.DWORD.from_address(ace.value + 4).value & _REACH:
                    continue
                who = _sid_text(ace.value + 8)
                if who not in mine | _TRUSTED:
                    return f"its access list lets {who} read or change it"
            return None
        finally:
            _LocalFree(descriptor)

    def private_security(directory: bool):
        """A security descriptor whose protected DACL grants the current user alone full access (inherited by what is
        made inside, for a directory): the Windows form of 0700 and 0600. Made once per process."""
        held = _SECURITY.get(directory)
        if held is None:
            sddl = f"D:P(A;{'OICI' if directory else ''};FA;;;{current_user_sid()})"
            held = ctypes.c_void_p()
            if not _ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, SDDL_REVISION_1, ctypes.byref(held),
                                                                        None):
                raise _last_error()
            _SECURITY[directory] = held          # kept for the life of the process
        return held.value

    def security_text(handle: Handle) -> str:
        """The DACL of what an open handle is open on, in SDDL (what a test compares with the private ACL)."""
        descriptor = ctypes.c_void_p()
        owner, group, dacl, sacl = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        what = DACL_SECURITY_INFORMATION
        with reopen(handle, READ_CONTROL | FILE_READ_ATTRIBUTES) as readable:
            code = _GetSecurityInfo(readable.value, SE_FILE_OBJECT, what, ctypes.byref(owner), ctypes.byref(group),
                                    ctypes.byref(dacl), ctypes.byref(sacl), ctypes.byref(descriptor))
        if code:
            raise _error(_WIN32_ERRNO.get(code), code)
        try:
            return _dacl_text(descriptor)
        finally:
            _LocalFree(descriptor)

    def private_text(directory: bool) -> str:
        """The private ACL `private_security` sets, in SDDL as `security_text` spells it. Windows writes some SIDs as
        their short alias (the built-in Administrator account becomes LA), so a test compares with this, not with a
        string built from the SID."""
        return _dacl_text(private_security(directory))

    def _dacl_text(descriptor) -> str:
        text = ctypes.c_void_p()
        if not _ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, SDDL_REVISION_1,
                                                                    DACL_SECURITY_INFORMATION, ctypes.byref(text),
                                                                    None):
            raise _last_error()
        try:
            return ctypes.wstring_at(text.value)
        finally:
            _LocalFree(text)

    # ------------------------------------------------------------------ opening by path: the trusted roots only

    def open_path(path, *, directory: bool = True, follow: bool = True) -> Handle:
        """A handle for the file or directory at `path`, resolved by name (a root is its owner's trust declaration). A
        path holding NUL is refused (OSError EINVAL): the call would cut it there and open a shorter path."""
        flags = FILE_FLAG_BACKUP_SEMANTICS | (0 if follow else FILE_FLAG_OPEN_REPARSE_POINT)
        access = DIRECTORY_ACCESS if directory else LOOK_ACCESS
        value = _CreateFileW(check_spelling(os.fspath(path)), access, SHARE_ALL, None, OPEN_EXISTING, flags, None)
        if value is None or value == INVALID_HANDLE_VALUE:
            raise _last_error(os.fspath(path))
        return Handle(value)

    def open_root(path) -> Handle:
        """The directory `path`, opened once (links in `path` resolved), held as the root everything is reached from.
        OSError ENOTDIR when it is not a directory."""
        handle = open_path(path)
        try:
            attrs, _ = attributes(handle)
            if not attrs & FILE_ATTRIBUTE_DIRECTORY:
                raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), os.fspath(path))
            return handle
        except BaseException:
            handle.close()
            raise

    def path_identity(path, follow: bool = False):
        """The identity of what `path` names now (None when nothing is there)."""
        try:
            with open_path(path, directory=False, follow=follow) as handle:
                return identity(handle)
        except OSError:
            return None

    def make_private_directory(path) -> None:
        """Make the directory `path` (its parent must exist) with the private ACL. OSError EEXIST when it is there."""
        security = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), private_security(True), False)
        if not _CreateDirectoryW(os.fspath(path), ctypes.byref(security)):
            raise _last_error(os.fspath(path))

    # ------------------------------------------------------------------ the walk

    def reopen(handle: Handle, access: int = DIRECTORY_ACCESS) -> Handle:
        """A new handle, with its own position, for what `handle` is open on (an empty name relative to it)."""
        return _nt_open(handle, "", access, follow=True)

    def walk(start: Handle, parts, *, create: bool = False, private: bool = False,
             access: int = DIRECTORY_ACCESS) -> Handle:
        """A handle for the directory `start/parts[0]/...`: each component is opened relative to the handle of the one
        before it, as itself (a reparse point is refused: ELOOP), and must be a directory (ENOTDIR). With `create` a
        missing one is made (with the private ACL when `private`). The caller closes the handle; an empty `parts` is a
        new handle on `start` itself."""
        parts = [check_name(part) for part in parts]
        if not parts:
            return reopen(start, access)
        parent, current = start, None
        try:
            for part in parts:
                following = _open_directory(parent, part, access, create, private)
                if current is not None:
                    current.close()
                current = parent = following
                attrs, _ = attributes(current)
                if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                    raise _refuse("link", part)
                if not attrs & FILE_ATTRIBUTE_DIRECTORY:
                    raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), part)
            return current
        except BaseException:
            if current is not None:
                current.close()
            raise

    def _open_directory(parent: Handle, name: str, access: int, create: bool, private: bool) -> Handle:
        """One step of a walk: the directory `name` of `parent`, opened as itself (made when `create` and missing). A
        file there is ENOTDIR, a link to a file ELOOP."""
        try:
            return _nt_open(parent, name, access, options=FILE_DIRECTORY_FILE)
        except FileNotFoundError:
            if not create:
                raise
        except NotADirectoryError:
            if _entry_kind(parent, name) == "link":
                raise _refuse("link", name) from None
            raise
        try:
            return _nt_open(parent, name, access, disposition=FILE_CREATE, options=FILE_DIRECTORY_FILE,
                            security=private_security(True) if private else None)
        except FileExistsError:                          # made by someone else meanwhile: opened as found
            return _nt_open(parent, name, access, options=FILE_DIRECTORY_FILE)

    def _entry_kind(directory: Handle, name: str) -> str | None:
        """What the entry `name` of an open directory is (an attribute-only open, never following); None when there is
        none."""
        try:
            with _nt_open(directory, check_name(name), LOOK_ACCESS) as handle:
                return kind_of(attributes(handle)[0])
        except FileNotFoundError:
            return None

    def entry_kind(directory: Handle, name: str) -> str | None:
        """"link", "dir", "file" or None for the entry `name` of an open directory, as itself."""
        return _entry_kind(directory, name)

    def entry_identity(directory: Handle, name: str):
        """The identity of the entry `name` of an open directory, as itself (an attribute-only open)."""
        with _nt_open(directory, check_name(name), LOOK_ACCESS) as handle:
            return identity(handle)

    def make_directory(directory: Handle, name: str, *, private: bool, access: int = DIRECTORY_ACCESS) -> Handle:
        """Make the directory `name` in an open directory, exclusively (an existing name, a link included, is EEXIST),
        and return a handle on it; the private ACL when `private`."""
        return _nt_open(directory, check_name(name), access, disposition=FILE_CREATE, options=FILE_DIRECTORY_FILE,
                        security=private_security(True) if private else None)

    @contextlib.contextmanager
    def _parent(start: Handle, parts):
        """The directory `start/parts...` for one step: `start` itself when `parts` is empty, else a walk's handle."""
        if not parts:
            yield start
            return
        with walk(start, parts) as handle:
            yield handle

    def kind(start: Handle, parts) -> str | None:
        """The kind of `start/parts...` as itself: the directories on the way are walked (a link there raises OSError),
        the last entry is looked at; the root itself is "dir" until it is deleted."""
        parts = list(parts)
        if not parts:
            return None if deleted(start) else "dir"
        with _parent(start, parts[:-1]) as parent:
            return _entry_kind(parent, parts[-1])

    def _directory_entries(handle: Handle):
        """(name, attributes) of every entry of an open directory, read in batches as they are wanted."""
        size = 64 * 1024
        buffer = ctypes.create_string_buffer(size)
        while True:
            if not _GetFileInformationByHandleEx(handle.value, FileFullDirectoryInfo, buffer, size):
                code = ctypes.get_last_error()
                if code == ERROR_NO_MORE_FILES:
                    return
                raise _error(_WIN32_ERRNO.get(code), code)
            raw = buffer.raw
            offset = 0
            while True:
                following, = struct.unpack_from("<I", raw, offset)
                attrs, length = struct.unpack_from("<II", raw, offset + 56)
                name = raw[offset + 68:offset + 68 + length].decode("utf-16-le", "surrogatepass")
                if name not in (".", ".."):
                    yield name, attrs
                if not following:
                    break
                offset += following

    def scan(start: Handle, parts, meter=None) -> list[tuple[str, str]]:
        """(name, kind) of every entry of the directory `start/parts...`, sorted, read through a handle of its own; every
        entry is charged to `meter` before it is looked at."""
        found = []
        with walk(start, parts) as directory:
            for name, attrs in _directory_entries(directory):
                if meter is not None:
                    meter.entry()
                found.append((name, kind_of(attrs)))
        found.sort()
        return found

    def open_file(start: Handle, parts, access: int = FILE_READ_DATA | FILE_READ_ATTRIBUTES) -> Handle:
        """A handle for the regular file `start/parts...`: the directories walked, the file opened as itself and checked
        (a reparse point: ELOOP; a directory or anything but a disk file: EINVAL) before it is returned."""
        parts = list(parts)
        if not parts:
            raise OSError(errno.EINVAL, "not a regular file")
        for part in parts:
            check_name(part)
        with _parent(start, parts[:-1]) as parent:
            handle = _nt_open(parent, parts[-1], access)
        try:
            attrs, _ = attributes(handle)
            found = kind_of(attrs)
            if found != "file":
                raise _refuse(found if found == "link" else "other", parts[-1])
            if _GetFileType(handle.value) != FILE_TYPE_DISK:
                raise _refuse("other", parts[-1])
            return handle
        except BaseException:
            handle.close()
            raise

    def read(start: Handle, parts, limit: int) -> bytes:
        """At most `limit + 1` bytes of the regular file `start/parts...` (see open_file)."""
        with open_file(start, parts) as handle:
            return read_open(handle, limit, parts[-1])

    def read_open(handle: Handle, limit: int, name: str = "") -> bytes:
        """At most `limit + 1` bytes of the file `handle` is open on, from where its position is."""
        chunks, got, want = [], 0, limit + 1
        buffer = ctypes.create_string_buffer(min(max(want, 1), 1 << 20))
        while got < want:
            count = wintypes.DWORD()
            if not _ReadFile(handle.value, buffer, min(len(buffer), want - got), ctypes.byref(count), None):
                raise _last_error(name)
            if not count.value:
                break
            chunks.append(buffer.raw[:count.value])
            got += count.value
        return b"".join(chunks)

    # ------------------------------------------------------------------ writing below an open directory

    def create_file(directory: Handle, name: str, *, private: bool) -> Handle:
        """Create the file `name` in an open directory exclusively (an existing name, a link included, is EEXIST), open
        for writing, renaming and removing; the private ACL when `private`, else the inherited one."""
        return _nt_open(directory, check_name(name), FILE_WRITE_DATA | FILE_READ_ATTRIBUTES | DELETE,
                        disposition=FILE_CREATE, options=FILE_NON_DIRECTORY_FILE,
                        security=private_security(False) if private else None)

    def _open_single(directory: Handle, name: str, access: int, private: bool) -> Handle:
        """The file `name` of an open directory (made, empty, when missing) with `access`: a reparse point, a directory,
        anything but a disk file, or a file with other names (hard links: a change through this one would change them
        too, EMLINK) is refused before a byte is written."""
        handle = _nt_open(directory, check_name(name), access | FILE_READ_ATTRIBUTES, disposition=FILE_OPEN_IF,
                          options=FILE_NON_DIRECTORY_FILE, security=private_security(False) if private else None)
        try:
            found = kind_of(attributes(handle)[0])
            if found != "file" or _GetFileType(handle.value) != FILE_TYPE_DISK:
                raise _refuse(found if found != "file" else "other", name)
            if link_count(handle) > 1:
                raise OSError(errno.EMLINK, "a file with other links (hard links) is refused", name)
            return handle
        except BaseException:
            handle.close()
            raise

    def open_append(directory: Handle, name: str, *, private: bool) -> Handle:
        """The file `name` of an open directory opened for appending only (see `_open_single`)."""
        return _open_single(directory, name, FILE_APPEND_DATA, private)

    def open_lock(directory: Handle, name: str, *, private: bool) -> Handle:
        """The file `name` of an open directory opened to be locked (read and write access, see `_open_single`)."""
        return _open_single(directory, name, FILE_READ_DATA | FILE_WRITE_DATA, private)

    def as_fd(handle: Handle, flags: int) -> int:
        """A C runtime descriptor that owns the handle from now on (binary mode)."""
        fd = msvcrt.open_osfhandle(handle.value, flags | os.O_BINARY)
        handle.detach()
        return fd

    def fd_handle(fd: int) -> Borrowed:
        """The handle behind a C runtime descriptor, borrowed: the descriptor still owns it."""
        return Borrowed(msvcrt.get_osfhandle(fd))

    def _set_information(handle: Handle, info_class: int, data) -> int:
        status_block = IO_STATUS_BLOCK()
        return _NtSetInformationFile(handle.value, ctypes.byref(status_block), ctypes.byref(data), ctypes.sizeof(data),
                                     info_class)

    def rename_over(handle: Handle, name: str, *, replace: bool = True) -> None:
        """Rename the file open as `handle` to `name` in the directory it is in, replacing what is there (a bare name:
        the rename never leaves that directory). POSIX semantics where the file system has them. Without `replace` an
        entry of that name stays and the rename fails (FileExistsError): a name given exclusively."""
        encoded = check_name(name).encode("utf-16-le", "surrogatepass")
        offset = FILE_RENAME_INFORMATION.FileName.offset
        buffer = (ctypes.c_char * max(offset + len(encoded), ctypes.sizeof(FILE_RENAME_INFORMATION)))()
        info = FILE_RENAME_INFORMATION.from_buffer(buffer)
        info.RootDirectory, info.FileNameLength = None, len(encoded)
        ctypes.memmove(ctypes.addressof(buffer) + offset, encoded, len(encoded))
        status = None
        for info_class, flags in ((FileRenameInformationEx,
                                   (FILE_RENAME_REPLACE_IF_EXISTS if replace else 0) | FILE_RENAME_POSIX_SEMANTICS),
                                  (FileRenameInformation, 1 if replace else 0)):
            info.Flags = flags
            status = _set_information(handle, info_class, buffer)
            if status >= 0:
                return
            if (status & 0xFFFFFFFF) not in _UNSUPPORTED_CLASS:
                break
        raise _status_error(status, name)

    def delete(handle: Handle) -> None:
        """Delete what `handle` is open on (it needs DELETE access): its name goes now (POSIX semantics) or when the last
        handle closes."""
        flags = wintypes.ULONG(FILE_DISPOSITION_DELETE | FILE_DISPOSITION_POSIX_SEMANTICS
                               | FILE_DISPOSITION_IGNORE_READONLY_ATTRIBUTE)
        status = _set_information(handle, FileDispositionInformationEx, flags)
        if status < 0 and (status & 0xFFFFFFFF) in _UNSUPPORTED_CLASS:
            status = _set_information(handle, FileDispositionInformation, wintypes.BOOLEAN(True))
        if status < 0:
            raise _status_error(status)

    def remove_entry(directory: Handle, name: str) -> bool:
        """Remove the entry `name` of an open directory when it is a file or a link (the link itself); True when
        something was removed. A directory is refused (EISDIR)."""
        try:
            handle = _nt_open(directory, check_name(name), DELETE | FILE_READ_ATTRIBUTES)
        except FileNotFoundError:
            return False
        with handle:
            if kind_of(attributes(handle)[0]) == "dir":
                raise _refuse("dir", name)
            delete(handle)
        return True

    def remove_tree(directory: Handle) -> list[str]:
        """Remove everything below an open directory through handles alone (a link is removed, never followed); what
        could not be removed, one line each."""
        problems: list[str] = []
        try:
            entries = list(_directory_entries(directory))
        except OSError as exc:
            return [f"cannot be listed ({exc.strerror or exc})"]
        for name, _attrs in entries:
            try:
                handle = _nt_open(directory, name, DELETE | FILE_READ_ATTRIBUTES)
            except OSError as exc:
                problems.append(f"{name}: {exc.strerror or exc}")
                continue
            with handle:
                try:
                    if kind_of(attributes(handle)[0]) == "dir":
                        with reopen(handle) as inside:
                            problems += [f"{name}/{p}" for p in remove_tree(inside)]
                    delete(handle)
                except OSError as exc:
                    problems.append(f"{name}: {exc.strerror or exc}")
        return problems

    def write_all(handle: Handle, data: bytes) -> None:
        view = memoryview(data)
        while view:
            count = wintypes.DWORD()
            chunk = view[:1 << 20]
            buffer = (ctypes.c_char * len(chunk)).from_buffer_copy(chunk)
            if not _WriteFile(handle.value, buffer, len(chunk), ctypes.byref(count), None):
                raise _last_error()
            view = view[count.value:]
