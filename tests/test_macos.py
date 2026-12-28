"""The macOS halves of mounts.py and launch.py. All but ``SystemTest`` run anywhere."""

import os
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support

from agent_sessions import launch, mounts
from agent_sessions.discover import PRUNE
from agent_sessions.errors import LaunchFailed, MountFailed
from agent_sessions.mounts import Mount

HIDDEN = 0x00100000
USB = "11111111-2222-3333-4444-555555555555"
# As getfsstat gives them on macOS 27, with two disks plugged in.
TABLE = [
    ("/", "apfs", "/dev/disk3s1s1", 0x4480D001),
    ("/dev", "devfs", "devfs", 0x4101000),
    ("/System/Volumes/VM", "apfs", "/dev/disk3s6", 0x14909004),
    ("/System/Volumes/Data", "apfs", "/dev/disk3s5", 0x4909080),
    ("/System/Volumes/Data/home", "autofs", "map auto_home", 0x4500000),
    ("/Volumes/My USB", "exfat", "/dev/disk4s1", 0x1000),
    ("/Volumes/nas", "smbfs", "//me@nas/x", 0x1000),
    ("/Volumes/.timemachine", "apfs", "/dev/disk5s1", HIDDEN),
]
UUIDS = {"/": "SNAPSHOT", "/System/Volumes/Data": "DATA", "/Volumes/My USB": USB}


class MountsTest(unittest.TestCase):
    def setUp(self):
        for name, value in (
            ("PLATFORM", "darwin"),
            ("_macos_table", lambda: TABLE),
            ("_macos_uuid", lambda path: UUIDS.get(path, "")),
            ("shutil", mock.Mock(which=lambda name: f"/usr/sbin/{name}")),
        ):
            patch = mock.patch.object(mounts, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_root_and_the_disks_a_user_sees(self):
        self.assertEqual(
            mounts.list_mounts(),
            [
                Mount("/", mounts.NATIVE_LABEL, "apfs", "/dev/disk3s1s1", "DATA"),
                Mount("/Volumes/My USB", "My USB", "exfat", "/dev/disk4s1", USB, "My USB"),
            ],
        )

    def test_a_walk_stops_at_every_mount(self):
        self.assertEqual(mounts.mount_points(), {row[0] for row in TABLE})

    def test_state(self):
        self.assertEqual(mounts.volume_state(USB), "mounted")
        self.assertEqual(mounts.volume_state("AAAA-0001"), "absent")

    def test_mounted_already_runs_nothing(self):
        self.assertEqual(mounts.mount_volume(USB), "/Volumes/My USB")

    def test_mount(self):
        started = []
        table = [row for row in TABLE if row[0] != "/Volumes/My USB"]

        def start(argv):
            started.append(argv)
            table.append(TABLE[5])
            return support.FakeProcess()

        with (
            mock.patch.object(mounts, "_macos_table", lambda: table),
            mock.patch.object(mounts, "starter", start),
        ):
            self.assertEqual(mounts.mount_volume(USB), "/Volumes/My USB")
        self.assertEqual(started, [["diskutil", "mount", USB]])

    def test_an_id_that_would_be_an_option_starts_nothing(self):
        with self.assertRaises(MountFailed):
            mounts.mount_volume("-force")


class TerminalTest(unittest.TestCase):
    def command(self, argv, cwd, **env):
        env = {"AGENT_SESSIONS_TERMINAL": "", "TERM_PROGRAM": "Apple_Terminal", **env}
        with (
            mock.patch.object(launch, "PLATFORM", "darwin"),
            mock.patch.dict(os.environ, env),
        ):
            return launch.terminal_command("org.example", argv, cwd)

    def test_the_line_is_an_argument_and_quoted(self):
        cwd = """/Users/me/it's "$(here)" ; x"""
        command = self.command(["claude", "--resume", "a b"], cwd)
        *script, line = command
        self.assertEqual(script[0], "/usr/bin/osascript")
        self.assertEqual(set(script[1::2]), {"-e"})
        self.assertIn('tell application "Terminal"', script)
        self.assertFalse([word for word in script if "claude" in word or "\n" in word])
        self.assertEqual(shlex.split(line), ["cd", cwd, "&&", "claude", "--resume", "a b"])

    def test_ghostty_from_ghostty(self):
        command = self.command(["claude"], "/", TERM_PROGRAM="ghostty")
        self.assertIn('tell application "Ghostty"', command)

    def test_the_user_s_own_terminal_wins(self):
        command = self.command(["claude"], "/", AGENT_SESSIONS_TERMINAL="/bin/sh -e")
        self.assertEqual(command, ["/bin/sh", "-e", "claude"])

    def test_what_cannot_be_typed_is_refused(self):
        for cwd in ("/a\nb", "/a\x03b", "/a\x1b[2J", "/" + "x" * 1000):
            with self.subTest(cwd=cwd[:10]), self.assertRaises(LaunchFailed):
                self.command(["claude"], cwd)


class PruneTest(unittest.TestCase):
    def test_other_apps_data_and_the_system(self):
        for name in ("Containers", "Group Containers", "Mobile Documents", "Caches"):
            self.assertTrue(PRUNE.matches(name, "/Users/me/Library", False), name)
            self.assertFalse(PRUNE.matches(name, "/Users/me/Work", False), name)
        self.assertFalse(PRUNE.matches("Library", "/Users/me", False))
        for name in ("System", "private"):
            self.assertTrue(PRUNE.matches(name, "/", True), name)
            self.assertFalse(PRUNE.matches(name, "/Volumes/x", False), name)


@unittest.skipUnless(sys.platform == "darwin", "asks macOS itself")
class SystemTest(unittest.TestCase):
    def test_the_real_table(self):
        table = {row[0]: row for row in mounts._macos_table()}
        self.assertEqual(table["/"][1], "apfs")
        listed = subprocess.run(["/sbin/mount"], capture_output=True, text=True, check=True)
        self.assertEqual(len(table), len(listed.stdout.splitlines()))

    def test_the_uuid_is_diskutil_s(self):
        uuid = mounts._macos_uuid("/System/Volumes/Data")
        info = subprocess.run(
            ["/usr/sbin/diskutil", "info", "/System/Volumes/Data"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertRegex(uuid, r"^[0-9A-F-]{36}$")
        self.assertIn(uuid, info.stdout)
        self.assertEqual(mounts._macos_uuid("/dev"), "")


if __name__ == "__main__":
    unittest.main()
