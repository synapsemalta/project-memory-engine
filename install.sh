#!/bin/sh
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
#
# Installs Project Memory Setup on a Mac or a Linux computer. In a terminal:
#
#     curl -fsSL https://github.com/synapsemalta/project-memory-engine/releases/latest/download/install.sh | sh
#
# It fetches the file of the release, compares its fingerprint (SHA-256) with the one below, unpacks it into your applications
# folder (Mac: /Applications, Linux: ~/Applications) and opens Setup. What Setup then does, you decide in its window.
# It asks for no password and deletes nothing of yours: an earlier version stays beside the new one, for Setup's Go back page.
# For another folder, put PROJECT_MEMORY_FOLDER=/the/folder in front of "sh".

set -eu

version=8.3.1
mac_sha256=ec6f960378f32c2db2c6e9d39e95f4f6bd3d4adf5eaff06a27fd2ece98220024
linux_sha256=ecd46657f8e55834b77b3d8439369f4bd2663e26c6a7580e319ca98d9dd4342e
page=https://github.com/synapsemalta/project-memory-engine

say() { printf '%s\n' "$*"; }
stop() { printf '\n%s\n' "$*" >&2; exit 1; }

# A folder of its own beside the place where Setup goes; it is gone when this script ends, however it ends.
workplace() {
  mkdir -p "$folder"
  work=$(mktemp -d "$folder/.project-memory-XXXXXX")
  trap 'rm -rf "$work"' EXIT
  trap 'exit 1' HUP INT TERM
}

# fetch <file> <fingerprint>: only the released file gets through.
fetch() {
  say "Fetching $1 ..."
  curl -fL --progress-bar -o "$work/$1" "$page/releases/download/v$version/$1" ||
    stop "The download did not work, so nothing was installed. Please try again later, or take the file from $page/releases yourself."
  if command -v sha256sum >/dev/null 2>&1; then sum=$(sha256sum "$work/$1"); else sum=$(shasum -a 256 "$work/$1"); fi
  [ "${sum%% *}" = "$2" ] ||
    stop "The file that arrived is not the released one (its fingerprint does not match), so it was deleted and nothing was installed. Please try again. If it happens again, tell us: $page/issues"
}

mac() {
  # Asked of the chip itself: in a terminal that runs under Rosetta, "uname -m" says Intel on every Mac.
  [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ] ||
    stop "Project Memory needs a Mac with Apple silicon (M1 or newer). This Mac has an Intel chip."
  [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ] ||
    stop "Project Memory needs macOS 14 or newer. This Mac has macOS $(sw_vers -productVersion)."
  folder=${PROJECT_MEMORY_FOLDER:-/Applications}
  [ -n "${PROJECT_MEMORY_FOLDER:-}" ] || [ -w /Applications ] || folder=$HOME/Applications
  app="$folder/Project Memory Setup.app"
  there=
  if [ -e "$app" ]; then
    there=$(plutil -extract CFBundleShortVersionString raw -o - "$app/Contents/Info.plist" 2>/dev/null) ||
      stop "There is a damaged \"Project Memory Setup\" in $folder. Please move it to the Trash and try again."
  fi
  if [ "$there" = "$version" ]; then
    say "Project Memory Setup $version is in $folder already."
  else
    ! pgrep -f 'Project Memory Setup[.]app/Contents/MacOS/Project Memory Setup' >/dev/null ||
      stop "Project Memory Setup is open. Please quit it (Command + Q) and try again."
    earlier="$folder/Project Memory Setup $there.app"
    [ -z "$there" ] || [ ! -e "$earlier" ] ||
      stop "Project Memory Setup $there is in $folder twice. Please move \"Project Memory Setup\" to the Trash and try again."
    workplace
    fetch "Project-Memory-$version-Mac.zip" "$mac_sha256"
    ditto -x -k "$work/Project-Memory-$version-Mac.zip" "$work"
    if [ -n "$there" ]; then
      mv "$app" "$earlier"
      say "Your earlier version stays, as \"Project Memory Setup $there\"."
    fi
    mv "$work/Project Memory Setup/Project Memory Setup.app" "$app"
    say "Project Memory Setup $version is in $folder now."
  fi
  open "$app"
}

linux() {
  case $(uname -m) in
    x86_64 | amd64) need=34 ;;
    aarch64 | arm64) need=39 ;;
    *) stop "Project Memory needs a 64-bit Intel, AMD or ARM chip. This computer has $(uname -m)." ;;
  esac
  glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null | cut -d. -f2)
  [ "${glibc:-0}" -ge "$need" ] ||
    stop "Project Memory needs a Linux with glibc 2.$need or newer. This one has $(getconf GNU_LIBC_VERSION 2>/dev/null || echo another C library)."
  folder=${PROJECT_MEMORY_FOLDER:-$HOME/Applications}
  place="$folder/Project-Memory-$version-Linux"
  if [ -x "$place/project-memory-setup" ]; then
    say "Project Memory Setup $version is in $folder already."
  else
    [ ! -e "$place" ] || stop "There is an unfinished copy in $place. Please delete that folder and try again."
    workplace
    fetch "Project-Memory-$version-Linux.tar.gz" "$linux_sha256"
    tar -xzf "$work/Project-Memory-$version-Linux.tar.gz" -C "$work"
    mv "$work/Project-Memory-$version-Linux" "$place"
    say "Project Memory Setup $version is in $folder now."
  fi
  say "This starts it, now and later: \"$place/project-memory-setup\""
  [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] || { say "It needs a desktop, and there is none in this session, so it was not opened."; exit 0; }
  nohup "$place/project-memory-setup" </dev/null >/dev/null 2>&1 &
  sleep 3
  kill -0 $! 2>/dev/null || stop "Setup did not start. The line above, typed into this terminal, shows the reason."
}

main() {
  [ "$(id -u)" != 0 ] || stop "Please run it as yourself, without sudo: Project Memory is set up for one account."
  case $(uname -s) in
    Darwin) mac ;;
    Linux) linux ;;
    *) stop "This line is for Mac and Linux. For Windows there is another one, for PowerShell: $page#get-it" ;;
  esac
  say
  say "Setup is opening. Tick your AI apps in its window, add a project folder and press Install / update."
  say "Then open a new chat in that folder and tell it something worth keeping."
}

main # the last line: a download that breaks off in the middle does nothing
