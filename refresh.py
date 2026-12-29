"""Requalify approved policy sources against the installed toolchain only."""

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "engine"
TOOL = Path.home() / ".blood/bin/blood"
sys.path.insert(
    0,
    str(
        ROOT / "web-blood-router"
        if (ROOT / "web-blood-router").is_dir()
        else Path.home() / ".hermes/plugins/web-blood-router"
    ),
)
from sandbox import isolated  # noqa: E402


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_id(directory: Path = SRC) -> str:
    parts = [p.name + ":" + digest(p) for p in sorted(directory.glob("?*.blood"))]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(data, sort_keys=True) + "\n")
    os.replace(tmp, path)


def verify(binary: Path, sha: str) -> None:
    a = "one two three four five six seven eight nine ten eleven twelve"
    checks = {
        "route\nhttps://docs.python.org/3/library/os.html\nready": "try",
        "route\nhttps://docs.python.org/3/library/os.html\ncooldown": "base",
        "route\nhttps://www.apple.com/newsroom/\nready": "base",
        "route\nhttps://docs.python.org/3/library/os.html?test\nready": "base",
    }
    for state, expected in [
        ("window:0:0:0", "base"),
        ("window:1:1:0:1", "try"),
        ("window:0:1:0:1:0", "base"),
    ]:
        checks["route\nhttps://github.com/python/cpython\n" + state] = expected
    fields = [
        "check",
        "title",
        "heading",
        a * 20,
        "plain",
        a,
        a,
        "\t".join([a] * 3),
        "cost 123",
        "cost 123",
    ]
    checks["\n".join(fields)] = "accept"
    checks["\n".join(fields[:-1] + ["cost 321"])] = "table"
    for index, value, expected in [
        (4, "captcha", "challenge"),
        (6, "x", "coverage"),
        (7, "one", "anchors"),
        (1, "", "structure"),
    ]:
        test = fields.copy()
        test[index] = value
        checks["\n".join(test)] = expected
    checks.update({
        "search_route\n1\nwindow:0:0:0\nready": "fallback",
        "search_check\n10\n3\n0\n2\n1": "accept",
        "memory_route\n1\n0\n0\n0\n1\n0\n0\n1\n0\n0\n2\nready\nready\nready": "wiki+mnimi+hindsight",
        "memory_check\nhistory\nhindsight\n1\n399\n400\n1\n0\n40\n7500": "weak_score",
    })
    for payload, expected in checks.items():
        if isolated(binary, sha, payload.encode()) != expected:
            raise RuntimeError("policy smoke: " + expected)


def refresh() -> None:
    compiler = TOOL.resolve(strict=True)
    version = subprocess.check_output(
        [compiler, "--version"], text=True, timeout=10
    ).strip()
    key = {"compiler": version, "compiler_sha": digest(compiler), "source": source_id()}
    if key["source"] != (ROOT / "approved-source").read_text().strip():
        raise RuntimeError("unapproved source")
    manifest = ROOT / "active.json"
    old = json.loads(manifest.read_text()) if manifest.exists() else {}
    current = ROOT / ("policy-" + old.get("sha", "none"))
    if (
        all(old.get(k) == v for k, v in key.items())
        and current.is_file()
        and digest(current) == old["sha"]
    ):
        print("already qualified:", version)
        return
    if (
        shutil.disk_usage("/").free < 15 * 1024**3
        or min(shutil.disk_usage(d).free for d in [ROOT, os.environ["TMPDIR"]])
        < 3 * 1024**3
    ):
        raise RuntimeError("disk reserve")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="stage-") as work:
        stage = Path(work)
        binary = stage / "candidate"
        for p in SRC.glob("?*.blood"):
            shutil.copyfile(p, stage / p.name)
        if source_id(stage) != key["source"]:
            raise RuntimeError("staged source mismatch")
        for args in (
            ["check"],
            ["test", "--release"],
            ["build", "--release", "-o", str(binary)],
        ):
            subprocess.run([compiler, *args], cwd=stage, check=True, timeout=120)
        sha = digest(binary)
        verify(binary, sha)
        if (
            TOOL.resolve() != compiler
            or source_id() != key["source"]
            or digest(compiler) != key["compiler_sha"]
        ):
            raise RuntimeError("toolchain or source changed")
        binary.chmod(0o500)
        os.replace(binary, ROOT / ("policy-" + sha))
        save(manifest, dict(**key, sha=sha, activated=int(time.time())))
    for p in ROOT.glob("policy-" + "[0-9a-f]" * 64):
        if p.name not in {"policy-" + sha, current.name}:
            p.unlink()
    print("qualified", version, sha)


if __name__ == "__main__":
    with (ROOT / "refresh.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        refresh()
