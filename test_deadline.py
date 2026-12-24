import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "web-blood-router"))
import fetch  # noqa: E402


class Deadline(unittest.TestCase):
    def test_managed_dependency_path_without_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            worker = Path(temp) / "probe.py"
            worker.write_text(
                "import sys,os\nassert sys.flags.isolated and 'PYTHONPATH' not in os.environ\n"
                "print(sys.argv[1])\n"
            )
            with (
                patch.object(fetch, "FETCH", worker),
                patch.object(
                    fetch.importlib.util,
                    "find_spec",
                    return_value=type(
                        "Spec", (), {"origin": str(Path(temp) / "urllib3/__init__.py")}
                    ),
                ),
            ):
                self.assertEqual(
                    fetch.bounded_fetch("", "", time.monotonic() + 3).decode().strip(),
                    str(Path(temp).resolve()),
                )

    def test_expired_does_not_spawn(self):
        with patch.object(subprocess, "run") as start:
            with self.assertRaises(TimeoutError):
                fetch.bounded_fetch("", "", time.monotonic() - 1)
            start.assert_not_called()

    def test_two_trickling_workers_are_reaped(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(2)
            server.settimeout(3)
            worker = Path(temp) / "reader.py"
            worker.write_text(
                "import socket,os\ns=socket.create_connection("
                + repr(server.getsockname())
                + ")\ns.sendall(str(os.getpid()).encode()+b'\\n')\nwhile s.recv(1): pass\n"
            )
            with patch.object(fetch, "FETCH", worker), ThreadPoolExecutor(2) as pool:
                deadline = time.monotonic() + 1
                jobs = [
                    pool.submit(fetch.bounded_fetch, "", "", deadline) for _ in range(2)
                ]
                with server.accept()[0] as a, server.accept()[0] as b:
                    pids = []
                    for conn in (a, b):
                        conn.settimeout(2)
                        with conn.makefile("rb") as stream:
                            pids.append(int(stream.readline()))
                    while time.monotonic() < deadline - 0.05:
                        a.sendall(b"x")
                        b.sendall(b"x")
                        time.sleep(0.03)
                    for job in jobs:
                        with self.assertRaises(subprocess.TimeoutExpired):
                            job.result(timeout=2)
                    for pid in pids:
                        with self.assertRaises(ProcessLookupError):
                            os.kill(pid, 0)
