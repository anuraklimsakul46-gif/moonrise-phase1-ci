"""Tiny deterministic process supervisor for Moonrise daemon and local web host.

Restarts a crashed child process (respecting SIGTERM/SIGINT shutdown), tracks PID files,
and never invokes a shell. Used by the FreeBSD rc.d/moonrise service.
"""
from __future__ import annotations

import argparse
import grp
import os
from pathlib import Path
import pwd
import signal
import subprocess
import sys
import time


def _write_pid(path: str, pid: int) -> None:
    p = Path(path)
    tmp = p.with_suffix(p.suffix + '.tmp')
    tmp.write_text(str(pid), encoding='utf-8')
    tmp.replace(p)


def _remove_pid(path: str) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


class ChildSupervisor:
    def __init__(self, child_argv: list[str], child_pidfile: str, log_path: str | None = None, restart_delay: float = 1.0, user: str | None = None):
        self.child_argv = child_argv
        self.child_pidfile = child_pidfile
        self.log_path = log_path
        self.restart_delay = restart_delay
        self.user = user
        self.stop_requested = False
        self.child: subprocess.Popen | None = None

    def _handle_signal(self, _signum, _frame) -> None:
        self.stop_requested = True
        child = self.child
        if child is not None and child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except OSError:
                try:
                    child.terminate()
                except OSError:
                    pass

    def run(self) -> int:
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
        log_f = None
        try:
            if self.log_path:
                log_f = open(self.log_path, 'ab', buffering=0)
                os.set_inheritable(log_f.fileno(), True)
            popen_kwargs = {}
            if self.user:
                pw = pwd.getpwnam(self.user)
                popen_kwargs = {"cwd": pw.pw_dir}
                if pw.pw_uid != os.geteuid():
                    extra_groups = [g.gr_gid for g in grp.getgrall() if self.user in g.gr_mem]
                    popen_kwargs.update({"user": pw.pw_uid, "group": pw.pw_gid, "extra_groups": extra_groups})
            while not self.stop_requested:
                child = subprocess.Popen(
                    self.child_argv, stdin=subprocess.DEVNULL,
                    stdout=log_f if log_f else None, stderr=log_f if log_f else subprocess.DEVNULL,
                    start_new_session=True, close_fds=True, **popen_kwargs,
                )
                self.child = child
                _write_pid(self.child_pidfile, child.pid)
                while child.poll() is None and not self.stop_requested:
                    time.sleep(0.2)
                if self.stop_requested:
                    break
                # Child exited on its own; restart after backoff unless stopping.
                self._sleep_interruptible(self.restart_delay)
            self._terminate_child()
            return 0
        finally:
            _remove_pid(self.child_pidfile)
            if log_f:
                log_f.close()

    def _sleep_interruptible(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end and not self.stop_requested:
            time.sleep(min(0.2, max(0.01, end - time.time())))

    def _terminate_child(self) -> None:
        child = self.child
        if child is None or child.poll() is not None:
            return
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.time() + 5
        while child.poll() is None and time.time() < deadline:
            time.sleep(0.1)
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
            child.wait(timeout=5)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='moonrise-supervisor')
    ap.add_argument('--child-pidfile', required=True)
    ap.add_argument('--supervisor-pidfile', required=True)
    ap.add_argument('--log', default=None)
    ap.add_argument('--restart-delay', type=float, default=1.0)
    ap.add_argument('--daemonize', action='store_true')
    ap.add_argument('--user', default=None, help='Run child process as this non-root user (supervisor itself runs as root)')
    ap.add_argument('cmd', nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    cmd = list(args.cmd)
    if cmd and cmd[0] == '--':
        cmd = cmd[1:]
    if not cmd:
        ap.error('child command required after --')

    if args.daemonize:
        # Standard double-fork daemonization so FreeBSD rc.d gets a clean detached supervisor.
        if os.fork() > 0:
            return 0
        os.setsid()
        if os.fork() > 0:
            os._exit(0)
        sys.stdout.flush()
        sys.stderr.flush()
        devnull = os.open(os.devnull, os.O_RDWR)
        os.dup2(devnull, 0)
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
        if devnull > 2:
            os.close(devnull)

    _write_pid(args.supervisor_pidfile, os.getpid())
    sup = ChildSupervisor(cmd, args.child_pidfile, args.log, args.restart_delay, user=args.user)
    try:
        return sup.run()
    finally:
        _remove_pid(args.supervisor_pidfile)


if __name__ == '__main__':
    raise SystemExit(main())
