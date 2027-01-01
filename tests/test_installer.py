"""Exercise installer disk checks and allocation with simulated devices."""

import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

STICK = Path(__file__).resolve().parents[1] / "stick"
GUARD = (STICK / "early.sh").read_text().replace("/proc/cmdline", "/dev/stdin") \
    .replace("/autoinstall.yaml", '"$answers"').replace("/sys/block", "$sys").replace("/sys/dev/block", "$sys/dev/block") \
    .replace("sh /cdrom/t3os/screen.sh choose", "pick").replace("sh /cdrom/t3os/screen.sh", ":").replace("/run/t3os/disk", "$sys/disk")
# $full is the disk with data, and $layout says what is on it.
PROBES = r"""
udevadm() { :; }
findmnt() { [ "$2 $3" = "MAJ:MIN /cdrom" ] && echo "  $boot"; }
lsblk() {
    case "$1 $2" in
        "-dno SIZE,MODEL") echo "  1T Disk" ;;
        "-dbnro NAME,TYPE,SIZE,ROTA,TRAN") echo "$disks" ;;
        "-nro NAME") echo "${3#/dev/}"; case "$3 $layout" in "/dev/$full partitions" | "/dev/$full linux") echo "${full}1" ;; esac ;;
        "-nro FSTYPE") case "$3 $layout" in
            "/dev/$full partitions") printf '\nvfat\nntfs\nntfs\n' ;;  # Windows
            "/dev/$full linux") printf '\nvfat\next4\nLVM2_member\n' ;;  # an older Ubuntu, or t3os
            "/dev/$full filesystem") echo xfs ;;
            *) return 1 ;;
        esac ;;
        *) exit 2 ;;
    esac
}
# The disk menu on the screen: keeps the list that it got, and answers with $choice.
pick() { printf '%s\n' "$1" >"$sys/list"; printf '%s' "$choice"; [ -n "$choice" ]; }
stat() { echo "${room:-1000 1000000}"; }  # total and free bytes of the firmware
mountpoint() { [ -n "$room" ]; }
mount() { [ "$*" = "-o remount,ro /sys/firmware/efi/efivars" ] && [ "$room" != "262044 1" ] && : >"$sys/read-only"; }
wipefs() {
    case "$5 $layout" in
        "/dev/$full unreadable") return 1 ;;
        "/dev/$full filesystem") echo xfs ;;
    esac
}
"""
STICK_DISK = "sda disk 8000000000 1 usb"
NVME = "nvme0n1 disk 512000000000 0 nvme"
SSD = "sdb disk 1000000000000 0 sata"
HARD_DISK = "sdc disk 4000000000000 1 sata"
USB_SSD = "sdd disk 2000000000000 0 usb"


