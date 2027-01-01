#!/bin/sh
# Draws the installer's screen, so nobody has to read its log. It has its own virtual
# terminal. The log stays on the first one (Alt+F1).
#
#   screen.sh step N                        1 disks, 2 Ubuntu, 3 t3os, 4 restart
#   screen.sh stop CODE TITLE TEXT [DO]...  yellow: nothing broke, the user has to act
#   screen.sh failed                        red: the error-commands of autoinstall.yaml
#   screen.sh detail                        prints what step 2 does right now
#
# A code never changes its meaning. People send a photo of it to their agent.
# TERMINAL, STATE, LOG, MOUNTS and CASPER are for tests.
set -u
here=$(dirname "$0")
tty=${TERMINAL:-/dev/tty8}
# A network install (PXE) has url= on the kernel line: no USB drive to leave in or take out.
netboot=$(grep -Eqs '(^|[[:space:]])url=' "${CMDLINE:-/proc/cmdline}" && echo 1 || true)
# A network install tells the computer that it came from how far it is: the step and a few
# words, nothing else. That computer is in url= on the kernel line. It never waits for an answer.
server=$(tr ' ' '\n' <"${CMDLINE:-/proc/cmdline}" 2>/dev/null | sed -n 's|^url=\(http://[^/]*\)/.*|\1|p' | head -n 1)
report() { # <1-4, choose, stop or failed> <words>
  [ -n "$server" ] || return 0
  words=$(printf '%s' "$2" | tr -d '\000-\037' | cut -c1-200)
  if command -v curl >/dev/null 2>&1; then
    (printf '%s' "$words" | curl -fsS -m 3 -o /dev/null --data-binary @- "$server/t3os-progress?step=$1" >/dev/null 2>&1 &)
  elif command -v wget >/dev/null 2>&1; then
    (wget -q -T 3 -O /dev/null --post-data="$words" "$server/t3os-progress?step=$1" >/dev/null 2>&1 &)
  fi
}
run=${STATE:-/run/t3os}
mkdir -p "$run"
esc=$(printf '\033')
off="${esc}[0m" bold="${esc}[1m" gray="${esc}[90m" green="${esc}[92m" pink="${esc}[95m"
yellow_bar="${esc}[30;43m" red_bar="${esc}[97;41m" pink_bar="${esc}[97;45m"

release=$("$here/root/usr/local/lib/t3os/release" "$here/history.jsonl" 2>/dev/null)
# Only ASCII, so that a byte is a column when `step` cuts a long name.
disk=$(cat "$run/disk" 2>/dev/null | LC_ALL=C tr -cd ' -~')
at=$(cat "$run/step" 2>/dev/null || echo 1)

bar() { printf '%s\n' "$1$(printf '%-76s' "")$off" "$1$(printf '  %-74s' "$2")$off" "$1$(printf '%-76s' "")$off" ''; }
text() { printf '%s\n' "$1" | fold -s -w 72 | sed 's/^/  /'; }
show() { # clears the screen and draws stdin on it
  { printf '%s\n' "${esc}[H${esc}[2J${esc}[?25l" "  ${pink}${bold}t3os$off  ${gray}$release$off" ''; cat; } >"$tty" 2>/dev/null
  # Without a screen there is nothing to switch, for example with a serial console only.
  [ "$tty" != /dev/tty8 ] || chvt 8 2>/dev/null || true
}
callout() { # <bar color> <code> <title> <text> [<what to do>]...
  color=$1 code=$2 title=$3 what=$4
  shift 4
  if [ "$color" = "$red_bar" ]; then report failed "$code: $what"; else report stop "$code: $what"; fi
  : >"$run/stopped" # ends the clock, and `failed` keeps this screen
  {
    bar "$color" "$title"
    text "$what"
    if [ "$at" -lt 2 ]; then
      printf '\n  %s\n' "${green}Nothing was erased. The disks are as they were.$off"
    else
      echo
      text "The install had started to erase ${disk:-the disk}. Treat its old data as gone. Other disks were not touched."
    fi
    if [ $# -gt 0 ]; then
      printf '\n  %s\n' "${bold}What to do$off"
      n=0
      for line; do
        # Steps get a number. "If" lines are a choice.
        case $line in "If "*) mark="-  " ;; *) n=$((n + 1)) mark="$n. " ;; esac
        printf '%s\n' "$line" | fold -s -w 68 | sed "1s/^/  $mark/; 2,\$s/^/     /"
      done
    fi
    [ "$color" = "$red_bar" ] || printf '\n  %s\n' "Not clear? Take a photo of this screen and give it to your agent."
    printf '\n  %s\n' \
      "${gray}Code $code. The log is on Alt+F1, and Alt+F8 comes back here.$off"
  } | show
}
# Ubuntu's installer says nothing during its long copy, so look at what it does. It unpacks
# these files with one rsync. Their full size is not written anywhere. It is about twice as
# much, measured with 0.0.2.
detail() {
  if grep -q ' /target ' "${MOUNTS:-/proc/mounts}" && pgrep -x rsync >/dev/null; then
    : >"$run/copied"
    layers=${CASPER:-/cdrom/casper}/ubuntu-server-minimal
    ls -ln "$layers.squashfs" "$layers.ubuntu-server.squashfs" "$layers.ubuntu-server.t3os.squashfs" 2>/dev/null |
      awk -v kib="$(df -Pk /target | awk 'NR == 2 { print $3 }')" '{ all += $5 * 2 }
        END { now = kib * 1024; if (all < now) all = now
          printf "Copying files: %.1f of about %.1f GB\n", now / 1e9, all / 1e9 }'
  elif [ -e "$run/copied" ]; then
    echo "Setting up the kernel and boot loader"
  else
    echo "Preparing the disk"
  fi
}

