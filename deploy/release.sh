#!/usr/bin/env bash
set -euo pipefail

root=/srv/portfolio
source_dir=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
revision=$(git -C "$source_dir" rev-parse --short=12 HEAD)

test -r "$root/.env" || { echo "Supply $root/.env first." >&2; exit 1; }
mkdir -p "$root/releases"
exec 9>"$root/deploy.lock"
flock -n 9 || { echo "Another deployment is in progress." >&2; exit 1; }

release=$(mktemp -d "$root/releases/$revision.XXXXXXXX")
git -C "$source_dir" archive "$revision" pyproject.toml src/portfolio docs/data-model/credit-portfolio.md |
    tar -x -C "$release"
python3 -m venv "$release/.venv"
"$release/.venv/bin/python" -m pip install "$release"
ln -s "$root/.env" "$release/.env"
ln -s "$root/runtime" "$release/runtime"
chmod 755 "$release"

switch_release() {
    local link="$root/.current-$BASHPID"
    ln -s "$1" "$link"
    mv -Tf "$link" "$root/current"
}

healthy() {
    for attempt in {1..20}; do
        if curl --fail --silent --max-time 2 http://127.0.0.1:5000/api/status >/dev/null; then
            return 0
        fi
        sleep 1
    done
    return 1
}

previous=$(readlink "$root/current" || true)
switch_release "$release"
if sudo -n /usr/bin/systemctl restart portfolio.service && healthy; then
    echo "Portfolio deployed: $release"
    exit 0
fi

echo "Portfolio startup check failed. See journalctl -u portfolio.service." >&2
if [[ -n "$previous" ]]; then
    switch_release "$previous"
    sudo -n /usr/bin/systemctl restart portfolio.service
else
    unlink "$root/current"
fi
exit 1
