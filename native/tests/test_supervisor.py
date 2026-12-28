from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest



class SupervisorTests(unittest.TestCase):
    def test_restarts_crashed_child_and_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            child_pidfile = root / "child.pid"
            sup_pidfile = root / "sup.pid"
            child_py = root / "child.py"
            child_py.write_text("import time\nprint('child started', flush=True)\ntime.sleep(60)\n", encoding="utf-8")
            sup_py = Path(__file__).resolve().parents[1] / "moonrise_core" / "supervisor.py"
            proc = subprocess.Popen([
                sys.executable, str(sup_py),
                "--child-pidfile", str(child_pidfile),
                "--supervisor-pidfile", str(sup_pidfile),
                "--log", str(root / "child.log"),
                "--restart-delay", "0.2",
                "--", sys.executable, str(child_py),
            ])
            try:
                deadline = time.time() + 10
                first_pid = None
                while time.time() < deadline:
                    if child_pidfile.exists() and sup_pidfile.exists():
                        txt = child_pidfile.read_text().strip()
                        if txt and int(txt) in [int(txt)] and self._alive(int(txt)):
                            first_pid = int(txt)
                            break
                    time.sleep(0.1)
                self.assertIsNotNone(first_pid, "supervisor did not start child")

                # Simulate crash -> supervisor must restart with a different PID.
                os.kill(first_pid, signal.SIGKILL)
                second_pid = None
                deadline = time.time() + 10
                while time.time() < deadline:
                    if child_pidfile.exists():
                        txt = child_pidfile.read_text().strip()
                        if txt and int(txt) != first_pid and self._alive(int(txt)):
                            second_pid = int(txt)
                            break
                    time.sleep(0.1)
                self.assertIsNotNone(second_pid, "supervisor did not restart crashed child")
                self.assertEqual(proc.poll(), None, "supervisor process itself should stay running")

                # Graceful SIGTERM -> supervisor stops child and removes pidfiles.
                proc.terminate()
                self.assertEqual(proc.wait(timeout=10), 0)
                self.assertFalse(child_pidfile.exists())
                self.assertFalse(sup_pidfile.exists())
                time.sleep(0.3)
                self.assertFalse(self._alive(second_pid), "child should have been terminated by supervisor shutdown")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    @staticmethod
    def _alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True


if __name__ == "__main__":
    unittest.main()
