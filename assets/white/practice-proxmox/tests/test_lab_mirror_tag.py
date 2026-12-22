"""direwolf-lab-mirror tags the sensor VM while it runs (ForgeRange reads the tag).

Runs the real script with a pretend `qm` and a pretend /etc/pve. No root needed.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "sensor" / "direwolf-lab-mirror"

# A pretend qm: `qm set 8999 --tags a;b` and `qm set 8999 --delete tags` edit the conf file.
FAKE_QM = """#!/bin/bash
conf="$VM_CONF_DIR/$2.conf"
if [[ "$3" == "--tags" ]]; then
    grep -v '^tags:' "$conf" > "$conf.new"; echo "tags: $4" >> "$conf.new"; mv "$conf.new" "$conf"
elif [[ "$3" == "--delete" ]]; then
    grep -v '^tags:' "$conf" > "$conf.new"; mv "$conf.new" "$conf"
fi
"""


class MirrorTagTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "bin").mkdir()
        (self.tmp / "pve").mkdir()
        (self.tmp / "net").mkdir()
        qm = self.tmp / "bin" / "qm"
        qm.write_text(FAKE_QM)
        qm.chmod(0o755)
        self.conf = self.tmp / "pve" / "8999.conf"
        self.env = dict(os.environ, PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                        VM_CONF_DIR=str(self.tmp / "pve"), SYS_NET=str(self.tmp / "net"),
                        DIREWOLF_LAB_MIRROR_CONF="/nonexistent")

    def run_script(self, arg):
        return subprocess.run(["bash", str(SCRIPT), arg], env=self.env, capture_output=True, text=True, check=True)

    def tags(self):
        for line in self.conf.read_text().splitlines():
            if line.startswith("tags:"):
                return line.split(":", 1)[1].strip()
        return None

    def test_no_sensor_vm_yet_is_fine(self):
        self.run_script("--once")
        self.assertFalse(self.conf.exists())

    def test_tag_is_added_once_and_kept_with_other_tags(self):
        self.conf.write_text("name: practice-sensor-live\ntags: lab\n")
        self.assertIn("tagged", self.run_script("--once").stdout)
        self.assertEqual(self.tags(), "lab;dw-mirror")
        self.assertNotIn("tagged", self.run_script("--once").stdout)
        self.run_script("--off")
        self.assertEqual(self.tags(), "lab")

    def test_off_removes_the_tags_line_when_ours_was_the_only_one(self):
        self.conf.write_text("name: practice-sensor-live\n")
        self.run_script("--once")
        self.assertEqual(self.tags(), "dw-mirror")
        self.run_script("--off")
        self.assertIsNone(self.tags())


if __name__ == "__main__":
    unittest.main()
