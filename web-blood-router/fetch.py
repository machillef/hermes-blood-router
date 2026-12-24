"""One isolated HTTPS request. Parent kills and reaps this process at deadline."""

import importlib.util
import ipaddress
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

FETCH = Path(__file__).resolve()

LIMIT = 2 * 1024 * 1024


def pool_for(ip: str, hostname: str):
    import urllib3

    return urllib3.HTTPSConnectionPool(
        str(ip),
        port=443,
        server_hostname=hostname,
        assert_hostname=hostname,
        cert_reqs="CERT_REQUIRED",
    )


def fetch(url: str, agent: str) -> bytes | None:
    import urllib3

    target = urlsplit(url)
    addresses = [
        ipaddress.ip_address(x[4][0])
        for x in socket.getaddrinfo(target.hostname, 443, type=socket.SOCK_STREAM)
    ]
    if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
        raise PermissionError
    ip = min(addresses, key=lambda addr: addr.version)
    pool = pool_for(str(ip), target.hostname)
    with pool.urlopen(
        "GET",
        target.path,
        headers={
            "Host": target.hostname,
            "Accept-Encoding": "identity",
            "User-Agent": agent,
        },
        preload_content=False,
        redirect=False,
        retries=False,
        timeout=urllib3.Timeout(connect=1.5, read=2.5),
    ) as r:
        if r.status in (401, 403, 429):
            raise PermissionError
        if (
            r.status != 200
            or r.headers.get("Content-Type", "").split(";")[0].lower() != "text/html"
        ):
            return None
        if r.headers.get("Content-Encoding", "identity") != "identity":
            return None
        body = r.read(LIMIT + 1, decode_content=False)
        return body if 0 < len(body) <= LIMIT else None


def bounded_fetch(url: str, agent: str, deadline: float) -> bytes | None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("expired download")
    # Managed Hermes may inject dependencies without using a venv executable.
    # Keep -I and the empty environment; only forward the dependency location.
    spec = importlib.util.find_spec("urllib3")
    command = [sys.executable, "-I", str(FETCH)]
    if spec and spec.origin:
        command.append(str(Path(spec.origin).resolve().parent.parent))
    result = subprocess.run(
        command,
        input=json.dumps([url, agent]).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=remaining,
        env={},
        check=False,
    )
    if result.returncode == 77:
        raise PermissionError
    result.check_returncode()
    return result.stdout or None


if __name__ == "__main__":
    if len(sys.argv) == 2:
        sys.path.append(sys.argv[1])
    try:
        data = fetch(*json.load(sys.stdin))
    except PermissionError:
        sys.exit(77)
    sys.stdout.buffer.write(data or b"")