class DiskGuardTests(unittest.TestCase):
    def install(self, *disks, flag="t3os.auto", full="", layout="partitions", boot="8:1", stick=STICK_DISK, room="",
                choice="", menu=None):
        """The disk that early.sh gives to the installer, or its message when it stops."""
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp, "autoinstall.yaml")
            shutil.copy(STICK / "autoinstall.yaml", config)
            card = Path(tmp, "mmcblk1/device")
            card.mkdir(parents=True)
            (card / "type").write_text("SD\n")
            # sysfs: 8:1 is sda1, 8:0 is sda, and 252:0 is what Ventoy puts on top of sda1.
            sda, ventoy = Path(tmp, "devices/sda"), Path(tmp, "devices/dm-0")
            for folder in (sda / "sda1", ventoy / "slaves", Path(tmp, "dev/block")):
                folder.mkdir(parents=True)
            (sda / "sda1/partition").write_text("1\n")
            (ventoy / "slaves/sda1").symlink_to(sda / "sda1")
            for number, device in (("8:0", sda), ("8:1", sda / "sda1"), ("252:0", ventoy)):
                Path(tmp, "dev/block", number).symlink_to(device)
            Path(tmp, "sda").symlink_to(sda)
            result = subprocess.run(
                ["sh", "-c", PROBES + GUARD], input=f"autoinstall {flag} ---\n", text=True, capture_output=True,
                env={"disks": "\n".join((stick, *disks)), "full": full, "layout": layout, "boot": boot,
                     "answers": str(config), "sys": tmp, "room": room, "choice": choice, "PATH": os.environ["PATH"]})
            if menu is not None:
                listed = Path(tmp, "list")
                menu.append(listed.read_text() if listed.exists() else None)
            before, after = (path.read_text() for path in (STICK / "autoinstall.yaml", config))
            if result.returncode:
                self.assertEqual(after, before, "stopped, but the installer has a disk")
                return result.stderr
            disk = result.stdout.split("installing on /dev/")[1].split()[0]
            self.assertEqual(after.replace("nvram: false", "nvram: true"), before.replace("@DISK@", f"/dev/{disk}"))
            self.assertEqual("update_nvram: false" in after, Path(tmp, "read-only").exists())
            return disk + " without a boot entry" * ("update_nvram: true" not in after)

    def test_a_full_firmware_does_not_stop_the_install_after_the_erase(self):
        for room in ("262044 196328", "262044 4096", "0 0"):  # the last one does not say what is free
            self.assertEqual(self.install(NVME, room=room), "nvme0n1")
        for room in ("262044 4095", "131072 0"):
            self.assertEqual(self.install(NVME, room=room), "nvme0n1 without a boot entry")
        self.assertIn("NO-BOOT-ENTRY", self.install(NVME, room="262044 1"))  # cannot be read-only

    def test_an_empty_disk_next_to_windows_installs_without_a_question(self):
        self.assertEqual(self.install(NVME), "nvme0n1")
        for full, empty in (("nvme0n1", "sdc"), ("sdc", "nvme0n1")):
            with self.subTest(full=full):
                menu = []
                self.assertEqual(self.install(NVME, HARD_DISK, full=full, layout="partitions", menu=menu), empty)
                self.assertEqual(menu, [None])  # no question
        # Linux on a disk (a stick left in after the install), or a disk that cannot be read: ask.
        for layout in ("linux", "filesystem", "unreadable"):
            for full in ("nvme0n1", "sdc"):
                with self.subTest(layout=layout, full=full):
                    self.assertNotIn(self.install(NVME, HARD_DISK, full=full, layout=layout), ("nvme0n1", "sdc"))
        # No empty disk: a disk with data is never taken without the word ERASE.
        self.assertIn("DISK-NOT-EMPTY: ", self.install(NVME, full="nvme0n1"))
        self.assertNotEqual(self.install(NVME, "sdc disk 4000000000 1 sata", full="nvme0n1"), "sdc")  # too small

    def test_never_takes_the_drive_that_it_runs_from(self):
        # Not every stick says that it is USB. Here it is also the largest SSD.
        stick = "sda disk 2000000000000 0 sata"
        for boot in ("8:0", "8:1", "252:0", "8:1\n  8:1"):  # a whole disk, a partition, Ventoy, and mounted twice
            for flag in ("t3os.auto", "t3os.erase"):
                with self.subTest(boot=boot, flag=flag):
                    self.assertEqual(self.install(NVME, flag=flag, boot=boot, stick=stick), "nvme0n1")
        for boot in ("", "0:35", "8:1\n252:9"):  # no mount, a copy in memory, two different mounts
            for flag in ("t3os.auto", "t3os.erase"):
                with self.subTest(boot=boot, flag=flag):
                    self.assertIn("BOOT-DRIVE-UNKNOWN: ", self.install(flag=flag, boot=boot, stick=stick))

    def test_only_erase_entry_bypasses_the_guard(self):
        commands = [line for line in (STICK / "grub.cfg").read_text().splitlines()
                    if line.strip().startswith("linux ")]
        self.assertEqual([self.install(NVME, full="nvme0n1", flag=cmd) == "nvme0n1" for cmd in commands], [False, True])
        self.assertNotEqual(self.install(NVME, full="nvme0n1", flag=""), "nvme0n1")

    def test_a_stop_says_what_to_do(self):
        message = self.install(NVME, full="nvme0n1")
        self.assertIn("DISK-NOT-EMPTY: /dev/nvme0n1 (1T Disk) is not empty. Nothing was erased.", message)
        self.assertIn("remove the USB drive", message)
        self.assertIn("pick ERASE", message)

    def test_a_network_install_that_finds_its_own_install_says_to_start_from_the_disk(self):
        message = self.install(NVME, full="nvme0n1", flag="t3os.auto ip=dhcp url=http://192.0.2.10:8080/t3os.iso")
        self.assertIn("DISK-NOT-EMPTY: /dev/nvme0n1 (1T Disk) is not empty. Nothing was erased.", message)
        self.assertIn("start the PC from its disk", message)
        self.assertNotIn("USB drive", message)
        # an argument that only ends in url= is still a USB install
        self.assertIn("remove the USB drive", self.install(NVME, full="nvme0n1", flag="t3os.auto cloud-config-url=http://192.0.2.10/c"))

    def test_erase_stops_and_names_the_disks_when_there_is_more_than_one(self):
        for flag in ("t3os.auto", "t3os.erase"):
            message = self.install(NVME, HARD_DISK, USB_SSD, full="sdc", layout="linux", flag=flag)
            self.assertIn({"t3os.auto": "DISKS-NOT-EMPTY: ", "t3os.erase": "SEVERAL-DISKS: "}[flag], message)
            self.assertIn("/dev/nvme0n1 (1T Disk)\n/dev/sdc (1T Disk)", message)
            self.assertIn("disconnect each disk that you want to keep", message)
            self.assertNotIn("sdd", message)  # a USB drive is not in the way
        self.assertEqual(self.install(NVME, USB_SSD, full="nvme0n1", flag="t3os.erase"), "nvme0n1")

    def test_takes_the_largest_internal_ssd_or_else_the_largest_disk(self):
        card, emmc = "mmcblk1 disk 256000000000 0 mmc", "mmcblk0 disk 62000000000 0 mmc"
        tiny = ("fd0 disk 4096 1", "sde disk 0 1", "mmcblk0boot0 disk 4194304 0 mmc")
        cache, small = "sdf disk 32000000000 0 sata", "sdg disk 16000000000 0 sata"
        for disks, pick in (((NVME, SSD, HARD_DISK, USB_SSD), "sdb"), ((HARD_DISK, USB_SSD, card), "sdc"),
                            ((emmc, card, *tiny), "mmcblk0"), ((cache, HARD_DISK), "sdc"), ((small, cache), "sdf")):
            with self.subTest(pick=pick):
                self.assertEqual(self.install(*disks), pick)
        for flag in ("t3os.auto", "t3os.erase"):
            self.assertIn("NO-DISK: ", self.install(USB_SSD, card, *tiny, flag=flag))
            self.assertIn("/dev/sdg (1T Disk) is too small.", self.install(USB_SSD, small, flag=flag))

    def test_data_on_a_usb_drive_does_not_stop_the_install(self):
        self.assertEqual(self.install(NVME, USB_SSD, full="sdd"), "nvme0n1")

    def test_with_data_on_a_disk_the_user_chooses_and_must_confirm_an_erase(self):
        # Linux on the larger SSD, which the installer would take by itself: here it asks.
        windows, empty = "nvme1n1 disk 2000000000000 0 nvme", "nvme0n1 disk 1000000000000 0 nvme"
        disks = (empty, windows, HARD_DISK, USB_SSD, "sdg disk 16000000000 0 sata")
        for flag in ("t3os.auto", "t3os.erase"):
            with self.subTest(flag=flag):
                menu = []
                self.assertEqual(self.install(*disks, full="nvme1n1", layout="linux", flag=flag, choice="nvme0n1", menu=menu), "nvme0n1")
                self.assertEqual(self.install(*disks, full="nvme1n1", layout="linux", flag=flag, choice="nvme1n1 erase"), "nvme1n1")
                self.assertIn("BAD-CHOICE: ", self.install(*disks, full="nvme1n1", layout="linux", flag=flag, choice="nvme1n1"))
                for other in ("sda", "sdd", "sdg", "nvme9n1", "nvme0n1 nvme1n1", ""):  # stick, USB, too small, unknown
                    self.assertNotIn(self.install(*disks, full="nvme1n1", layout="linux", flag=flag, choice=other),
                                     ("nvme0n1", "nvme1n1", "sdc", "sdd", "sdg"))
                # Only internal disks that are large enough, the best first, and what is on each one.
                self.assertEqual(menu[0].splitlines(), [
                    "nvme1n1\t1\tnvme1n1  1T Disk  has data: vfat, ext4, LVM (Linux)",
                    "nvme0n1\t0\tnvme0n1  1T Disk  empty",
                    "sdc\t0\tsdc  1T Disk  empty"])
        # Without a choice (no keyboard, or Q), it stops as before.
        self.assertIn("DISKS-NOT-EMPTY: ", self.install(*disks, full="nvme1n1", layout="linux"))
        self.assertIn("DISK-NOT-EMPTY: ", self.install(NVME, full="nvme0n1"))
        self.assertIn("cannot read it", (lambda m: self.install(empty, windows, full="nvme1n1", layout="unreadable",
                                                                 choice="nvme0n1", menu=m) and m[0])([]))
        # Empty disks need no menu.
        menu = []
        self.assertEqual(self.install(empty, HARD_DISK, menu=menu), "nvme0n1")
        self.assertEqual(menu, [None])


