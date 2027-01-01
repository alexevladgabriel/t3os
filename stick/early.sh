#!/bin/sh
# Picks the disk for t3os and writes it into /autoinstall.yaml, which the installer
# reads again after this script. Until then that file names a disk that does not
# exist, so a failure here cannot erase anything.
# Only the explicit ERASE menu entry may overwrite a disk with data.
# Do not mount existing filesystems or activate their volume groups.
set -eu

draw() { sh /cdrom/t3os/screen.sh "$@" || true; }
stop() { # <code> <title> <what is wrong> [<what to do>]...
  echo "t3os: $1: $3 Nothing was erased." >&2
  draw stop "$@"
  shift 3
  [ $# -eq 0 ] || printf '%s\n' "$@" | sed 's/^/t3os: /' >&2
  exit 1
}
describe() { echo "/dev/$1 ($(lsblk -dno SIZE,MODEL "/dev/$1" | awk '{ $1 = $1; print }'))"; }
cmdline=$(cat /proc/cmdline)
# A network install (PXE) has url= on the kernel line: no USB drive to take out.
if printf '%s\n' "$cmdline" | grep -Eq '(^|[[:space:]])url='; then
  done_installing="If t3os just finished installing: start the PC from its disk (its boot menu, often F8, F11 or F12), not from the network. Or turn off network boot in the firmware setup."
else
  done_installing="If t3os just finished installing: remove the USB drive, and press Ctrl+Alt+Del."
fi

draw step 1
udevadm settle -t 30 || true
# The drive that the installer runs from. /cdrom can be a partition of it, or a device on
# top of it: with Ventoy it is /dev/mapper/ventoy, which lsblk does not find. So ask sysfs.
media=$(readlink -f "/sys/dev/block/$(findmnt -no MAJ:MIN /cdrom | tr -d ' ' | sort -u)") || media=unknown
while set -- "$media"/slaves/* && [ -e "$1" ]; do media=$(readlink -f "$1"); done
[ ! -e "$media/partition" ] || media=$(dirname "$media")
media=$(basename "$media")
# Without this drive, the list below could offer the drive that the installer runs from.
[ -e "/sys/block/$media" ] || stop BOOT-DRIVE-UNKNOWN "THE INSTALLER CANNOT FIND ITS OWN USB DRIVE" \
  "It cannot tell which drive it runs from, so it cannot be sure that it leaves that drive alone." \
  "Write the installer to a whole USB drive with stick/flash.sh, and start the PC from that one."

# Internal disks: not the installer, no USB drives and no SD cards. Under 100 MB,
# it is a floppy drive, an empty card reader or a boot area of eMMC. The best one
# comes first: the largest SSD of 60 GB or more, because a smaller one can be a
# cache, and then the largest disk.
disks=$(lsblk -dbnro NAME,TYPE,SIZE,ROTA,TRAN | while read -r disk type size rota tran; do
  [ "$type" = disk ] && [ "$disk" != "$media" ] && [ "$tran" != usb ] && [ "$size" -ge 100000000 ] || continue
  [ "$(cat "/sys/block/$disk/device/type" 2>/dev/null)" != SD ] || continue
  [ "$rota" = 0 ] && [ "$size" -ge 60000000000 ] && rank=1 || rank=2
  echo "$rank $size $disk"
done | sort -k1,1n -k2,2nr)
[ -n "$disks" ] || stop NO-DISK "NO INTERNAL DISK FOUND" \
  "The installer sees no disk in this PC that it can use. USB drives and SD cards do not count." \
  "Open the firmware setup of the PC, and set the storage mode to AHCI, not RAID or RST." \
  "Restart and try again."
size=$(echo "$disks" | head -n 1 | cut -d' ' -f2)
target=$(echo "$disks" | head -n 1 | cut -d' ' -f3)
[ "$size" -ge 30000000000 ] || stop DISK-TOO-SMALL "THE DISK IS TOO SMALL" \
  "$(describe "$target") is too small. t3os needs a disk of 30 GB or more." "Use a PC with a larger disk."
# ERASE cannot ask which disk to take, so it works only when there is one.
names=$(echo "$disks" | cut -d' ' -f3)
several() { # <code> <title>
  stop "$1" "$2" "ERASE works only when the PC has one internal disk. This one has:
$(for disk in $names; do describe "$disk"; done)" \
    "Turn the PC off, and disconnect each disk that you want to keep. Or turn it off in the firmware setup." \
    "Start the installer again. Press the down arrow within 5 seconds, and pick ERASE."
}

# A whole-disk filesystem can have no partitions. Check both the device
# tree and the signatures. A failed probe counts as data.
has_data() {
  children=$(lsblk -nro NAME "/dev/$1")
  signatures=$(wipefs --no-act --noheadings --output TYPE "/dev/$1") || signatures=unreadable
  [ "$children" != "$1" ] || [ -n "$signatures" ]
}
contents() { # what is on a disk, in a few words. Reads the udev database, mounts nothing.
  types=$(lsblk -nro FSTYPE "/dev/$1" 2>/dev/null | awk 'NF && !seen[$0]++ {
    if ($0 == "ntfs" || $0 == "BitLocker") $0 = $0 " (Windows)"; else if ($0 == "LVM2_member") $0 = "LVM (Linux)"
    printf "%s%s", sep, $0; sep = ", " }') || types=
  [ "$signatures" != unreadable ] || types="cannot read it"
  echo "${types:-partitions}"
}
# The user picks the disk on the t3os screen. Empty when there is no keyboard or they stop.
# screen.sh asks for the word ERASE before it names a disk with data, and adds " erase".
# Check that here too, so that nothing else can turn a choice into an erase.
choose() {
  list=$(echo "$disks" | while read -r _ size disk; do
    [ "$size" -ge 30000000000 ] || continue
    if has_data "$disk"; then data=1 what="has data: $(contents "$disk")"; else data=0 what=empty; fi
    printf '%s\t%s\t%s  %s  %s\n' "$disk" "$data" "$disk" "$(lsblk -dno SIZE,MODEL "/dev/$disk" | LC_ALL=C tr -cd ' -~\n' | awk '{ $1 = $1; print }')" "$what"
  done)
  answer=$(sh /cdrom/t3os/screen.sh choose "$list") || answer=
  [ -n "$answer" ] || return 1
  chosen=${answer% erase}
  data=$(printf '%s\n' "$list" | awk -F '\t' -v disk="$chosen" '$1 == disk { print $2 }')
  [ -n "$data" ] || stop BAD-CHOICE "THE INSTALLER GOT A DISK THAT WAS NOT ON THE LIST" \
    "The screen named \"$chosen\"." "Press Ctrl+Alt+Del, and try again."
  [ "$data" = 0 ] || [ "$answer" = "$chosen erase" ] || stop BAD-CHOICE "THE ERASE WAS NOT CONFIRMED" \
    "$(describe "$chosen") has data, and the word ERASE did not come with the choice." "Press Ctrl+Alt+Del, and try again."
  target=$chosen
}

# An empty disk next to disks with data, such as Windows on another disk, needs no question:
# installing there erases nothing. Not when a disk with data looks like Linux (an older
# Ubuntu, or t3os itself: a USB drive left in after the install would install again) or
# cannot be read. Then the user chooses on the screen.
LINUX='LVM2_member|ext[234]|xfs|btrfs|swap|crypto_LUKS'
empty_disk() { # the best internal disk of 30 GB or more without data, or nothing
  echo "$disks" | while read -r _ size disk; do
    [ "$size" -ge 30000000000 ] || continue
    if ! has_data "$disk"; then echo "$disk" && break; fi
  done
}
only_foreign_data() { # every disk with data can be read and has no Linux file system
  for disk in $names; do
    has_data "$disk" || continue
    [ "$signatures" != unreadable ] || return 1
    ! { lsblk -nro FSTYPE "/dev/$disk" 2>/dev/null; printf '%s\n' "$signatures"; } | grep -Eqx "$LINUX" || return 1
  done
}

if ! printf '%s\n' "$cmdline" | grep -Eq '(^| )t3os\.erase( |$)'; then
  kept=$(for disk in $names; do if has_data "$disk"; then describe "$disk"; fi; done)
  empty=$(empty_disk)
  if [ -n "$kept" ] && [ -n "$empty" ] && only_foreign_data; then
    target=$empty
    echo "t3os: $(describe "$target") is empty, so t3os goes there without a question. These keep their data:"
    printf '%s\n' "$kept" | sed 's/^/t3os:   /'
    names=$target # nothing below asks again
  fi
  for disk in $names; do
    has_data "$disk" || continue
    ! choose || break
    [ "$names" = "$target" ] || several DISKS-NOT-EMPTY "THIS PC HAS SEVERAL DISKS, AND ONE HAS DATA ON IT"
    stop DISK-NOT-EMPTY "THIS PC ALREADY HAS DATA ON ITS DISK" "$(describe "$disk") is not empty." \
      "$done_installing" \
      "If you want to delete everything on this disk and install t3os: press Ctrl+Alt+Del. At the menu, press the down arrow within 5 seconds, and pick ERASE."
  done
elif [ "$names" != "$target" ]; then
  choose || several SEVERAL-DISKS "THIS PC HAS MORE THAN ONE INTERNAL DISK"
fi

# Without room in the firmware for a boot entry, GRUB stops the install, and by then the disk is
# erased. An entry needs less than 1 KB. With less than 4 KB, make the variables read-only: GRUB
# then only warns, and the PC starts from its copy in EFI/BOOT, which adds the entry later. Then
# the installer must not change other entries either. Firmware that does not say how much is free
# has a total of 0. Do not try it with a write: some firmware frees that space only at a restart.
nvram=true vars=/sys/firmware/efi/efivars
room=$(stat -f -c '%b %a' "$vars" 2>/dev/null) || room="0 0"
if mountpoint -q "$vars" && [ "${room% *}" -gt 0 ] && [ "${room#* }" -lt 4096 ]; then
  nvram=false
  echo "t3os: the firmware has only ${room#* } bytes for a boot entry. GRUB goes only into EFI/BOOT."
  mount -o remount,ro "$vars" || stop NO-BOOT-ENTRY "THE PC CANNOT STORE A BOOT ENTRY" \
    "Its firmware has no room for one." "Open the firmware setup of the PC, load the default settings, and try again."
fi

echo "t3os: installing on $(describe "$target"). Other disks stay as they are."
config=$(sed "s|@DISK@|/dev/$target|; s|update_nvram: true|update_nvram: $nvram|" /autoinstall.yaml)
printf '%s\n' "$config" >/autoinstall.yaml
describe "$target" >/run/t3os/disk || true
draw step 2
