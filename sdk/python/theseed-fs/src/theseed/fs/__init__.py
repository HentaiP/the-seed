"""The Seed SDK file access: the one place that opens files.

Everything below a trusted root is reached from that root one component at a time, never following a link, and a file is
checked with fstat before a byte of it is read (`open_beneath`, `scan_beneath`, `read_limited`); `Scratch` is a private
temporary directory written and removed through descriptors; reports are written by an atomic replace
(`write_report`). Where the platform has no descriptor-relative calls the reads fall back to path-based access
(`HAVE_DIR_FD` says which).
"""

from ._posix import HAVE_DIR_FD, open_beneath
from .access import read_limited, safe_file, scan_beneath, single_root
from .reports import UnsafeReportPath, report_identity, report_target, write_report
from .scratch import Scratch, ScratchError, create_scratch, fs_support_problem

__all__ = ["HAVE_DIR_FD", "Scratch", "ScratchError", "UnsafeReportPath", "create_scratch", "fs_support_problem",
           "open_beneath", "read_limited", "report_identity", "report_target", "safe_file", "scan_beneath",
           "single_root", "write_report"]
