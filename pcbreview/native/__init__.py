"""The two C++ programs this ships, compiled on first use.

`route.cpp` is the grid router behind `pcbreview.router`; `pinassign.cpp` the
router and annealer behind `pcbreview.pinassign`. Both walk grids of millions of
cells, which Python cannot.

They are source and not binaries, so there is nothing to trust and nothing to
build per platform: any C++17 compiler does, once, into the OS cache. The name
carries a hash of the source, so a new version is compiled again and an old
one is never run by mistake. Everything else in this tool works without a
compiler, and what needs one says so by name.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_COMPILERS = ("c++", "g++", "clang++")
TIMEOUT_S = 180.0


class CompilerError(Exception):
    """Raised when no compiler is found, or when it refuses the source."""


def find_compiler() -> str | None:
    """`$PCBREVIEW_CXX`, else the first C++ compiler on the path."""
    for name in (os.environ.get("PCBREVIEW_CXX"), *_COMPILERS):
        found = shutil.which(name) if name else None
        if found:
            return found
    return None


def build(name: str, extra=()) -> Path:
    """The compiled `name`.cpp, compiling it if this source never was."""
    from pcbreview.solvestore import _os_cache_dir

    source = HERE / f"{name}.cpp"
    digest = hashlib.sha256(source.read_bytes()
                            + " ".join(extra).encode()).hexdigest()[:12]
    suffix = ".exe" if sys.platform == "win32" else ""
    target = _os_cache_dir() / "pcbreview" / "native" / f"{name}-{digest}{suffix}"
    if target.exists():
        return target
    compiler = find_compiler()
    if compiler is None:
        raise CompilerError(
            f"{name}.cpp needs a C++17 compiler and none was found (looked for "
            f"{', '.join(_COMPILERS)}). Install one — on macOS "
            f"`xcode-select --install`, on Debian `apt install g++` — or name "
            f"it in PCBREVIEW_CXX")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Compiled beside the target and moved into place, so a run that is
    # interrupted leaves no half-written program behind to be used next time.
    handle, temporary = tempfile.mkstemp(dir=target.parent, suffix=suffix)
    os.close(handle)
    done = subprocess.run(
        [compiler, "-O2", "-std=c++17", *extra, "-o", temporary, str(source)],
        capture_output=True, text=True, timeout=TIMEOUT_S)
    if done.returncode:
        os.unlink(temporary)
        raise CompilerError(f"{compiler} could not compile {source.name}:\n"
                            f"{done.stderr.strip()[:2000]}")
    os.chmod(temporary, 0o755)
    os.replace(temporary, target)
    return target
