# Erhai telemetry (SQLite)
A lightweight, read-only telemetry collector for standard Linux power-supply sysfs and OnePlus Erhai QBG. The collector itself is separate from the native UI. Python 3 stdlib only. No network calls, root access, charging writes, power policy changes, or raw journal/command-line recording.

## Install after reviewing
Collector tested with synthetic sysfs and SQLite mock tests. Updating the active installation requires the controlled transition below.
```sh
python3 -m unittest discover -s tests -v
./install.sh
systemctl --user status erhai-telemetry.timer
~/.local/lib/erhai-telemetry/telemetry.py summary --hours 24
```
Timer triggers approximately once per minute while the user session is active (90 s initial delay, 15 s timer coalescing); it does not wake a suspended tablet or run persistent catch-up. No linger is enabled. Manual sample: `systemctl --user start erhai-telemetry.service`. No background process between runs. Run `./uninstall.sh` to stop and remove only this service; retained telemetry can be removed separately if desired.

## What gets recorded
Private files in `~/.local/state/erhai-telemetry/` (0700 directory, 0600 new files). `telemetry.sqlite3` stores `samples(ts REAL PRIMARY KEY, payload TEXT NOT NULL)`; ts is indexed Unix epoch seconds and payload is the unchanged complete JSON telemetry record. Retention is rolling 14 days; older samples are deleted early if database live pages exceed 48 MiB (hard SQLite database cap 64 MiB; rollback journal may temporarily add disk usage during a transaction). The file is compacted automatically on commit. Legacy JSONL files are preserved unchanged for rollback, but no new JSONL samples are appended. They are not counted in SQLite summaries after migration. `last.json` remains the latest-sample compatibility/recovery metadata.
- Battery capacity (%), status, voltage (V), net current (A), net watts, temp (°C), if exposed charge_now/full (mAh).
- USB online, reported USB current/voltage/limits/type if the sysfs driver provides them; null means unavailable.
- Net charge/discharge (estimated mAh/Wh from trapezoidal integration); skipped across boots, battery changes, wall-clock jumps, net power direction or known charger state changes, suspend, or >180 seconds between samples; intervals crossing the selected time range are excluded. These are NOT charger input power or energy; battery values are net flow after device load. Charger online with negative battery current is flagged, but is not automatically a fault (load, bypass, thermal/charge policy can explain it).
- `policy`: strict read-only bypass request from selected numeric config assignments (never sourcing shell config); live, saved, and interpreted configured SoC cap; reach status when a finite cap (1–99%) applies; PPS/fixed PD configured current and voltage parameters (including PPS stall-poll threshold, not live stall count); independent thermal inhibit vote and platform profile if exposed; CPU max-frequency policy vs hardware maximum; cooling device state; UCSI selected bracketed USB type, listed PPS capability, port online and reported limits/charge type; optional cached gauge health and cycle count when exposed. Missing fields remain null or empty lists, not false negatives. Guard status is separately retained in `guard`.
- `policy.net_flow_state` is an observation of **net battery watts** while plugged in, not charger wattage or cause: within ±0.2 W is near-zero; 0.2–2 W is low net charging; below −0.2 W is net discharging; 2 W and above is net charging. A low or near-zero sample may be an intentional cap/bypass or normal taper; no automatic fast-charge diagnosis. Unplugged and unknown are explicit.
- `policy_changes` names discrete fields observed to differ from the previous same-boot sample; UCSI port changes use type/online/charge-type, not fluctuating current readings. Historical rows before this update lack the field. Summary includes `latest_policy` and `policy_change_counts`. CPU policy caps are not proof of thermal throttling; nonzero cooling state is evidence of a requested cooling level, not measured frequency reduction. Listed PD_PPS is not proof of an active PPS negotiation. Actual charger/firmware behavior can differ from configured parameters.
- Kernel wakeup-source cumulative counters and per-source deltas, including intervals spanning suspend when boot ID is unchanged and counters have not reset. Deltas show activity, not causal attribution or per-app energy.
- Aggregate CPU busy % over valid intervals, GPU frequency if exposed, reporting thermal zone temperatures and max battery temperature, suspend counters.
- Bounded kernel-only journal scan (max 200 matching messages per interval, 5s timeout) for PPS/VOOC, charger stalls/feeds/collapse/timeout, suspend entry/exit/inhibitors; store only recognized event labels and selected raw numeric fields. No raw messages. No matching kernel events and journal unavailability are distinct statuses. Visibility depends on normal user permissions; empty results are not evidence of no errors. Numeric fields preserve driver units, not guessed negotiated wattage. Erhai battery metrics use its signed driver convention. Standard Linux drivers may report unsigned magnitude, so direction is inferred only from explicit charging/discharging status; unknown direction remains unavailable. The database latest committed row is authoritative over last.json.

Summary's charge sum is an estimate across retained samples (not lifetime charge throughput). It excludes invalid intervals, and sample coverage is reported. No process data is captured. This is an observer, not a charging controller or diagnostic guarantee. Validate sysfs sign and unit assumptions against a real tablet before trusting totals.

## Migrate from legacy JSONL (no charging changes)
Stop the legacy collector before importing: it did not take the new writer lock. Keep the old installed collector and original JSONLs as a rollback backup.
```sh
systemctl --user stop erhai-telemetry.timer
systemctl --user stop erhai-telemetry.service
# from ~/projects/erhai-battery-manager:
python3 telemetry.py migrate
python3 telemetry.py summary --hours 24
# Verify import count, then install the reviewed collector and restart timer.
```
The import uses one SQLite transaction and timestamp-keyed `INSERT OR IGNORE`; repeat execution will not duplicate existing retained samples. It ignores malformed JSON and out-of-retention rows; source JSONLs are never rewritten. The writer lock prevents simultaneous migration and new collector sampling. The UI may query SQLite directly using read-only SQL, for example:
```sql
SELECT ts, json_extract(payload, '$.battery.temp_c') AS temp_c
FROM samples
WHERE ts >= unixepoch('now','-1 day')
ORDER BY ts;
```
For recovery, stopping the new collector and restoring the old installed script will resume legacy logging. Existing original JSONL and SQLite history are retained separately; do not delete either until reviewed.


### App energy impact (CPU proxy)
The existing one-minute timer reads bounded cgroup-v2 `cpu.stat` counters for at most 64 direct desktop app scopes/services. No additional daemon, process-list scan, command line collection, GPU attribution, wake-on-suspend or extra polling. Only app identifiers and counter deltas are saved locally. A single baseline row lives in the existing SQLite transaction; old samples remain unchanged. Newly started/exited apps, unavailable counters, counter resets, suspend and timing gaps are not extrapolated. CPU seconds are not Wh; the dashboard shows total CPU seconds, seconds from intervals with both endpoints unplugged, and mean utilization relative to one core over observed intervals. Low < 1 CPU-second/min, Medium 1–<6 CPU-seconds/min, High ≥ 6 CPU-seconds/min; these thresholds are heuristic, not physical battery energy. Direct desktop app scope names may differ from user-facing labels. Coverage is partial and excludes GPU/display/other hardware energy.

### Remaining battery time
The Battery tab estimates time left only on battery: use the latest contiguous recent (up to 15 minutes) valid unplugged discharge intervals, with at least three samples and three minutes of covered time; exclude charge transitions, suspend/gaps, stale data and different battery identities. Remaining reported energy or charge is divided by measured average discharge; when absent, reported full capacity × SOC is used with matching Wh or mAh units. The UI rounds to quarter hours and hides the estimate while plugged in. This is a workload-dependent estimate, not a warranty or prediction of idle/suspend runtime.
