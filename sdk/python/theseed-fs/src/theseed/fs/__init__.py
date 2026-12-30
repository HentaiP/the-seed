"""The Seed SDK file access: the one place that opens files.

`PackRoot.open(path)` opens a trusted directory once; every read, listing and look below it (`read_bytes`, `listdir`,
`exists`, `kind`) walks down from that descriptor one component at a time, never following a link, and a file is checked
with fstat before a byte of it is read. `Scratch` is a private temporary directory written and removed through
descriptors (`Scratch.root()` reads it back the same way); reports are written by an atomic replace (`write_report`). A
file the user names on the command line (a models file, an avatar, a script of actions) is read by `read_named`:
bounded, a regular file only, never blocking on a FIFO (with `unshared_write`, also one no other user may change:
SharedWrite otherwise). `discard_output(stream)` points a stream whose reader is gone at the null device. `SaveRoot.open(path, create=True)` is the one writable root, a
save directory pinned the same way: directories 0700, files 0600, atomic replace and append relative to its descriptor,
links and special files refused; who may write it at a time has its `Lease` (`theseed.fs.lease`). `backend_name()` says which backend serves this platform: "posix"; "windows", where the
root is a handle and everything below it is opened relative to the handle of the directory before, reparse points
refused and what is made given an owner-only DACL (`theseed.fs._windows`, which also lists what it leaves open); or
"fallback" where there is neither (paths are then checked and opened by name).
"""

from ._posix import HAVE_DIR_FD, open_beneath
from .access import (Entry, PackRoot, SharedWrite, backend_name, discard_output, is_dir_beneath, is_link_beneath,
                     kind_beneath, lexists_beneath, read_limited, read_named, safe_file, scan_beneath, single_root)
from .lease import Lease, LeaseEnded, LeaseHeld
from .reports import Boundary, UnsafeReportPath, report_identity, report_target, write_report
from .saves import NotPrivate, SaveRoot
from .scratch import Scratch, ScratchError, create_scratch, fs_support_problem

__all__ = ["Boundary", "Entry", "HAVE_DIR_FD", "Lease", "LeaseEnded", "LeaseHeld", "NotPrivate", "PackRoot", "SaveRoot", "Scratch", "ScratchError", "SharedWrite", "UnsafeReportPath",
           "backend_name",
           "create_scratch", "discard_output", "fs_support_problem", "is_dir_beneath", "is_link_beneath", "kind_beneath",
           "lexists_beneath", "open_beneath", "read_limited", "read_named", "report_identity", "report_target",
           "safe_file", "scan_beneath", "single_root", "write_report"]