class ScreenTests(unittest.TestCase):
    """What screen.sh shows. It draws on a file here."""

    def draw(self, *calls, log="", disk="/dev/nvme0n1 (1T Disk)", **more):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "log").write_text(log)
            (tmp / "disk").write_text(disk + "\n")
            env = {"PATH": os.environ["PATH"], "TERMINAL": str(tmp / "tty"), "STATE": str(tmp), "LOG": str(tmp / "log"), **more}
            for call in calls:
                subprocess.run(["sh", str(STICK / "screen.sh"), *call], env=env, check=True)
            return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", (tmp / "tty").read_text())

    def test_a_stop_says_what_happened_what_is_safe_and_what_to_do(self):
        text = self.draw(("step", "1"), ("stop", "NO-DISK", "NO DISK", "It sees no disk.", "Do this.", "Then that.", "If not: stop."))
        order = ["NO DISK", "It sees no disk.", "Nothing was erased.", "What to do", "1. Do this.", "2. Then that.",
                 "-  If not: stop.", "photo", "Code NO-DISK."]
        self.assertEqual(sorted(order, key=text.index), order)

    def test_a_failure_shows_the_error_and_not_the_noise_around_it(self):
        log = """+ cp /cdrom/pool/a.deb /target
cp: cannot stat '/cdrom/pool/a.deb': No such file or directory
curtin.util.ProcessExecutionError: Unexpected error while running command.
Exit code: 1
Stderr: ''
finish: subiquity/Late/run: Command returned non-zero exit status 1.
  running sh /cdrom/t3os/screen.sh failed
"""
        early, ubuntu, t3os = (self.draw(("step", at), ("failed",), log=log) for at in "123")
        for text, code in ((early, "CHECK-FAILED"), (ubuntu, "UBUNTU-FAILED"), (t3os, "T3OS-FAILED")):
            self.assertIn(f"Code {code}.", text)
            self.assertIn("last error was:\n\n  cp: cannot stat '/cdrom/pool/a.deb': No such file", re.sub(r" +\n", "\n", text))
        self.assertIn("Nothing was erased.", early)
        for text in (ubuntu, t3os):  # never promise this after the install began
            self.assertNotIn("Nothing was erased", text)
            self.assertIn("Treat its old data as gone.", " ".join(text.split()))

    def test_a_failure_shows_an_error_that_is_only_in_the_events(self):
        events = """subiquity/Install/install:
 subiquity/Install/install/curtin_install: installing missing packages
{}
subiquity/Error/run:
 subiquity/Error/run/command_0: sh /cdrom/t3os/screen.sh failed
"""
        with tempfile.TemporaryDirectory() as tmp:
            journalctl = Path(tmp, "journalctl")  # -F lists the tags, and -t picks one
            journalctl.write_text("""#!/bin/sh
case "$*" in
*-F*) printf '%s\\n' subiquity_echo.7 subiquity_event.7 kernel ;;
*) for tag; do [ ! -e "$JOURNAL/$tag" ] || cat "$JOURNAL/$tag"; done ;;
esac
""")
            journalctl.chmod(0o755)
            env = {"LOG": "", "JOURNAL": tmp, "PATH": f"{tmp}:{os.environ['PATH']}"}
            Path(tmp, "subiquity_echo.7").write_text("policy-rc.d returned 101, not running 'restart ssh.socket'\n"
                                                   "install: No such file or directory\n  running sh /cdrom/t3os/screen.sh failed\n")
            for event, shown in (
                ("subiquity/Install/install: Failed to use fsimage: 'a.squashfs'", "Failed to use fsimage: 'a.squashfs'"),
                # Our script says more than the event about it.
                ("subiquity/Install/install: Command execution failure: ['late.sh']", "install: No such file or directory"),
                # A command of the installer. The last line of mount does not say what is wrong.
                ("subiquity/Install/install: Unexpected error while running command.\nCommand: ['mount', 'a.squashfs']\n"
                 "Exit code: 32\nStderr: mount: /tmp/a: bad superblock on /dev/loop7, or other error.\n"
                 "       dmesg(1) may have more information after failed mount system call.\n        ",
                 "mount: /tmp/a: bad superblock on /dev/loop7, or other error."),
            ):
                with self.subTest(event=event):
                    Path(tmp, "subiquity_event.7").write_text(events.format(event))
                    text = self.draw(("step", "2"), ("failed",), **env)
                    self.assertIn(f"last error was:\n\n  {shown}\n", re.sub(r" +\n", "\n", text))

    def test_a_failure_keeps_the_screen_of_a_stop(self):
        self.assertIn("NO DISK", self.draw(("step", "1"), ("stop", "NO-DISK", "NO DISK", "None."), ("failed",)))

    def test_the_ubuntu_step_says_what_it_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for name, size in (("", 1200), (".ubuntu-server", 160), (".ubuntu-server.installer", 900)):
                with open(tmp / f"ubuntu-server-minimal{name}.squashfs", "wb") as file:
                    file.truncate(size * 10**6)
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "STATE": str(tmp), "CASPER": str(tmp), "MOUNTS": str(tmp / "mounts")}

            def detail(mounts, rsync, used=0):
                (tmp / "mounts").write_text(mounts)
                for name, script in (("pgrep", f"exit {0 if rsync else 1}"), ("df", f"echo; echo /dev/x 9 {used * 10**6 // 1024} 9 1% /target")):
                    (tmp / name).write_text(f"#!/bin/sh\n{script}\n")
                    (tmp / name).chmod(0o755)
                return subprocess.run(["sh", str(STICK / "screen.sh"), "detail"], env=env, check=True, capture_output=True, text=True).stdout
            target = "/dev/mapper/a /target ext4 rw 0 0\n"
            before = detail("", False)
            self.assertEqual(detail(target, False), before)
            self.assertIn("1.7 of about 2.7 GB", detail(target, True, 1700))  # not the files of the installer itself
            self.assertIn("5.0 of about 5.0 GB", detail(target, True, 5000))
            self.assertNotEqual(detail(target, False), before)

    def test_a_network_install_speaks_of_the_cable_not_the_usb_drive(self):
        with tempfile.TemporaryDirectory() as tmp:
            usb, net = Path(tmp, "usb"), Path(tmp, "net")
            usb.write_text("BOOT_IMAGE=/casper/vmlinuz autoinstall t3os.auto quiet --- quiet\n")
            net.write_text("BOOT_IMAGE=/vmlinuz autoinstall t3os.auto ip=dhcp url=http://192.0.2.10:8080/t3os.iso --- quiet\n")
            for cmdline, says, never in ((usb, "Leave the USB drive in", "network cable"), (net, "Leave the network cable in", "USB drive")):
                for step in "14":
                    text = re.sub(r"\s*\n\s*", " ", self.draw(("step", step), CMDLINE=str(cmdline)))
                    self.assertNotIn(never, text)
                text = re.sub(r"\s*\n\s*", " ", self.draw(("step", "1"), CMDLINE=str(cmdline)))
                self.assertIn(says, text)
            self.assertIn("restarts from its disk", re.sub(r"\s*\n\s*", " ", self.draw(("step", "4"), CMDLINE=str(net))))

    def test_a_network_install_tells_the_computer_it_came_from_each_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bin_dir, got = tmp / "bin", tmp / "got"
            bin_dir.mkdir()
            # a curl that writes down what it would send
            (bin_dir / "curl").write_text(f'#!/bin/sh\nprintf \'%s | %s\\n\' "$(cat)" "$*" >>"{got}"\n')
            (bin_dir / "curl").chmod(0o755)
            path = f"{bin_dir}:{os.environ['PATH']}"
            usb, net = tmp / "usb", tmp / "net"
            usb.write_text("BOOT_IMAGE=/casper/vmlinuz autoinstall t3os.auto quiet --- quiet\n")
            net.write_text("BOOT_IMAGE=/vmlinuz autoinstall t3os.auto ip=dhcp url=http://192.0.2.10:8080/t3os.iso --- quiet\n")
            self.draw(("step", "2"), ("stop", "NO-DISK", "NO DISK", "It sees no disk."), CMDLINE=str(usb), PATH=path)
            self.draw(("step", "2"), ("stop", "NO-DISK", "NO DISK", "It sees no\x1b[2J disk."), CMDLINE=str(net), PATH=path)
            for _ in range(50):
                if got.exists() and got.read_text().count("\n") >= 2:
                    break
                time.sleep(0.05)
            lines = sorted(got.read_text().splitlines())
            self.assertEqual(len(lines), 2)  # nothing from the USB install
            self.assertIn("Install t3os on /dev/nvme0n1 (1T Disk) | ", lines[0])
            self.assertIn("http://192.0.2.10:8080/t3os-progress?step=2", lines[0])
            self.assertEqual(lines[1].split(" | ")[0], "NO-DISK: It sees no[2J disk.")  # no control characters
            self.assertIn("t3os-progress?step=stop", lines[1])

    def test_every_line_fits_on_a_screen_of_80_columns(self):
        long = "word " * 60
        for calls in ([("step", str(n))] for n in range(1, 5)), ([("step", "1"), ("stop", "A", "T", long, long, "If " + long)],):
            for call in calls:
                self.assertLessEqual(max(map(len, self.draw(*call).splitlines())), 80)
        # The cut must not leave half of a letter, wherever it falls.
        for model in ("Example NVMe SSD 1TB with Heat Sink", "é" * 60, "x" + "é" * 60):
            for step in "234":
                text = self.draw(("step", step), disk=f"/dev/nvme0n1 (931.5G {model})")
                self.assertLessEqual(max(map(len, text.splitlines())), 80)
                self.assertIn("Install t3os on /dev/nvme0n1 (931.5G ", text)
        self.assertIn("1TB with Heat...\n", self.draw(("step", "2"), disk="/dev/nvme0n1 (931.5G Example NVMe SSD 1TB with Heat Sink)"))

    ROWS = ("nvme1n1\t1\tnvme1n1  931.5G WD Blue SN550  has data: vfat, ntfs (Windows)\n"
            "nvme0n1\t0\tnvme0n1  931.5G KINGSTON SA2000M81000G  empty\n"
            "sdc\t0\tsdc  931.5G Disk  empty")

    def choose(self, keys, rows=ROWS, shell="sh"):
        """What `screen.sh choose` prints when the keyboard sends these bytes, its exit code, and the screen."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "keys").write_bytes(keys)
            env = {"PATH": os.environ["PATH"], "TERMINAL": str(tmp / "tty"), "STATE": str(tmp), "KEYS": str(tmp / "keys")}
            result = subprocess.run([shell, str(STICK / "screen.sh"), "choose", rows], env=env, capture_output=True, text=True)
            self.assertFalse((tmp / "choosing").exists(), "the clock stays off")
            screen = (tmp / "tty").read_text() if (tmp / "tty").exists() else ""
            return result.returncode, result.stdout, re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", screen)

    def test_the_disk_menu_starts_on_an_empty_disk_and_asks_for_erase_on_one_with_data(self):
        shells = ["sh"] + (["dash"] if shutil.which("dash") else [])
        cases = {
            b"\n\n": (0, "nvme0n1\n"),                 # the first empty disk, then Enter to start
            b"\x1b[B\n\n": (0, "sdc\n"),               # Down
            b"\x1b[B\x1b[B\x1b[B\n\n": (0, "nvme0n1\n"),  # around the end and back
            b"j\n\n": (0, "sdc\n"),
            b"9\n\n": (0, "nvme0n1\n"),                # no disk 9
            b"1\nERASE\n": (0, "nvme1n1 erase\n"),
            b"\x1b[A\nERASE\n": (0, "nvme1n1 erase\n"),  # Up
            b"1\nerase\n": (1, ""),                    # only the exact word, then no more keys
            b"1\n\n2\n\n": (0, "nvme0n1\n"),           # Enter alone goes back
            b"\nx": (1, ""),                           # another key goes back
            b"q": (1, ""), b"Q\n\n": (1, ""), b"": (1, ""),
        }
        for shell in shells:
            for keys, expected in cases.items():
                with self.subTest(shell=shell, keys=keys):
                    self.assertEqual(self.choose(keys, shell=shell)[:2], expected)

    def test_the_disk_menu_says_what_each_disk_holds_and_what_happens(self):
        _, _, screen = self.choose(b"q")  # each screen replaces the one before
        self.assertLessEqual(max(map(len, screen.splitlines())), 80)
        screen = re.sub(r"\s*\n\s*", " ", screen)  # the text wraps
        for text in ("CHOOSE THE DISK FOR T3OS", "It does not change the other disks.",
                     "1  nvme1n1  931.5G WD Blue SN550  has data: vfat, ntfs (Windows) >",
                     "> 2  nvme0n1  931.5G KINGSTON SA2000M81000G  empty", "starts t3os first",
                     "Q stops, and nothing is erased."):
            self.assertIn(text, screen)
        _, _, screen = self.choose(b"\n")
        self.assertIn("INSTALL T3OS ON THIS DISK?", screen)
        self.assertIn("nvme0n1  931.5G KINGSTON SA2000M81000G  empty", screen)
        _, _, screen = self.choose(b"1\n")
        self.assertIn("THIS ERASES A DISK WITH DATA", screen)
        self.assertIn("Type ERASE in capital letters", re.sub(r"\s*\n\s*", " ", screen))
        _, _, screen = self.choose(b"q", rows=self.ROWS.replace("\t1\t", "\t0\t"))
        self.assertNotIn("starts t3os first", screen)  # nothing else to start
        long = "nvme0n1\t1\tnvme0n1  931.5G " + "Example NVMe SSD 1TB with Heat Sink " * 4
        for keys in (b"q", b"\n"):
            self.assertLessEqual(max(map(len, self.choose(keys, rows=long)[2].splitlines())), 80)


class StageTests(unittest.TestCase):
    def test_private_umask_keeps_system_files_public_and_credentials_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            stick, bin_dir = tmp / "stick", tmp / "path"
            shutil.copytree(STICK, stick, ignore=shutil.ignore_patterns(".cache"))
            (tmp / "VERSION").write_text(f"version=0.0.1\nstage=alpha\ncommit={'a' * 40}\n")
            for name in ("bin", "docs", "README.md", "UPDATING.md"):
                (tmp / name).symlink_to(STICK.parent / name)
            (tmp / "id.pub").write_text("ssh-ed25519 AAAA test\n")
            # The first download comes after staging. Stop the build there.
            bin_dir.mkdir()
            (bin_dir / "curl").write_text("#!/bin/sh\nexit 1\n")
            (bin_dir / "curl").chmod(0o755)
            env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp), "BASE_ISO": "unused",
                   "T3OS_USER": "tester", "T3OS_HOME": str(tmp / "keys"), "SSH_KEYS_FILE": str(tmp / "id.pub")}
            subprocess.run(["bash", "-c", 'umask 077; chmod -R go= "$1/root"; exec "$1/build.sh"', "stage", stick],
                           env=env, capture_output=True)
            stage = stick / ".cache/stage/t3os"
            self.assertTrue((stage / "debs").is_dir(), "the build stopped before the downloads")
            mode = lambda path: path.stat().st_mode & 0o777
            guide = stage / "root/usr/local/share/t3os/guide"
            for path in [stage / "root", *(stage / "root").rglob("*")]:
                source = stick / "root" / path.relative_to(stage / "root")
                if not source.exists():  # build.sh adds these from outside root/
                    source = next(s for s in (STICK / path.name, STICK.parent / "bin" / path.name,
                                              STICK.parent / path.relative_to(guide) if guide in path.parents else path)
                                  if s.exists())
                runs = path.is_dir() or mode(source) & 0o100
                self.assertEqual(mode(path), 0o755 if runs else 0o644, path)
            self.assertTrue(mode(stage / "root/usr/local/bin/t3os-doctor") & 0o100)
            self.assertTrue((guide / "README.md").is_file())
            self.assertIn("a" * 40, (guide / "VERSION").read_text())
            self.assertEqual(mode(stage / "ssh_host_ed25519_key"), 0o600)
            self.assertEqual(mode(stick / ".cache"), 0o700)


class StorageTests(unittest.TestCase):
    """Exercise first-boot allocation with a simulated volume group after swap."""

    def allocate(self, free, existing="", in_root=0):
        script = r"""
