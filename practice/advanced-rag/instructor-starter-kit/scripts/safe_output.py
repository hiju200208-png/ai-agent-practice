"""Safe JSON report output for ingest.py / eval_parsers.py (B03-23D, DEFECT-02).

check_output_path() runs before any parsing or client creation and refuses an output path that
  - is a directory, or whose parent directory does not exist (nothing is created implicitly), or
  - is the same file as a protected input (source PDF, questions JSON), however it is spelled:
    relative/absolute, "..", letter case on case-insensitive filesystems (normcase + samefile),
    symbolic links and Windows junctions (realpath), and hard links (samefile: same device + inode).

atomic_write_text() writes a temp file in the target directory, fsyncs it and os.replace()s it onto the
target, so a failed save leaves the previous file untouched and removes the temp file. os.replace swaps the
directory entry; it never writes into the existing file's data, so even a link that appeared after the check
cannot make the report overwrite an input's bytes.

Limits (documented in reports/B03_23D_BLOCKING_DEFECT_REMEDIATION_REPORT.md): the check and the replace are
not one atomic operation. Another process that renames or re-links files in the same directory between them
is outside this protection; the identity check is repeated immediately before the replace to narrow that window.
"""
from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path


class UnsafeOutputPath(ValueError):
    pass


def _key(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _same_file(out: Path, src: Path) -> bool:
    if _key(out) == _key(src):
        return True
    try:
        return os.path.samefile(out, src)
    except OSError:  # one of them does not exist (yet): not the same existing file
        return False


def check_output_path(out: Path, protected: list[Path]) -> Path:
    out = Path(out)
    if out.is_dir():
        raise UnsafeOutputPath(f"output path is a directory: {out}")
    parent = Path(os.path.abspath(out)).parent
    if not parent.is_dir():
        raise UnsafeOutputPath(f"output directory does not exist: {parent}")
    for src in protected:
        if src is not None and _same_file(out, Path(src)):
            raise UnsafeOutputPath(f"output path is the same file as the input {Path(src).name}; "
                                   "choose a different report path")
    return out


def atomic_write_text(path: Path, text: str, protected: list[Path] = ()) -> None:
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        check_output_path(path, list(protected))  # re-check right before the swap (narrows the race window)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
