import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from example import generate


class RestoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        generate(cls.root)

    def cli(self, archive="paid.dump", checks=None):
        manifest = Path("checks.toml")
        if checks is not None:
            manifest = self.root / "test.toml"
            manifest.write_text(checks)
        env = dict(os.environ, PGSERVICE="missing", PGHOST="invalid", PGOPTIONS="--invalid")
        return subprocess.Popen([sys.executable, "pg_restore_check.py", self.root / archive,
                                 manifest], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env)

    def check(self, code, **kwargs):
        with self.cli(**kwargs) as process:
            output, errors = process.communicate(timeout=45)
        self.assertEqual(errors, "")
        self.assertEqual(process.returncode, code, output)
        report = json.loads(output)
        self.assertEqual(report["ok"], code == 0)
        return report

    def test_paid(self):
        report = self.check(0)
        self.assertEqual(report["checks"], {"two_orders": "pass", "last_payment": "pass"})
        self.assertEqual(report["sha256"], hashlib.sha256((self.root / "paid.dump").read_bytes()).hexdigest())

    def test_valid_dump_wrong_state(self):
        report = self.check(1, archive="stale.dump")
        self.assertEqual(report["checks"], {"two_orders": "pass", "last_payment": "fail"})

    def test_sql_errors_do_not_hide_other_results(self):
        report = self.check(2, checks="""[checks]
many = "SELECT paid FROM orders"
missing = "SELECT paid FROM orders WHERE id = 0"
null = "SELECT NULL::boolean"
write = "SELECT nextval('order_ids')"
readonly = "SELECT current_setting('transaction_read_only') = 'on'"
socket = "SELECT inet_server_addr() IS NULL AND current_setting('listen_addresses') = ''"
""")
        self.assertEqual(report["checks"], {"many": "error", "missing": "fail", "null": "fail",
                                           "write": "error", "readonly": "pass", "socket": "pass"})

    def test_truncated_archive(self):
        (self.root / "short.dump").write_bytes((self.root / "paid.dump").read_bytes()[:64])
        self.assertEqual(self.check(2, archive="short.dump")["stage"], "restore")

    def test_no_vacuous_success(self):
        for config in ("", "[checks]", "[checks]\na = 4", "[checks]\na='x'\na='y'"):
            self.assertEqual(self.check(2, checks=config)["stage"], "input")

    def test_interrupt_stops_server_and_removes_directory(self):
        checks = """[checks]
pause = "SELECT true FROM pg_sleep(20)"
"""
        with self.cli(checks=checks) as process:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                children = subprocess.run(["ps", "-ww", "-eo", "ppid=,command="],
                                          capture_output=True, text=True, check=True).stdout
                owned = [line.split(None, 1)[1] for line in children.splitlines()
                         if line.strip().startswith(f"{process.pid} ")]
                if any("pg_sleep" in child for child in owned):
                    server = next(child for child in owned if " -k " in child)
                    root = Path(server.split(" -k ")[1].split()[0])
                    break
                time.sleep(0.05)
            else:
                process.terminate()
                self.fail("check did not start")
            process.terminate()
            output, errors = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 130, errors)
        self.assertFalse(json.loads(output)["ok"])
        self.assertFalse(root.exists())
