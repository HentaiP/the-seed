"""The Seed SDK file access: the one place that opens files.

`PackRoot.open(path)` opens a trusted directory once; every read, listing and look below it (`read_bytes`, `listdir`,
`exists`, `kind`) walks down from that descriptor one component at a time, never following a link, and a file is checked
with fstat before a byte of it is read. `Scratch` is a private temporary directory written and removed through
descriptors (`Scratch.root()` reads it back the same way); reports are written by an atomic replace (`write_report`).
`backend_name()` says which backend serves this platform: "posix", or "fallback" where there are no descriptor-relative
calls (paths are then checked and opened by name).
"""

from ._posix import HAVE_DIR_FD, open_beneath
from .access import (Entry, PackRoot, backend_name, is_dir_beneath, is_link_beneath, kind_beneath, lexists_beneath,
                     read_limited, safe_file, scan_beneath, single_root)
from .reports import UnsafeReportPath, report_identity, report_target, write_report
from .scratch import Scratch, ScratchError, create_scratch, fs_support_problem

__all__ = ["Entry", "HAVE_DIR_FD", "PackRoot", "Scratch", "ScratchError", "UnsafeReportPath", "backend_name",
           "create_scratch", "fs_support_problem", "is_dir_beneath", "is_link_beneath", "kind_beneath",
           "lexists_beneath", "open_beneath", "read_limited", "report_identity", "report_target", "safe_file",
           "scan_beneath", "single_root", "write_report"]
