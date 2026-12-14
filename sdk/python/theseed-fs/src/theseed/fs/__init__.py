"""The Seed SDK file access: the one place that opens files.

`PackRoot` opens a trusted directory once and reaches everything below it from that descriptor, one component at a
time, never following a link; `Scratch` is a private temporary directory written and removed through descriptors;
reports are written by an atomic replace. `backend_name()` says which backend serves this platform.
"""

__all__: list[str] = []