set -euo pipefail
. "$1"
PATH=/nonexistent  # Never run a real disk tool, even if the installer changes.
vg=ubuntu-vg-1  # storage() looks it up
vg_gib() { echo "$remaining"; }
lvs() { [[ $1 == "$vg/$existing" ]]; }
lvcreate() {
    echo "$@"
    if [[ $3 == t3 ]]; then
        remaining=$((remaining - ${5%g}))
        existing=t3
    fi
}
make_data_volumes
"""
        result = subprocess.run(
            ["bash", "-c", script, "storage", STICK / "root/usr/local/lib/t3os/storage.sh"],
            env={"remaining": str(free), "existing": existing, "in_root": str(in_root)}, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    HOME = "-y -n home -l 100%FREE ubuntu-vg-1"

    def test_t3_gets_a_quarter_of_the_space_within_limits(self):
        for free, size in ((64, 32), (256, 64), (1700, 128)):
            self.assertEqual(self.allocate(free), [f"-y -n t3 -L {size}g ubuntu-vg-1", self.HOME])

    def test_retry_after_reserving_t3_only_adds_home(self):
        self.assertEqual(self.allocate(192, existing="t3"), [self.HOME])
        self.assertEqual(self.allocate(0, existing="home"), [])

    def test_small_disk_has_one_volume(self):
        self.assertEqual(self.allocate(63), [self.HOME])

    def test_a_swap_file_does_not_change_which_disks_get_a_volume_for_t3(self):
        self.assertEqual(self.allocate(84, in_root=20), ["-y -n t3 -L 32g ubuntu-vg-1", self.HOME])
        self.assertEqual(self.allocate(83, in_root=20), [self.HOME])

    def test_swap_is_at_most_an_eighth_of_the_disk_and_on_a_small_one_a_file(self):
        script = r"""
