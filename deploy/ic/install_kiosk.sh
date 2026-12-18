#!/bin/bash
# Install the booth's desktop launcher and Chrome unit, and render its managed policy.
# Run as the booth's deploy user, from its graphical session (see DEPLOY_IC.md).
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$script_dir/../common.sh"

require_non_root_user
load_deploy_env
require_deploy_user_context

if [ "$IC_BOOTH" != "1" ]; then
    die "IC_BOOTH=1 is not set in .env; this checkout is not a booth"
fi

command -v xdg-user-dir >/dev/null || die "xdg-user-dir is required (install xdg-user-dirs)"
desktop_dir="$(xdg-user-dir DESKTOP)"
if [ -z "$desktop_dir" ] || [ "$desktop_dir" = "$HOME" ]; then
    die "no XDG desktop directory is configured for $DEPLOY_USER"
fi

root="$(repo_root)"
unit_dir="$(user_systemd_dir)"
unit="$APP_NAME-ic-kiosk.service"
launcher="$desktop_dir/$APP_NAME-ic-booth.desktop"
policy="$root/var/ic/chrome-policy.json"

IC_CHROME_FLAGS="${IC_CHROME_FLAGS:-}"
render_template "$script_dir/ic-kiosk.service.in" "$unit_dir/$unit"
sed -i "s|@IC_CHROME_FLAGS@|$(escape_sed_replacement "$IC_CHROME_FLAGS")|g" \
    "$unit_dir/$unit"
render_template "$script_dir/chrome-policy.json.in" "$policy"
render_template "$script_dir/ic-booth.desktop.in" "$launcher"
chmod +x "$launcher"

systemctl --user daemon-reload
# Move existing booths off login autostart and stop any old app-mode window.
systemctl --user disable --now "$unit"

cat <<MSG
Installed $launcher and $unit_dir/$unit

Install or update the Chrome policy as an administrator:
  sudo install -D -m 644 "$policy" /etc/opt/chrome/policies/managed/ic.json

On the booth desktop, right-click the launcher and choose Allow Launching, then
open IC Booth Player.
MSG