# Lets the user pick the disk with the keyboard of the PC. $1 has one line for each disk:
# <name> TAB <1 if it has data> TAB <what to show>. Prints the name, with " erase" when the disk
# has data and the user typed ERASE. Prints nothing and fails when they stop or there is no
# keyboard. KEYS is for tests.
choose() {
  list=$1
  exec 3<"${KEYS:-$tty}" || return 1
  count=$(printf '%s\n' "$list" | wc -l | tr -d ' ')
  row=$(printf '%s\n' "$list" | awk -F '\t' '$2 == 0 { print NR; exit }')
  row=${row:-1}
  saved=$(stty -g <&3 2>/dev/null) || saved=
  : >"$run/choosing"
  report choose "waits for you to choose the disk on its screen"
  trap 'rm -f "$run/choosing"; [ -z "$saved" ] || stty "$saved" <&3 2>/dev/null' EXIT
  # One key as hex bytes, such as 0a for Enter. Empty at the end of the input. On a real
  # terminal, <min> <tenths> make the bytes after Esc wait only a moment.
  key() { stty -icanon -echo min "$1" time "$2" <&3 2>/dev/null; dd bs=1 count=1 <&3 2>/dev/null | od -An -tx1 | tr -d ' \n'; }
  others=$(printf '%s\n' "$list" | awk -F '\t' '$2 == 1' | wc -l | tr -d ' ')
  while :; do
    {
      bar "$pink_bar" "CHOOSE THE DISK FOR T3OS"
      text "t3os erases the disk that you choose. It does not change the other disks."
      echo
      printf '%s\n' "$list" | awk -F '\t' -v row="$row" -v on="$pink_bar" -v off="$off" '{
        line = sprintf("%d  %s", NR, substr($3, 1, 70))
        if (NR == row) printf "%s> %-74s%s\n", on, line, off; else printf "  %s\n", line }'
      echo
      [ "$others" = 0 ] || text "Afterwards the PC starts t3os first. The boot menu of the PC (often F8, F11 or F12) still starts the other systems."
      if [ -n "$netboot" ]; then
        text "If t3os just finished installing: start the PC from its disk (its boot menu), not from the network."
      else
        text "If t3os just finished installing: remove the USB drive, and press Ctrl+Alt+Del."
      fi
      echo
      text "Up, Down or a number picks a disk. Enter chooses it. Q stops, and nothing is erased."
    } | show
    k=$(key 1 0)
    case $k in
    "" | 71 | 51) return 1 ;; # no keyboard, q, Q
    1b) [ "$(key 0 1)" != 5b ] || case $(key 0 1) in 41) row=$((row - 1)) ;; 42) row=$((row + 1)) ;; esac ;;
    6b) row=$((row - 1)) ;; # k
    6a) row=$((row + 1)) ;; # j
    3[1-9]) [ "${k#3}" -gt "$count" ] || row=${k#3} ;;
    0a | 0d)
      line=$(printf '%s\n' "$list" | sed -n "${row}p")
      disk=${line%%"	"*} rest=${line#*"	"}
      data=${rest%%"	"*} what=${rest#*"	"}
      if [ "$data" = 1 ]; then
        {
          bar "$red_bar" "THIS ERASES A DISK WITH DATA"
          text "$what"
          echo
          text "Everything on this disk is deleted, and t3os cannot bring it back. Type ERASE in capital letters and press Enter. Press Enter alone to go back."
          printf '\n  > '
        } | show
        stty icanon echo <&3 2>/dev/null || true
        printf '%s' "${esc}[?25h" >>"$tty" 2>/dev/null || true
        IFS= read -r answer <&3 || return 1
        [ "$answer" != ERASE ] || { echo "$disk erase"; return 0; }
      else
        {
          bar "$pink_bar" "INSTALL T3OS ON THIS DISK?"
          text "$what"
          echo
          text "Press Enter to start. Any other key goes back."
        } | show
        case $(key 1 0) in
        "") return 1 ;;
        0a | 0d) echo "$disk"; return 0 ;;
        esac
      fi
      ;;
    esac
    [ "$row" -ge 1 ] || row=$count
    [ "$row" -le "$count" ] || row=1
  done
}