. "$1"
PATH=/nonexistent
vg=ubuntu-vg-1
vg_gib() { echo "$group_gib"; }
root_gib() { echo "$((group_gib < 200 ? group_gib / 2 : 100))"; }
awk() { echo "$ram_gib"; }
lvs() { return 1; }
lvcreate() { echo "$@"; }
blkid() { [[ $* == *swap.img ]] || echo swap; }
fallocate() { echo "$@"; }
chmod() { :; }
mkswap() { :; }
make_swap
echo "$swap"
"""
        for disk, ram, size, file in ((61, 8, 7, False), (126, 8, 15, True), (235, 64, 29, True), (500, 16, 32, False),
                                      (500, 64, 62, False), (1800, 64, 64, False)):
            with self.subTest(disk=disk, ram=ram):
                result = subprocess.run(
                    ["bash", "-c", script, "storage", STICK / "root/usr/local/lib/t3os/storage.sh"],
                    env={"group_gib": str(disk), "ram_gib": str(ram)}, text=True, capture_output=True)
                self.assertEqual(result.stdout, f"-l {size}g /swap.img\n/swap.img\n" if file else
                                 f"-y -n swap -L {size}g ubuntu-vg-1\n/dev/ubuntu-vg-1/swap\n", result.stderr)


class FirstBootTests(unittest.TestCase):
    def test_every_pc_gets_a_name(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        name = "name() {" + text.split("\nname() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
        script = "set -euo pipefail\nhostnamectl() { echo $2; }\nsed() { :; }\nsystemctl() { :; }\n" + name.replace("/sys/class/net", "$PWD/net") \
            .replace("/etc/machine-id", "machine-id").replace("/etc/hosts", "hosts") + "name"
        for cards, host in ((("enp1s0", "wlp2s0", "enx00aa"), "t3os-0001"), (("wlp2s0", "enx00aa"), "t3os-0002"),
                            (("eth0", "enx00aa"), "t3os-0003"), (("enx00aa", "lo"), "t3os-0004"), (("lo",), "t3os-cdef")):
            with self.subTest(cards=cards), tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "machine-id").write_text("0123456789abcdef\n")
                Path(tmp, "net").mkdir()
                for number, card in enumerate(("enp1s0", "wlp2s0", "eth0", "enx00aa", "lo"), 1):
                    if card in cards:
                        Path(tmp, "net", card).mkdir()
                        Path(tmp, "net", card, "address").write_text(f"02:00:00:00:00:{number:02}\n")
                result = subprocess.run(["bash", "-c", script], cwd=tmp, text=True, capture_output=True, env={
                    "T3OS_HOSTNAME": "", "T3OS_HOSTNAME_PREFIX": "t3os", "T3OS_LOCK_PASSWORD": "0", "PATH": os.environ["PATH"]})
                self.assertEqual(result.stdout.strip(), host, result.stderr)

    def test_a_blocked_website_stops_only_its_own_step(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        steps = text.split("\nfinished=()", 1)[1].split("\n# Use the same tools", 1)[0]
        script = "set -Eeuo pipefail\nstate=$PWD\nagetty() { :; }\nfinished=()" + \
            steps.replace("/usr/local/lib/t3os/console", ":") + r"""
good() { echo fine; }
blocked() { echo "curl: (6) Could not resolve host: example.com" >&2; false; echo "after the error"; }
sync() { [[ -e good.done ]] || touch good.synced; }  # before the stamp, for a power cut
finished=(start)  # the Bash of macOS cannot expand an empty array
try_step blocked "installing a (slow)"
try_step good "installing b (slow)"
echo "finished: ${finished[*]}"
echo "failed: ${failed[*]}: $(last_line "${failed[0]}")"
step blocked "installing a"
echo "after the error"
"""
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(["bash", "-c", script], cwd=tmp, text=True, capture_output=True)
            self.assertTrue(Path(tmp, "good.done").exists())
            self.assertTrue(Path(tmp, "good.synced").exists())
            self.assertFalse(Path(tmp, "blocked.done").exists())
        reason = "curl: (6) Could not resolve host: example.com"
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("after the error", result.stdout)
        self.assertIn(f"finished: start installing b\nfailed: blocked: {reason}\n", result.stdout, result.stderr)
        self.assertTrue(result.stdout.endswith(f"t3os: blocked failed, retrying in 20 s: {reason}\n"), result.stdout)

    def test_the_dev_tools_install_next_to_the_other_steps(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        steps = text.split("\nfinished=()", 1)[1].split("\n# Use the same tools", 1)[0]
        lanes = "\n(\n  status()" + text.split("\n(\n  status()", 1)[1].split("\n# Try the failed steps", 1)[0]
        script = "set -Eeuo pipefail\nstate=$PWD\nagetty() { :; }\nfinished=()" + \
            steps.replace("/usr/local/lib/t3os/console", "show") + r"""
sync() { :; }
show() { [[ $1 != *"dev tools"* ]] || touch tools.shown; }
wait_for() { until [[ -e $1 ]]; do sleep 0.01; done; }
tools() {
  echo ran >>tools.runs; touch tools.up; wait_for desktop.up
  [[ ! -e online ]] || return 0
  wait_for tools.shown  # after all the others
  echo blocked; false; echo "after the error"
}
desktop() { echo ran >>desktop.runs; touch desktop.up; wait_for tools.up; }
claude() { [[ -e online ]] || { echo no claude; false; }; }
codex() { :; }
t3code() { :; }
finished=(start)  # the Bash of macOS cannot expand an empty array
""" + lanes + r"""
echo "finished: ${finished[*]}"
echo "failed: ${failed[*]-}"
"""
        with tempfile.TemporaryDirectory() as tmp:
            def boot():
                result = subprocess.run(["bash", "-c", script], cwd=tmp, text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                lines = result.stdout.splitlines()
                return [line for line in lines if line.startswith("t3os: ")], lines[-2:]
            screen, end = boot()
            self.assertEqual(screen, [f"t3os: installing {what}" for what in (
                "the agent screen", "Claude Code", "Codex", "T3 Code", "dev tools (slow)")])
            self.assertEqual(end, ["finished: start installing the agent screen installing Codex installing T3 Code",
                                   "failed: claude tools"])
            self.assertEqual(Path(tmp, "tools.log").read_text(), "blocked\n")
            self.assertFalse(Path(tmp, "tools.done").exists())
            # The next try runs only the two steps that failed.
            Path(tmp, "online").touch()
            screen, end = boot()
            self.assertEqual(screen[0], "t3os: installing Claude Code")
            self.assertEqual(end, ["finished: start installing the agent screen installing Claude Code installing Codex "
                                   "installing T3 Code installing dev tools", "failed: "])
            self.assertEqual(Path(tmp, "tools.runs").read_text(), "ran\nran\n")
            self.assertEqual(Path(tmp, "desktop.runs").read_text(), "ran\n")

    def test_the_installers_stay_in_the_service(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        code = re.sub(r"^\s*#.*$", "", text, flags=re.M)
        self.assertIn("runuser -u", code)
        self.assertNotRegex(code, r"runuser (-l|--login|-) ")

    def test_go_install_and_cargo_install_are_on_path(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        line = re.search(r"^tool_path='([^']+)'$", text, re.M).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            for folder, name in (("go/bin", "gohi"), (".cargo/bin", "rshi")):
                f = Path(tmp, folder, name)
                f.parent.mkdir(parents=True)
                f.write_text("#!/bin/sh\n")
                f.chmod(0o755)
            r = subprocess.run(["bash", "-c", f'HOME={tmp}; {line}; command -v gohi; command -v rshi'],
                               capture_output=True, text=True, env={"HOME": tmp, "PATH": "/usr/bin:/bin"})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual([Path(p).name for p in r.stdout.split()], ["gohi", "rshi"])

    @unittest.skipUnless(shutil.which("flock"), "needs flock")
    def test_two_steps_never_use_apt_at_the_same_time(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        steps = "one_apt() {" + text.split("\none_apt() {", 1)[1].split("\n# A power cut during", 1)[0]
        script = "set -Eeuo pipefail\n" + steps.replace("/run/t3os-firstboot", "$PWD") \
            .replace("/usr/local/sbin/t3os-desktop-setup", "setup") + r"""
