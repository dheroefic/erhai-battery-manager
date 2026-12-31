#!/bin/bash
# Stage only after the B9 integration is reviewed; never create a validation marker.
set -euo pipefail
base=/sys/module/erhai_otg_glink/parameters
legacy=/usr/local/libexec/erhai-b9-migration/bypass-pre-v2.sh
helper=/usr/lib/erhai-battery-manager/charge_policy_v2.py
version=$(cat "$base/charge_policy_version" 2>/dev/null || true)
if [[ $version != 2 && $version != 3 ]]; then
    exec "$legacy" "$@"
fi
case ${1:-status} in
    --boot-allowed) exit 1 ;; # No userspace holder; kernel owns policy and floor.
    on|off|toggle) exec "$helper" bypass "$1" ;;
    status)
        case $(cat "$base/manual_bypass") in Y) echo bypass=on;; N) echo bypass=off;; *) echo bypass=unknown;; esac
        printf 'manual_vote=%s\n' "$(cat "$base/manual_bypass_active")"
        printf 'max_soc=%s\n' "$(cat "$base/max_soc")"
        printf 'pps_stall_polls=%s\n' "$(cat /sys/module/erhai_pps/parameters/pps_stall_polls)"
        ;;
    limit) [[ $# == 1 ]] && cat "$base/max_soc" || { echo 'Use Battery Manager for persisted charging limits.' >&2; exit 1; };;
    apply|run) echo 'Kernel policy plus the existing settings service owns charging.' >&2; exit 1;;
    *) exit 2;;
esac
