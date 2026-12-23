#!/bin/bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$script_dir/common.sh"

require_non_root_user
load_deploy_env
require_deploy_user_context

repo_root="$(repo_root)"
cd "$repo_root"

echo "Deploying $(git rev-parse --short HEAD) at $(date)"

bash "$script_dir/install_quadlet.sh"
podman build -t "$(build_image_tag)" -f "$repo_root/Dockerfile" "$repo_root"
web_service="$(container_service_name)"
startup_since="$(date '+%Y-%m-%d %H:%M:%S')"
systemctl --user restart "$web_service" || {
    status=$?
    printf 'Web service %s failed to start; startup logs follow:\n' "$web_service" >&2
    journalctl --since "$startup_since" --no-pager \
        "_SYSTEMD_USER_UNIT=$web_service" + "USER_UNIT=$web_service" + \
        "CONTAINER_NAME=$APP_NAME" >&2 || true
    exit "$status"
}
if [ "$IC_BOOTH" != "1" ]; then
    systemd_dir="$(user_systemd_dir)"
    refresh_unit="$APP_NAME-refresh-year-terms"
    render_template "$script_dir/refresh-year-terms.service.in" "$systemd_dir/$refresh_unit.service"
    render_template "$script_dir/refresh-year-terms.timer.in" "$systemd_dir/$refresh_unit.timer"
    systemctl --user daemon-reload
    systemctl --user enable --now "$refresh_unit.timer"
fi

# International Cinema units start after the main container has migrated.
while IFS= read -r unit; do
    [ -n "$unit" ] && systemctl --user restart "$unit.service"
done < <(ic_unit_names)

# Not waited for, because the first start downloads gigabytes of language models and the
# site works without it.
if [ "$LIBRETRANSLATE" = "1" ]; then
    systemctl --user restart --no-block "$APP_NAME-libretranslate.service"
fi

podman image prune -f

echo "Deploy complete"
