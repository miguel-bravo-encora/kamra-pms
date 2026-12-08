import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parent


class SeederLoggingTests(unittest.TestCase):
    def run_script(self, script: str, log_dir: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / script)],
            cwd=ROOT,
            env={
                **os.environ,
                "SEEDER_LOG_DIR": log_dir,
                "FIXTURES_DIR": str(Path(log_dir) / "missing"),
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def test_both_scripts_append_startup_failures_to_separate_logs(self) -> None:
        with tempfile.TemporaryDirectory() as log_dir:
            for kind in ("pms", "cdp"):
                for _ in range(2):
                    result = self.run_script(f"seed_{kind}.py", log_dir)
                    self.assertNotEqual(result.returncode, 0)
                log = (Path(log_dir) / f"seed_{kind}.log").read_text()
                self.assertEqual(log.count(f"START {kind.upper()} seeder"), 2)
                self.assertEqual(log.count(f"FAILED {kind.upper()} seeder"), 2)
                self.assertIn(f"START loading {kind.upper()} fixtures", log)
                self.assertIn("FileNotFoundError", log)

    def test_http_failure_records_status_and_provider_error_without_query(self) -> None:
        code = """
import httpx
from common import run_seeder
async def main():
    request = httpx.Request("POST", "http://example.test/cxs/segments?secret=hidden")
    response = httpx.Response(400, request=request, json={"errorMessage": "bad segment"})
    response.raise_for_status()
run_seeder("cdp", main)
"""
        with tempfile.TemporaryDirectory() as log_dir:
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=ROOT,
                env={**os.environ, "SEEDER_LOG_DIR": log_dir},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            log = (Path(log_dir) / "seed_cdp.log").read_text()
            self.assertIn("POST /cxs/segments returned HTTP 400: bad segment", log)
            self.assertNotIn("secret=hidden", log)


if __name__ == "__main__":
    unittest.main()
