#!/usr/bin/env bash
# Install arduino-cli and the ESP32 board package (Linux and macOS).
#
#   tools/install_toolchain.sh
#
# arduino-cli goes to ~/.local/bin. The ESP32 package is large (about 1 GB of
# compilers): run this once, in one terminal. Two installs running at the same
# time slow each other down and can leave a broken install.
set -euo pipefail

BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
CLI="$BIN_DIR/arduino-cli"
ESP32_INDEX="https://espressif.github.io/arduino-esp32/package_esp32_index.json"

if command -v arduino-cli >/dev/null 2>&1; then
  CLI="$(command -v arduino-cli)"
  echo "arduino-cli already installed: $CLI"
elif [ -x "$CLI" ]; then
  echo "arduino-cli already installed: $CLI"
else
  case "$(uname -s)-$(uname -m)" in
    Linux-x86_64)          ARCHIVE=arduino-cli_latest_Linux_64bit.tar.gz ;;
    Linux-aarch64)         ARCHIVE=arduino-cli_latest_Linux_ARM64.tar.gz ;;
    Linux-armv7l)          ARCHIVE=arduino-cli_latest_Linux_ARMv7.tar.gz ;;
    Darwin-x86_64)         ARCHIVE=arduino-cli_latest_macOS_64bit.tar.gz ;;
    Darwin-arm64)          ARCHIVE=arduino-cli_latest_macOS_ARM64.tar.gz ;;
    *) echo "Unsupported system $(uname -s)-$(uname -m)."
       echo "Install arduino-cli by hand: https://arduino.github.io/arduino-cli/latest/installation/"
       exit 1 ;;
  esac
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  echo "Downloading $ARCHIVE ..."
  curl -fsSL -o "$TMP/cli.tar.gz" "https://downloads.arduino.cc/arduino-cli/$ARCHIVE"
  tar -xzf "$TMP/cli.tar.gz" -C "$TMP" arduino-cli
  mkdir -p "$BIN_DIR"
  install -m 755 "$TMP/arduino-cli" "$CLI"
  echo "Installed $CLI"
  case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "Note: $BIN_DIR is not on your PATH." ;; esac
fi

"$CLI" version

if "$CLI" core list 2>/dev/null | grep -q '^esp32:esp32 '; then
  echo "ESP32 board package already installed."
  exit 0
fi

"$CLI" config init >/dev/null 2>&1 || true      # fails if there is a config already: keep that one
if ! "$CLI" config get board_manager.additional_urls 2>/dev/null | grep -q espressif; then
  "$CLI" config add board_manager.additional_urls "$ESP32_INDEX"
fi
"$CLI" config set network.connection_timeout 600s
"$CLI" core update-index
echo "Installing the ESP32 board package. This can take 10+ minutes; leave it running."
"$CLI" core install esp32:esp32
"$CLI" core list