use_apt() { echo "$1 starts" >>apt; sleep 0.3; echo "$1 ends" >>apt; }
setup() { use_apt desktop; false; echo "after the error"; }
as_user() { case $1 in *install-deps*) use_apt playwright ;; esac; }
desktop & one=$!
tools & two=$!
wait $two
! wait $one
"""
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(["bash", "-c", script], cwd=tmp, text=True, capture_output=True, timeout=30)
            self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
            turns = Path(tmp, "apt").read_text().splitlines()
        self.assertCountEqual(turns, ["desktop starts", "desktop ends", "playwright starts", "playwright ends"])
        self.assertEqual(turns[0].split()[0], turns[1].split()[0])

    def test_failed_steps_are_tried_again_for_10_minutes(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        start = "\n[[ -e $state/retry ]]"
        block = start + text.split(start, 1)[1].split("\nfinished=()", 1)[0]
        script = "set -euo pipefail\nstate=$PWD\nstatus() { echo $1; }\nlast_line() { :; }\nfailed=($names)\n" + block
        for names, minutes, done in (("claude", 0, False), ("claude", 9, False), ("claude", 11, True), ("", 0, True)):
            with self.subTest(names=names, minutes=minutes), tempfile.TemporaryDirectory() as tmp:
                if minutes:
                    Path(tmp, "retry").touch()
                    os.utime(Path(tmp, "retry"), (time.time() - minutes * 60,) * 2)
                result = subprocess.run(["bash", "-c", script], cwd=tmp, text=True, capture_output=True,
                                        env={"names": names, "PATH": os.environ["PATH"]})
                self.assertEqual((result.returncode, Path(tmp, "done").exists(), Path(tmp, "retry").exists()),
                                 (0, True, False) if done else (1, False, True), result.stderr)

    def test_a_name_with_the_word_incomplete_does_not_make_the_ready_screen_yellow(self):
        console = (STICK / "root/usr/local/lib/t3os/console").read_text() \
            .replace("/etc/issue.d", "issue.d").replace("/usr/local/lib/t3os/release", "echo test")
        rest = "ssh sam@incomplete-box (no Tailscale key on the stick: local network only)"
        for status, title in (
                (f"ready: {rest}", "42m  READY "),
                ("ready: ssh sam@box (Tailscale not joined: invalid key)", "43m  READY, BUT SOMETHING IS MISSING "),
                (f"incomplete, desktop failed (see /var/lib/t3os/desktop.log): {rest}", "43m  READY, BUT SOMETHING IS MISSING "),
                (f"dev tools incomplete (see /var/lib/t3os/tools.log): {rest}", "43m  READY, BUT SOMETHING IS MISSING ")):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                subprocess.run(["bash", "-c", console, "console", status], cwd=tmp, check=True)
                self.assertIn(title, Path(tmp, "issue.d/t3os.issue").read_text())

    def test_the_ping_says_only_that_an_install_finished(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        ping = "count_install() {" + text.split("\ncount_install() {", 1)[1].split("\nEOF\n}\n", 1)[0] + "\nEOF\n}\n"
        script = "set -Eeuo pipefail\nstate=$PWD\ntrap 'echo trapped' ERR\n" \
            'curl() { echo "${@: -1}" >>urls; cat >body; return 6; }\n' + ping + "count_install\ncount_install\necho rebooting"
        for on in ("1", "0", None):  # None: settings from before the ping
            with self.subTest(on=on), tempfile.TemporaryDirectory() as tmp:
                result = subprocess.run(["bash", "-c", script], cwd=tmp, text=True, capture_output=True,
                                        env={"PATH": os.environ["PATH"]} | ({"T3OS_INSTALL_PING": on} if on else {}))
                # A failed ping does not stop first boot.
                self.assertEqual((result.returncode, result.stdout), (0, "rebooting\n"), result.stderr)
                self.assertEqual(Path(tmp, "body").exists(), on == "1")
                if on != "1":
                    continue
                # Running first boot again does not send it again.
                self.assertEqual(Path(tmp, "urls").read_text(), "https://ingest.t3.codes/v2/events\n")
                body = json.loads(Path(tmp, "body").read_text())
                (event,) = body.pop("events")
                self.assertEqual(body, {"schemaVersion": 2, "tier": "minimal", "installId": None})
                self.assertRegex(event.pop("uuid"), r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-8[0-9a-f]{3}-[0-9a-f]{12}$")
                self.assertRegex(event.pop("timestamp"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
                self.assertEqual(event, {"event": "t3os.install_completed", "properties": {}})


class DevToolsTests(unittest.TestCase):
    def test_a_tool_from_github_needs_a_release_tag(self):
        tools = {  # its newest tag, the file of that release, and where the program is in it
            "delta": ("0.1", "delta-0.1-x86_64-unknown-linux-musl.tar.gz", "delta-0.1-x86_64-unknown-linux-musl/delta"),
            "lazygit": ("v0.2", "lazygit_0.2_Linux_x86_64.tar.gz", "lazygit"),
            "fd": ("v0.3", "fd-v0.3-x86_64-unknown-linux-musl.tar.gz", "fd-v0.3-x86_64-unknown-linux-musl/fd"),
            "rg": ("0.4", "ripgrep-0.4-x86_64-unknown-linux-musl.tar.gz", "ripgrep-0.4-x86_64-unknown-linux-musl/rg"),
            "just": ("0.5", "just-0.5-x86_64-unknown-linux-musl.tar.gz", "just"),
            "cloc": ("v0.6", "cloc-0.6.pl", None),
            "hyperfine": ("v0.7", "hyperfine-v0.7-x86_64-unknown-linux-musl.tar.gz", "hyperfine-v0.7-x86_64-unknown-linux-musl/hyperfine")}
        stubs = dict.fromkeys("git gh tig jq btop tmux fnm ffmpeg yt-dlp tokei go bun vp pnpm opencode ccusage npx".split(), "") | {
            "uname": '[ "$1" = -s ] && echo Linux || echo x86_64',
            # A lookup answers $ANSWER with the project and its tag. A download is a real file.
            "curl": """for url; do :; done
                case $url in
                */releases/latest) p=${url#https://github.com/} p=${p%/releases/latest}
                    printf "$ANSWER" "$p" "$(cat "$HOME/tags/${p#*/}")"; exit $STATUS ;;
                esac
                echo "$url" >>"$HOME/downloads"; cp "$HOME/files/${url##*/}" $3"""}
        for status, answer, works in (("0", "https://github.com/%s/releases/tag/%s", True), ("0", "https://github.com/%s/releases", False),
                                      ("35", "", False), ("56", "https://github.com/%s/releases/tag/%s", False)):
            with self.subTest(curl=status, answer=answer), tempfile.TemporaryDirectory() as tmp:
                for name, text in stubs.items():
                    Path(tmp, name).write_text(f"#!/bin/bash\n{text}\n")
                    Path(tmp, name).chmod(0o755)
                for name in ("bash", "cat", "chmod", "cp", "install", "mkdir", "mktemp", "rm", "tar"):
                    Path(tmp, name).symlink_to(shutil.which(name))
                Path(tmp, "tags").mkdir()
                Path(tmp, "files").mkdir()
                Path(tmp, "downloads").touch()
                for tool, (tag, file, inner) in tools.items():
                    Path(tmp, "tags", {"rg": "ripgrep"}.get(tool, tool)).write_text(tag)
                    Path(tmp, "program").write_text(f"This is {tool}")
                    if inner:
                        with tarfile.open(Path(tmp, "files", file), "w") as archive:
                            archive.add(Path(tmp, "program"), inner)
                    else:
                        shutil.copy(Path(tmp, "program"), Path(tmp, "files", file))
                result = subprocess.run(["bash", str(STICK / "install-linux-user.sh")], text=True, capture_output=True,
                                        env={"HOME": tmp, "PATH": tmp, "STATUS": status, "ANSWER": answer})
                installed = {path.name: path.read_text() for path in Path(tmp, ".local/bin").iterdir()}
                self.assertEqual(installed, {tool: f"This is {tool}" for tool in tools} if works else {}, result.stderr)
                self.assertEqual(len(Path(tmp, "downloads").read_text().split()), len(tools) if works else 0)

    def test_a_blocked_website_costs_only_its_own_tool(self):
        stubs = dict.fromkeys("git gh delta lazygit tig rg fd jq btop tmux ffmpeg cloc tokei just hyperfine go vp pnpm npx".split(), "") | {
            "uname": '[ "$1" = -s ] && echo Linux || echo x86_64',
            "bun": "mkdir -p ~/.bun/bin; cp $0 ~/.bun/bin/ccusage",
            "curl": """case "$*" in
                *fnm*) exit 6 ;;
                *yt-dlp*) echo half >"$3"; exit 18 ;;
                *opencode*) echo 'mkdir -p ~/.opencode/bin; echo >~/.opencode/bin/opencode; chmod +x ~/.opencode/bin/opencode' ;;
            esac"""}
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in stubs.items():
                Path(tmp, name).write_text(f"#!/bin/sh\n{text}\n")
                Path(tmp, name).chmod(0o755)
            for name in ("bash", "cat", "chmod", "cp", "install", "mkdir", "mktemp", "rm"):
                Path(tmp, name).symlink_to(shutil.which(name))
            result = subprocess.run(["bash", str(STICK / "install-linux-user.sh")], text=True, capture_output=True,
                                    env={"HOME": tmp, "PATH": tmp})
        self.assertEqual(result.returncode, 1)
        missing = [line.split()[1] for line in result.stdout.splitlines() if line.startswith("  MISS")]
        self.assertEqual(missing, ["fnm", "yt-dlp"], result.stdout + result.stderr)

    def test_half_of_an_installer_does_not_run(self):
        stubs = dict.fromkeys("git gh delta lazygit tig rg fd jq btop tmux ffmpeg yt-dlp cloc tokei just hyperfine go npx ccusage".split(), "") | {
            "uname": '[ "$1" = -s ] && echo Linux || echo x86_64',
            # The first half of each installer already puts the program in its place.
            "curl": """case "$*" in *fnm*) t=fnm ;; *bun*) t=bun ;; *vite*) t=vp ;; *pnpm*) t=pnpm ;; *) t=opencode ;; esac
                echo "echo $t \\$* >>~/ran; echo >~/.local/bin/$t; chmod +x ~/.local/bin/$t"
                exit $STATUS"""}
        for status, code, ran in (("18", 1, ""), ("0", 0, "fnm --install-dir {}/.local/bin --skip-shell\nbun\nvp\npnpm\nopencode\n")):
            with self.subTest(curl=status), tempfile.TemporaryDirectory() as tmp:
                for name, text in stubs.items():
                    Path(tmp, name).write_text(f"#!/bin/sh\n{text}\n")
                    Path(tmp, name).chmod(0o755)
                for name in ("bash", "cat", "chmod", "env", "mkdir", "mktemp", "rm", "sh"):
                    Path(tmp, name).symlink_to(shutil.which(name))
                Path(tmp, "ran").touch()
                result = subprocess.run(["bash", str(STICK / "install-linux-user.sh")], text=True, capture_output=True,
                                        env={"HOME": tmp, "PATH": tmp, "STATUS": status})
                self.assertEqual(Path(tmp, "ran").read_text(), ran.format(tmp), result.stdout + result.stderr)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)

    def test_half_of_an_installer_does_not_run_in_first_boot(self):
        text = (STICK / "root/usr/local/sbin/t3os-firstboot").read_text()
        tools = "try_tool_install() {" + text.split("\ntry_tool_install() {", 1)[1].split("\n# The agent screen:", 1)[0]
        # as_user runs its commands in the same way, but as the user.
        script = """as_user() { bash -c "set -o pipefail; $1"; }\none_apt() { :; }\nsleep() { :; }\n""" + tools + "\ntools"
        for status, ran in (("18", ""), ("0", "https://vite.plus\nhttps://astral.sh/uv/install.sh\n")):
            with self.subTest(curl=status), tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "curl").write_text('#!/bin/sh\necho "echo $2 >>ran"\nexit $STATUS\n')
                Path(tmp, "curl").chmod(0o755)
                for name in ("bash", "sh"):
                    Path(tmp, name).symlink_to(shutil.which(name))
                Path(tmp, "ran").touch()
                subprocess.run(["bash", "-c", script], cwd=tmp, env={"PATH": tmp, "STATUS": status}, capture_output=True)
                self.assertEqual(Path(tmp, "ran").read_text(), ran)

    def test_a_failed_playwright_chromium_download_fails_verification(self):
        stubs = dict.fromkeys("git gh delta lazygit tig rg fd jq btop tmux fnm ffmpeg yt-dlp cloc tokei just curl hyperfine go vp pnpm opencode".split(), "") | {
            "uname": '[ "$1" = -s ] && echo Linux || echo x86_64',
            "bun": "mkdir -p ~/.bun/bin; cp $0 ~/.bun/bin/ccusage",
            "npx": "exit 1",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in stubs.items():
                Path(tmp, name).write_text(f"#!/bin/sh\n{text}\n")
                Path(tmp, name).chmod(0o755)
            for name in ("bash", "cat", "chmod", "cp", "install", "mkdir", "mktemp", "rm"):
                Path(tmp, name).symlink_to(shutil.which(name))
            result = subprocess.run(["bash", str(STICK / "install-linux-user.sh")], text=True, capture_output=True,
                                    env={"HOME": tmp, "PATH": tmp})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        missing = [line.split()[1] for line in result.stdout.splitlines() if line.startswith("  MISS")]
        self.assertEqual(missing, ["playwright-chromium"], result.stdout + result.stderr)
        self.assertNotIn("All common tools present.", result.stdout)


class AgentUpdateTests(unittest.TestCase):
    def update(self, *tools, codex=".codex/packages/standalone/releases/1/bin/codex",
               removed=False):
        """Runs the hourly job with stand-ins for these tools. Returns its result and their calls."""
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir, log = Path(tmp, ".local/bin"), Path(tmp, "log")
            bin_dir.mkdir(parents=True)
            for name in (*tools, "curl"):
                script = f'#!/bin/sh\necho "{name} $*" >>{log}\n'
                if name == "curl":
                    script += f"echo 'echo installer $CODEX_NON_INTERACTIVE >>{log}'\n"
                file = Path(tmp, codex) if name == "codex" else Path(bin_dir, name)
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(script)
                file.chmod(0o755)
                if name == "codex":
                    Path(bin_dir, name).symlink_to(file)
                    if removed:
                        file.unlink()
            result = subprocess.run(["bash", str(STICK / "root/usr/local/bin/t3os-update-agents")],
                                    env={"HOME": tmp}, text=True, capture_output=True)
            return result, log.read_text().splitlines()

    def test_the_hourly_update_leaves_the_codex_server_alone(self):
        result, calls = self.update("codex", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["curl -fsSL https://chatgpt.com/codex/install.sh", "installer 1",
                                 "claude install latest", "codex --version", "claude --version"])

    def test_a_codex_from_npm_updates_itself(self):
        result, calls = self.update("codex", "claude", codex=".local/lib/node_modules/@openai/codex/bin/codex.js")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["codex update", "claude install latest", "codex --version", "claude --version"])

    def test_the_hourly_update_does_not_bring_back_a_removed_codex(self):
        result, calls = self.update("claude")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, ["claude install latest", "claude --version"])

    def test_the_hourly_update_does_not_bring_back_a_codex_whose_link_is_left(self):
        result, calls = self.update("codex", "claude", removed=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, ["claude install latest", "claude --version"])


class BootEntryTests(unittest.TestCase):
    """t3os-boot-entry: the PC's boot menu says t3os, not ubuntu. efibootmgr is a fake here."""

    ESP = "6b2f2f5e-0000-4000-8000-000000000001"
    OTHER = "0c1d2e3f-0000-4000-8000-000000000002"  # another disk, with its own Ubuntu

    def run_it(self, entries, efi=True, full=False, new_format=True, order=None):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bin_dir, state, calls, boot_order = tmp / "bin", tmp / "entries", tmp / "calls", tmp / "order"
            bin_dir.mkdir()
            (tmp / "efi").mkdir()
            Path(tmp, "class/block/nvme1n1p1").mkdir(parents=True)
            Path(tmp, "class/block/nvme1n1p1/partition").write_text("1\n")
            state.write_text("".join(f"{line}\n" for line in entries))
            boot_order.write_text(",".join(order if order is not None else [line[4:8] for line in entries]))
            path = "File(\\EFI\\ubuntu\\shimx64.efi)" if not new_format else "/\\EFI\\ubuntu\\shimx64.efi"
            fakes = {
                "findmnt": "echo /dev/nvme1n1p1",
                "blkid": f"echo {self.ESP}",
                "lsblk": "echo nvme1n1",
                # Lists (with or without -v), -c adds an entry first in the order, -b N -B removes one
                # (also from the order), -o sets the order. Each call is written down.
                "efibootmgr": f"""echo "$*" >>"{calls}"
add= remove= label= set=
while [ $# -gt 0 ]; do
  case $1 in -c) add=1 ;; -B) remove=1 ;; -b) number=$2 ;; -L) label=$2 ;; -o) set=$2 ;; esac
  shift
done
if [ -n "$add" ]; then
  {"exit 5" if full else ""}
  number=$(printf '%04X' $(( $(wc -l <"{state}") + 7 )))
  printf 'Boot%s* %s\\tHD(1,GPT,{self.ESP},0x800,0x100000)%s\\n' "$number" "$label" '{path}' >>"{state}"
  sep=; [ ! -s "{boot_order}" ] || sep=,
  printf '%s' "$number$sep" | cat - "{boot_order}" >"{boot_order}.new"; mv "{boot_order}.new" "{boot_order}"
elif [ -n "$remove" ]; then
  grep -v "^Boot$number" "{state}" >"{state}.new" || true
  mv "{state}.new" "{state}"
  tr ',' '\\n' <"{boot_order}" | grep -vx "$number" | paste -sd, - >"{boot_order}.new" || true
  mv "{boot_order}.new" "{boot_order}"
elif [ -n "$set" ]; then
  printf '%s' "$set" >"{boot_order}"
else
  echo "BootCurrent: 0001"
  echo "BootOrder: $(cat "{boot_order}")"
  cat "{state}"
fi""",
            }
            for name, body in fakes.items():
                (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
                (bin_dir / name).chmod(0o755)
            env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "EFI": str(tmp / ("efi" if efi else "none")), "SYS": str(tmp)}
            done = subprocess.run(["sh", str(STICK / "root/usr/local/sbin/t3os-boot-entry")], env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.order = boot_order.read_text().strip()
            labels = sorted(re.sub(r"^Boot[0-9A-F]{4}\*? ([^\t]*)\t.*GPT,([^,]*),.*", r"\1 \2", line)
                            for line in state.read_text().splitlines())
            return labels, calls.read_text().splitlines() if calls.exists() else [], done.stderr

    def entry(self, number, label, uuid=None, path="/\\EFI\\ubuntu\\shimx64.efi"):
        return f"Boot{number}* {label}\tHD(1,GPT,{uuid or self.ESP},0x800,0x100000){path}"

    def test_the_ubuntu_entry_of_this_disk_becomes_t3os_and_windows_stays(self):
        windows = "Boot0000* Windows Boot Manager\tHD(1,GPT,11111111-0000-4000-8000-000000000003,0x800,0x32000)/\\EFI\\Microsoft\\Boot\\bootmgfw.efi"
        labels, calls, _ = self.run_it([windows, self.entry("0003", "ubuntu")])
        self.assertEqual(labels, sorted([f"Windows Boot Manager 11111111-0000-4000-8000-000000000003", f"t3os {self.ESP}"]))
        self.assertIn("-q -c -d /dev/nvme1n1 -p 1 -L t3os -l \\EFI\\ubuntu\\shimx64.efi", calls)
        self.assertIn("-q -b 0003 -B", calls)

    def test_t3os_takes_the_place_of_the_old_entry_in_the_boot_order(self):
        windows = "Boot0000* Windows Boot Manager\tHD(1,GPT,11111111-0000-4000-8000-000000000003,0x800,0x32000)/\\EFI\\Microsoft\\Boot\\bootmgfw.efi"
        # The owner put Windows first, and another system second: the PC still starts Windows.
        self.run_it([windows, self.entry("0001", "Fedora", uuid=self.OTHER, path="/\\EFI\\fedora\\shimx64.efi"), self.entry("0002", "Ubuntu")], order=["0000", "0001", "0002", "000B"])
        self.assertEqual(self.order, "0000,0001,000A,000B")
        # Right after an install, the new entry is first: t3os stays first.
        self.run_it([windows, self.entry("0003", "ubuntu")], order=["0003", "0000"])
        self.assertEqual(self.order, "0009,0000")
        # An entry that is not in the order: the order stays as the firmware made it.
        self.run_it([windows, self.entry("0003", "ubuntu")], order=["0000"])
        self.assertEqual(self.order, "0009,0000")

    def test_the_installer_names_it_with_a_capital_u(self):
        labels, _, _ = self.run_it([self.entry("0007", "Ubuntu")])
        self.assertEqual(labels, [f"t3os {self.ESP}"])

    def test_efibootmgr_17_writes_the_path_differently(self):
        labels, _, _ = self.run_it([self.entry("0003", "ubuntu", path="File(\\EFI\\ubuntu\\shimx64.efi)")], new_format=False)
        self.assertEqual(labels, [f"t3os {self.ESP}"])

    def test_after_a_grub_update_only_the_new_ubuntu_entry_goes(self):
        labels, calls, _ = self.run_it([self.entry("0007", "t3os"), self.entry("0008", "ubuntu")])
        self.assertEqual(labels, [f"t3os {self.ESP}"])
        self.assertFalse([call for call in calls if "-c" in call.split()])  # no second t3os entry
        # a GRUB update put ubuntu first; t3os keeps the place that the owner gave it
        self.run_it([self.entry("0000", "Windows Boot Manager", uuid=self.OTHER, path="/\\EFI\\Microsoft\\Boot\\bootmgfw.efi"), self.entry("0007", "t3os"), self.entry("0008", "ubuntu")], order=["0008", "0000", "0007"])
        self.assertEqual(self.order, "0000,0007")

    def test_an_ubuntu_on_another_disk_is_not_touched(self):
        labels, calls, _ = self.run_it([self.entry("0004", "ubuntu", uuid=self.OTHER)])
        self.assertEqual(labels, [f"ubuntu {self.OTHER}"])
        self.assertEqual([call for call in calls if call != "-v"], [])

    def test_a_full_firmware_keeps_the_ubuntu_entry(self):
        labels, _, stderr = self.run_it([self.entry("0003", "ubuntu")], full=True)
        self.assertEqual(labels, [f"ubuntu {self.ESP}"])  # never removed without a new one
        self.assertIn("keeps the name ubuntu", stderr)

    def test_nothing_happens_without_uefi(self):
        labels, calls, _ = self.run_it([self.entry("0003", "ubuntu")], efi=False)
        self.assertEqual((labels, calls), ([f"ubuntu {self.ESP}"], []))

    def test_apt_runs_it_after_each_install(self):
        hook = (STICK / "root/etc/apt/apt.conf.d/99t3os-boot-entry").read_text()
        self.assertIn('DPkg::Post-Invoke { "if [ -x /usr/local/sbin/t3os-boot-entry ]; then /usr/local/sbin/t3os-boot-entry || true; fi"; };', hook)
        self.assertIn("curtin in-target -- /usr/local/sbin/t3os-boot-entry", (STICK / "late.sh").read_text())