case ${1:-} in
detail) detail ;;
choose) choose "$2" || exit 1 ;;
step)
  echo "$2" >"$run/step"
  case $2 in
  1) report 1 "Check the disks" ;;
  2) report 2 "Install t3os${disk:+ on $disk}" ;;
  3) report 3 "Set up t3os" ;;
  4) report 4 "Installed, it restarts now" ;;
  esac
  i=0
  {
    [ "$2" = 4 ] && bar "$pink_bar" "INSTALLED. IT RESTARTS NOW" || bar "$pink_bar" "INSTALLING"
    for name in "Check the disks" "Install t3os${disk:+ on $disk}" "Set up t3os" "Restart"; do
      i=$((i + 1))
      # A line of more than 80 columns moves the line for `detail`.
      [ ${#name} -le 70 ] || name="$(printf '%.67s' "$name")..."
      if [ $i -lt "$2" ]; then
        printf '  %s\n' "${gray}[done]  $name$off"
      elif [ $i = "$2" ]; then
        printf '  %s\n' "${bold}[ >> ]  $name$off"
        [ $i != 2 ] || echo # for `detail`, on line 10
      else
        printf '  %s\n' "[    ]  $name"
      fi
    done
    echo
    if [ "$2" = 4 ]; then
      if [ -n "$netboot" ]; then
        text "The PC restarts from its disk. Then it downloads your tools. This usually takes 5 to 15 minutes, longer on a slow network. The screen shows each step."
      else
        text "Remove the USB drive when this screen goes black, not before. Then the PC downloads your tools. This usually takes 5 to 15 minutes, longer on a slow network. The screen shows each step."
      fi
    else
      if [ -n "$netboot" ]; then
        text "This takes about 5 minutes. Leave the network cable in, and do not turn the PC off."
      else
        text "This takes about 5 minutes. Leave the USB drive in, and do not turn the PC off."
      fi
    fi
    printf '\n  %s\n' "${gray}The log is on Alt+F1, and Alt+F8 comes back here.$off"
  } | show
  # A clock that moves says that the installer is not stuck. It ends with the restart or a stop.
  [ "$2" = 1 ] && [ "$tty" = /dev/tty8 ] || exit 0
  start=$(cut -d. -f1 /proc/uptime)
  (
    sent='' last=0
    while [ ! -e "$run/stopped" ] && [ "$(cat "$run/step")" != 4 ]; do
      now=$(($(cut -d. -f1 /proc/uptime) - start))
      [ -e "$run/choosing" ] ||
        printf '%s' "${esc}[5;60H$pink_bar$(printf '%3d min %2d s' $((now / 60)) $((now % 60)))$off" >"$tty"
      if [ "$(cat "$run/step")" = 2 ] && [ $((now % 2)) = 0 ]; then
        text=$(detail)
        [ "$(cat "$run/step")" != 2 ] || [ -e "$run/stopped" ] ||
          printf '%s' "${esc}[10;11H$gray$(printf '%-60s' "$text")$off" >"$tty"
        # at most every 10 seconds, to the computer it came from
        if [ "$text" != "$sent" ] && [ $((now - last)) -ge 10 ]; then
          report 2 "$text"
          sent=$text last=$now
        fi
      fi
      sleep 1
    done
  ) >/dev/null 2>&1 &
  ;;
stop)
  shift
  callout "$yellow_bar" "$@"
  ;;
failed)
  [ ! -e "$run/stopped" ] || exit 0
  # The last line that says what is wrong, from our scripts and from the installer.
  # An error in the installer itself is only in its events: "subiquity/Install/install: <error>".
  # Indented events are the steps inside, and most of them only say what they do.
  # shellcheck disable=SC2046 # one -t for each part of the installer
  reason=$({ [ -n "${LOG:-}" ] && cat "$LOG" || journalctl -b -o cat $(journalctl -b -F SYSLOG_IDENTIFIER |
    sed -nE 's/^((subiquity_echo|subiquity_event|subiquity_log|curtin_log)\..*)/-t \1/p'); } 2>/dev/null |
    sed -E '/^ +subiquity\//d; s|^subiquity/[^ ]*||' |
    grep -vE "^ *(\+|start:|finish:|running |raise |Command: |Exit code|Reason: |Stdout: |mdadm: |An error occurred)" |
    grep -vE "returned non-zero|Command execution failure|Unexpected error while running|Stderr: *('')?$|^ *Traceback|before retry|dmesg\(1\)" |
    grep -iE 'error|fail|cannot|can.t|unable|not |no such|no space|denied|missing|invalid' | tail -n 1 |
    sed -E 's/^ *(Stderr: *)?//' | tr -d '\033' | cut -c1-300)
  case $at in
  1) code=CHECK-FAILED part="while it checked the disks" ;;
  2) code=UBUNTU-FAILED part="while it installed Ubuntu" ;;
  *) code=T3OS-FAILED part="while it added t3os" ;;
  esac
  callout "$red_bar" "$code" "THE INSTALL FAILED" "The installer broke $part. The last error was:

${reason:-No error text. The log has the details.}" \
    "Press Ctrl+Alt+Del to restart, and try once more." \
    "Does it stop here again? Give a photo of this screen to your agent, or open an issue: github.com/pingdotgg/t3os/issues"
  ;;
*)
  echo "usage: screen.sh step N | stop CODE TITLE TEXT [DO]... | failed | choose LIST" >&2
  exit 2
  ;;
esac
exit 0
