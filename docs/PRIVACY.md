# Privacy Statement

ESP32 Multi Flash Manager does not collect, transmit, or store any
telemetry, analytics, crash reports, or usage data about you or your
device **unless you explicitly opt in** (Settings → Privacy → "Share
anonymous usage & crash data"). This setting is **off by default**.

## What stays local, always

Everything the app writes in its normal operation — project files, the
four rotating log files, the optional structured `events.jsonl` log,
history CSV files you export, the crash-recovery autosave slot, saved
Firmware Profiles — stays on disk, locally, under your control, and is
never sent anywhere by this app. The app's own network activity is the
update check, which packaged builds run on startup (turn it off under
Settings → General) and you can run with Tools → Check for Updates....
It contacts GitHub's public releases API to compare version numbers, and
downloads a release file only when you choose to update. GitHub sees an
ordinary web request (including your IP address); nothing about your
project or your devices is sent.

## What the opt-in telemetry setting does

When you turn on Settings → Privacy → "Share anonymous usage & crash
data", the app begins recording a small, fixed set of coarse events
locally to `telemetry_events.jsonl` in the app's per-user data folder:
`%APPDATA%\ESP32MultiFlashManager\` on Windows,
`~/Library/Application Support/ESP32MultiFlashManager/` on macOS, or
`~/.local/share/ESP32MultiFlashManager/` on Linux (or under
`$XDG_DATA_HOME` if that is set). The easiest way
there is Settings → Privacy → "Show Local Telemetry Folder" (it is
deliberately a separate folder from `logs`, so the file isn't swept up
when you attach logs to a bug report). Each recorded
event contains:

- a random, per-install client ID generated the first time telemetry is
  enabled (not derived from your name, hostname, MAC address, or
  anything else identifying)
- one of a fixed, reviewed set of event names — e.g. "the app started",
  "a flash batch finished," "a provisioning batch finished" (a
  single-device provisioning run counts as a batch of one), "a project
  was opened/saved," "an unhandled exception occurred"
- a small set of event-specific counters or booleans (for example, a
  device count and a success/failure count for a finished batch)
- a UTC timestamp

**Recorded events never include:** device serial numbers, COM port
names, firmware file names or paths, project file names or paths,
firmware/eFuse contents, or any other value that could identify a
specific person, device, or the content being flashed.

## What this build does *not* do with that data

Telemetry events are written **locally only**.
Nothing is transmitted over the network by this build, even with the
setting turned on — there is no telemetry collection backend configured
or contacted. This is a deliberate, disclosed limitation: shipping a
real collection endpoint is a separate decision (choosing/standing up
infrastructure, a retention policy, and a corresponding update to this
document describing exactly where data goes) that is intentionally out
of scope for now. See `ROADMAP.md` for that future work. The
single function (`app.utilities.telemetry.record_event`) that a future
release would extend to also transmit these events is documented in
that module's docstring.

## Managing telemetry data

- **Turn it off:** Settings → Privacy → uncheck "Share anonymous usage &
  crash data". No further events are recorded after this.
- **Delete what's been recorded:** Settings → Privacy → "Clear Local
  Telemetry Data" deletes `telemetry_events.jsonl` immediately.
- **Inspect what's been recorded:** the file is plain, human-readable
  JSON Lines — open it in any text editor. It sits in the app-data
  folder described above; use "Show Local Telemetry Folder" to open it.

## Diagnostics bundle export

Help → "Export Diagnostics Bundle..." (or Settings → Diagnostics) lets
you manually save a `.zip` containing your current log files plus
app/OS/Python/esptool version information, for attaching to a bug
report. This is a manual, explicit, one-shot export you trigger and save
wherever you choose — it is unrelated to the telemetry setting above,
never runs on its own, and nothing is uploaded anywhere by this app.
