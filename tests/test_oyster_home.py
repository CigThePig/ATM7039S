# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Native Home integration, including invalid card entries and damaged atlas."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HOME = Path(__file__).resolve().parents[1] / "linux/system/oyster/home"


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux and cc")
class Home(unittest.TestCase):
    def test_native(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)
            with (path / "atlas.h").open("w") as out:
                subprocess.run([sys.executable, HOME / "embed.py"], stdout=out, check=True)
            subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Wno-format-truncation", "-I", work,
                            HOME / "checks.c", HOME / "model.c", HOME / "paint.c", "-o", path / "checks"], check=True)
            roms = path / "roms"
            roms.mkdir()
            (roms / ("w" * 150 + ".gBa")).write_bytes(b"test")
            (roms / "bad.gb").touch()
            (roms / "link.nes").symlink_to(HOME / "model.c")
            (roms / "folder.sfc").mkdir()
            (path / "alias").symlink_to(roms)
            subprocess.run([path / "checks"], cwd=path, timeout=60, check=True)
            shutil.copy(HOME / "embed.py", path)
            (path / "atlas.gz").write_bytes((HOME / "atlas.gz").read_bytes()[:-5])
            broken = subprocess.run([sys.executable, path / "embed.py"], capture_output=True)
            self.assertNotEqual(broken.returncode, 0)
            self.assertFalse(broken.stdout)
