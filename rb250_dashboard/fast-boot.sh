#!/bin/bash
# Faster boot for the RB250 dashboard (Pi Zero 2 W). Safe + reversible:
# keeps Wi-Fi, SSH and the login console. Run once, then:  sudo reboot
set -e
BOOT=/boot/firmware; [ -d "$BOOT" ] || BOOT=/boot
CFG="$BOOT/config.txt"; CMD="$BOOT/cmdline.txt"

echo ">> Boot time before:"; systemd-analyze 2>/dev/null || true

echo ">> Turning off services the bike doesn't need..."
# cloud-init only matters on the very first boot after flashing
[ -d /etc/cloud ] && sudo touch /etc/cloud/cloud-init.disabled
for u in NetworkManager-wait-online.service systemd-networkd-wait-online.service \
         ModemManager.service triggerhappy.service cups.service cups-browsed.service \
         apt-daily.timer apt-daily-upgrade.timer man-db.timer e2scrub_reap.service \
         rpi-eeprom-update.service hciuart.service bluetooth.service; do
  sudo systemctl disable --now "$u" 2>/dev/null || true
done

echo ">> Firmware: no rainbow square, no boot delay, faster CPU during boot..."
[ -f "$CFG.bak" ] || sudo cp "$CFG" "$CFG.bak"
tail -n 20 "$CFG" | grep -E '^\[' | tail -1 | grep -q '^\[all\]' || echo "[all]" | sudo tee -a "$CFG" >/dev/null
for line in disable_splash=1 boot_delay=0 initial_turbo=30; do
  key="${line%%=*}"
  grep -q "^$key=" "$CFG" && sudo sed -i "s/^$key=.*/$line/" "$CFG" || echo "$line" | sudo tee -a "$CFG" >/dev/null
done

echo ">> Kernel: quiet boot, no Raspberry Pi logos..."
[ -f "$CMD.bak" ] || sudo cp "$CMD" "$CMD.bak"
for p in quiet loglevel=3 logo.nologo; do
  grep -qw -- "$p" "$CMD" || sudo sed -i "1 s/\$/ $p/" "$CMD"
done

echo ""
echo ">> Done. Reboot to apply:  sudo reboot"
echo ">> Afterwards check:  systemd-analyze   (and systemd-analyze blame)"
echo ">> Undo kernel changes: sudo cp $CMD.bak $CMD"
