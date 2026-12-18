"""Tests for the winzi launcher npm invocation."""

from __future__ import annotations

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_loader = SourceFileLoader("winzi_launcher_under_test", str(ROOT / "winzi.pyw"))
_spec = spec_from_loader(_loader.name, _loader)
winzi = module_from_spec(_spec)
_loader.exec_module(winzi)

NET_USE_OUTPUT = """
New connections will be remembered.

Status       Local     Remote                    Network

-------------------------------------------------------------------------------
OK           Z:        \\\\192.168.1.5\\intenso     Microsoft Windows Network
The command completed successfully.
"""


def _run_with_net_use(stdout: str):
    return mock.patch.object(
        winzi.subprocess,
        "run",
        return_value=SimpleNamespace(stdout=stdout, stderr="", returncode=0),
    )


class NpmCommandLineTests(unittest.TestCase):
    def test_existing_mapping_is_reused(self) -> None:
        unc = Path(r"\\192.168.1.5\intenso\PROJECTS\windows-autopilot-agent\ui")
        with _run_with_net_use(NET_USE_OUTPUT):
            line, cwd = winzi._npm_command_line(["C:\\node\\npm.cmd", "ci"], unc)

        self.assertEqual(cwd, r"Z:\PROJECTS\windows-autopilot-agent\ui")
        self.assertNotIn("pushd", line)
        self.assertIn("npm.cmd", line)

    def test_unc_without_mapping_is_wrapped_in_pushd(self) -> None:
        unc = Path(r"\\192.168.1.5\intenso\PROJECTS\windows-autopilot-agent\ui")
        with _run_with_net_use("There are no entries in the list.\n"):
            line, cwd = winzi._npm_command_line(["C:\\node\\npm.cmd", "ci"], unc)

        self.assertIsNone(cwd)
        self.assertTrue(line.startswith("pushd "))
        self.assertIn("192.168.1.5", line)
        self.assertIn("&&", line)

    def test_local_path_keeps_working_directory(self) -> None:
        local = Path("/projects/app/ui")
        line, cwd = winzi._npm_command_line(["/usr/bin/npm", "run", "build"], local)

        self.assertEqual(cwd, str(local))
        self.assertNotIn("pushd", line)
        self.assertIn("run", line)


if __name__ == "__main__":
    unittest.main()
