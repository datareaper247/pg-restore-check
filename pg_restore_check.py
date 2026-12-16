#!/usr/bin/env python3
"""Check a trusted pg_dump archive in a disposable local cluster."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager


def read_checks(path):
    with path.open("rb") as file:
        config = tomllib.load(file)
    checks = config.get("checks")
    if set(config) != {"checks"} or not isinstance(checks, dict) or not checks:
        raise ValueError("expected a nonempty [checks] table")
    for name, query in checks.items():
        if not name.strip() or not isinstance(query, str) or not query.strip():
            raise ValueError("checks need names and SQL strings")
    return checks


class Cluster:
    def __init__(self, root):
        self.root = root
        self.bin = Path(sp.check_output(["pg_config", "--bindir"], text=True, timeout=5).strip())
        # Never inherit a caller's database, service file or connection options.
        self.env = dict(LC_ALL="C", PATH=os.defpath, HOME=str(root), PGHOST=str(root),
                        PGUSER="postgres", PGDATABASE="postgres", PGPORT="5432")

    def run(self, tool, *args, timeout=30):
        return sp.run([self.bin / tool, *args], env=self.env, cwd=self.root,
                      stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL,
                      check=True, timeout=timeout).stdout

    def initialize(self):
        self.run("initdb", "-D", "data", "-U", "postgres", "--no-locale",
                 "-E", "UTF8", "--auth-local=trust", "--auth-host=reject")

    def start(self):
        return sp.Popen([self.bin / "postgres", "-D", "data", "-h", "",
                         "-k", self.root, "-p", "5432"], env=self.env, cwd=self.root,
                        start_new_session=True, stdin=sp.DEVNULL,
                        stdout=sp.DEVNULL, stderr=sp.DEVNULL)

    def wait_ready(self, server):
        deadline = time.monotonic() + 15
        while server.poll() is None and time.monotonic() < deadline:
            try:
                self.run("pg_isready", "-t", "1", timeout=2)
                return
            except sp.CalledProcessError:
                time.sleep(0.05)
        raise RuntimeError("postgres did not start")


@contextmanager
def defer_interrupt():
    # Keep a signal from arriving between spawning postgres and saving its handle.
    pending = []

    def remember(number, frame):
        pending.append(number)

    previous = {sig: signal.signal(sig, remember) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if pending:
        raise KeyboardInterrupt


@contextmanager
def temporary_cluster():
    root = Path(tempfile.mkdtemp(prefix="pgcheck-", dir="/tmp"))
    server = None
    try:
        db = Cluster(root)
        db.initialize()
        with defer_interrupt():
            server = db.start()
        db.wait_ready(server)
        yield db
    finally:
        with defer_interrupt():
            if server is not None and server.poll() is None:
                server.send_signal(signal.SIGINT)  # PostgreSQL fast shutdown
                try:
                    server.wait(timeout=15)
                except sp.TimeoutExpired:
                    server.send_signal(signal.SIGQUIT)
                    server.wait(timeout=5)
            shutil.rmtree(root)


def verify(archive, manifest):
    report = {"stage": "input", "checks": {}}
    try:
        checks = read_checks(manifest)
        if archive.is_symlink() or not archive.is_file():
            raise ValueError("expected an archive file")
        with archive.open("rb") as file:
            if file.read(5) != b"PGDMP":
                raise ValueError("expected a custom archive")
        report["stage"] = "startup"
        with temporary_cluster() as db:
            report["stage"] = "snapshot"
            snapshot = db.root / "backup.dump"
            digest = hashlib.sha256()
            with archive.open("rb") as source, snapshot.open("xb") as target:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    target.write(chunk)
            report["sha256"] = digest.hexdigest()
            report["postgres"] = db.run("postgres", "--version").decode().strip()
            report["stage"] = "restore"
            db.run("pg_restore", "--format=custom", "--exit-on-error", "--no-owner",
                   "--no-privileges", "--no-tablespaces", "--single-transaction",
                   "--dbname=postgres", snapshot, timeout=300)
            report["stage"] = "checks"
            db.env["PGOPTIONS"] = "-c default_transaction_read_only=on -c statement_timeout=25000"
            for name, query in checks.items():
                sql = f"SELECT (\n{query}\n) IS TRUE"
                try:
                    output = db.run("psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
                                    "-c", sql)
                    report["checks"][name] = "pass" if output == b"t\n" else "fail"
                except sp.CalledProcessError:
                    report["checks"][name] = "error"
            report["stage"] = "cleanup"
        report["stage"] = "complete"
    except KeyboardInterrupt:
        return report, 130
    except (OSError, ValueError, RuntimeError, sp.SubprocessError) as error:
        report["error"] = type(error).__name__
        return report, 2
    results = report["checks"].values()
    if "error" in results:
        return report, 2
    return report, int("fail" in results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    start = time.monotonic()
    report, code = verify(args.archive, args.manifest)
    report.update(ok=code == 0, elapsed_ms=round((time.monotonic() - start) * 1000))
    print(json.dumps(report))
    return code


if __name__ == "__main__":
    sys.exit(main())
