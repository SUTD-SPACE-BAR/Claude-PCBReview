"""Workers do not outlive the process that started them."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = """
import os, sys, time
from pcbreview.solvepool import SolvePool
def who(_):
    time.sleep(0.2)
    return os.getpid()
if __name__ == "__main__":
    pool = SolvePool(workers=2, warm=False)
    print(*{pool.submit(who, k).result() for k in range(2)}
          | {f.result() for f in [pool.submit(who, k) for k in range(4)]}, flush=True)
    time.sleep(60)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="kills a process the POSIX way")
def test_workers_end_when_their_process_is_killed(tmp_path):
    """A run stopped by a timeout left nine behind, every time."""
    script = tmp_path / "run.py"
    script.write_text(SCRIPT)
    run = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE,
                           text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    workers = [int(pid) for pid in run.stdout.readline().split()]
    assert workers
    run.send_signal(signal.SIGKILL)
    run.wait()

    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    until = time.time() + 10
    while time.time() < until and any(map(alive, workers)):
        time.sleep(0.1)
    assert not [pid for pid in workers if alive(pid)]
