import hashlib
import os
import select
import subprocess
import tempfile
from pathlib import Path


def isolated(binary: Path, digest: str, body: bytes, *params: str) -> str:
    if len(body) > 8 * 1024 * 1024:
        raise ValueError("input size")
    if hashlib.sha256(binary.read_bytes()).hexdigest() != digest:
        raise ValueError("binary digest")
    with tempfile.TemporaryFile() as inp, tempfile.TemporaryFile() as out:
        inp.write(body)
        inp.seek(0)
        args = [
            "/usr/bin/prlimit",
            "--fsize=8388608",
            "--cpu=2",
            "--as=1073741824",
            "--",
            "/usr/bin/bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--cap-drop",
            "ALL",
            "--ro-bind",
            "/usr/lib",
            "/usr/lib",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib64",
            "/lib64",
            "--ro-bind",
            "/usr/lib64",
            "/usr/lib64",
            "--dev",
            "/dev",
            "--ro-bind",
            str(binary),
            "/fcb",
            "--ro-bind-data",
            str(inp.fileno()),
            "/page",
            "--chdir",
            "/",
            "/fcb",
            *params,
        ]
        with subprocess.Popen(
            args,
            pass_fds=(inp.fileno(),),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.DEVNULL,
            env={"FIRECRAWL_CLOUD": "off"},
        ) as child:
            # Wait on kernel readiness rather than Python's exponential timeout polling.
            try:
                fd = os.pidfd_open(child.pid)
                try:
                    poller = select.poll()
                    poller.register(fd, select.POLLIN)
                    if not poller.poll(3000):
                        raise subprocess.TimeoutExpired(args, 3)
                finally:
                    os.close(fd)
                if child.wait():
                    raise subprocess.CalledProcessError(child.returncode, args)
            finally:
                if child.poll() is None:
                    child.kill()
        out.seek(0)
        return out.read().decode("utf8").strip()
