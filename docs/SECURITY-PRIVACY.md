# Security & Privacy

Everything Time Manager knows stays on your machine. This document is the
single place that says exactly what the app stores, what it sends (nothing),
where its security boundaries are, and how to verify all of it yourself.

Status: **v1.0.0**. Companion reading: `docs/LIMITATIONS.md` (honest
trade-offs) and `docs/PHASE7.md` (anti-bypass threat model).

---

## 1. Privacy: what is stored, and where

| Data | Stored in | Contents |
| --- | --- | --- |
| Rules | `%APPDATA%\TimeManager\timemanager.db` → `rules` | the names/exes/domains **you typed** |
| Usage | `usage_sessions`, `daily_usage` | seconds per rule per local day; session start/end |
| Enforcement history | `enforcement_log` | what the agent closed/blocked/declined and why |
| Security audit | `agent_audit` | starts/stops, tamper findings, watchdog changes |
| Clock events | `clock_log` | sleep/suspend and clock-skew notes |
| Settings | `config.json` + `settings` table | your preferences |
| Pairing token | `agent_token` | 32 random bytes hex; local IPC authentication only |
| Usage floor | `timemanager.floor.json` (next to the DB) | per-day high-water marks for STRICT rules |
| Backups | `%APPDATA%\TimeManager\backups\` | DB copies, pruned to the last 7 |
| Agent log (packaged builds) | `%APPDATA%\TimeManager\logs\agent.log` | 3 × 1 MB rotating diagnostics |

**Never stored, anywhere:** full URLs, page contents, browsing history,
keystrokes, screenshots, window contents, file contents, personal data of any
kind. Website tracking sees **domains only** (`youtube.com`), never paths,
queries or titles (app window titles are read for nothing by default; debug
title logging does not exist — the design never needed it).

## 2. Privacy: what leaves the machine

No usage data leaves the machine. There is no cloud, no account, no telemetry
and no crash reporting. The desktop app does make a few network requests, and
they are listed here in full so you can check them:

| Request | When | To | What it sends |
| --- | --- | --- | --- |
| Update check | About 2.5 s after the app opens, then every six hours | `https://github.com/yosef-qode/time-manager/releases/download/latest/version.json` | Standard HTTP headers, with the User-Agent `TimeManager-Updater`. Nothing about you or your rules. GitHub sees your IP address, as with any download. The new build is downloaded only when you press Download. |
| Site icon | For a website rule that has no browser icon, when the dashboard shows it | `https://<the rule's own site>/favicon.ico` | A plain request for the icon, with the User-Agent `TimeManager/1.7 (favicon; local only)`. That site sees the request. No other site is contacted, and no list of your sites is sent anywhere. |
| Game live API | While a game detector (League, TFT) runs. On by default; the setting `game_live_api_enabled` turns it off | `https://127.0.0.1:2999` | Loopback only, read-only: Riot's own Live Client API on this machine. |
| Browser link | While the agent runs | `ws://127.0.0.1:<port>` | Loopback only. Only the browser extension may connect (see section 3). |

- The browser extension connects **only** to the loopback link with your token,
  and makes no other request of any kind. Its content script runs on pages but
  makes no network request (see below).
- You can verify this rather than trust it:
  - the source is the spec: the code that opens a connection is in
    `app/core/update.py` (update check and download), `app/ui/qt/icons.py` (site
    icons), `app/core/detection/games/signals.py` (the loopback Live Client
    probe), and the WebSocket server in `app/ipc/`. `app/core/handover.py` only
    checks whether something already listens on loopback;
  - firewall the agent completely and everything keeps working, except the
    update check and the site icons, which simply stay as they are (offline-first
    is a design requirement, not a slogan);
  - the extension's requested permissions are minimal (`tabs`, `storage`,
    `alarms`, `favicon`) — inspect `browser-extension/manifest.json`. `favicon`
    lets it read the icon Chrome already caches for the current page (from the
    extension's own origin) so the app can draw the site's real icon; it grants
    no access to any site and adds no network path;
  - Wireshark/netstat will show the agent holding a loopback listener, and
    outbound connections only for the update check and the site icons.

### What the content script reads

The content script (`browser-extension/content/block-overlay.js`) runs on every
`http` and `https` page at document start, so that it can stop a blocked page
before the page's own scripts run. On each page load it reads the page's host
name (`location.hostname`, lowercased, without a leading `www.`) and nothing
else: not the full URL, not the path, not the title or the page content. It
asks the extension's background worker whether that host is blocked, and the
worker asks the local agent. If the answer is yes, the script stops the load
and draws the block screen inside a closed shadow root. It also accepts pushed
block decisions from the worker. It makes no network request of its own.

The background worker reports the active tab's host name to the agent as well.
The protocol carries that host name only, never the full URL.

**Deleting your data:** quit the agent and delete `%APPDATA%\TimeManager`
(that is every table above, the token, the floor, backups and logs).
Uninstalling the app deliberately preserves that folder — documented, not
hidden.

## 3. Security boundaries

| Boundary | Enforcement |
| --- | --- |
| Extension → agent | WebSocket on `127.0.0.1` only, and only from a browser extension: the handshake's `Origin` must be `chrome-extension://…`, and a web page or a non-browser program is refused with close code 1008 before it can send HELLO. First message must authenticate with the per-machine token (constant-time compare); strict per-field schema validation; exactly five inbound message types; per-connection rate limiting; agent-side timestamps (browser timestamps are never trusted for accounting); a malformed or hostile message can fail the connection, never the agent. No inbound message can execute anything — the protocol has no such verb. |
| Other local processes | The token lives in the user profile (`agent_token`, 0600-equivalent); anything running *as you* could read it — that is the documented ceiling of user-level software (see §4). Rotate it from Settings if a local tool ever read it. |
| Agent → OS | Process control is constrained twice: `KillPolicy` refuses protected system processes, the agent's own PID/image, and PIDs ≤ 4; the OS-facing `ProcessController` independently re-refuses the same. Closing is graceful-first (WM_CLOSE), forced only after a timeout, only for a rule's listed exes. |
| Detector plugins | Third-party detector code runs inside a supervised host: 300 ms probe budget, failures counted, quarantine after repeated failures — a crashing, hanging or lying plugin degrades to "unknown → wait", it can never cause a kill or crash the agent. |
| Self | The agent is transparent by design: everything it does lands in `enforcement_log`/`agent_audit` and is visible in the dashboard, `--status` and `--security`. There is no hidden persistence, no self-defense against Task Manager, no driver, no service. |

### Update trust model: what is verified, and what is not

The app checks for a newer build and can download and stage it (section 2).
Today the checks are these:

- The downloaded zip must match the SHA-256 and the size in `version.json`.
  A mismatch is refused before anything is unpacked. This catches a damaged or
  truncated download, and a file that does not match its feed.
- The archive's paths are checked for traversal before extraction.
- Both `version.json` and the zip come from the same GitHub release, `latest`,
  which every build published from `main` overwrites.

What this does **not** protect against: whoever can write to that release can
replace the zip and its hash together, and the app would stage and offer the
replacement. A compromised GitHub account, a token with release permission, or
a change to the workflow would each be enough. There is no signature, so the app
cannot tell the publisher's build from a substitute. The Windows build is not
code-signed either, so SmartScreen warns on every install.

What limits the risk today: only the `publish` job of the Windows build workflow
can write to releases, and it runs only after the build and the tests pass, for a
push to `main` or a manual run that asks to publish. Every action the workflows
use is pinned to a commit SHA. A detached signature over `version.json`, with the
public key built into the app, is the planned fix. It is not done. Until then, the
trust in an update is the trust in who can write to the repository's releases.

## 4. Anti-bypass: what is protected, and the honest ceiling

Phase 7 (`docs/PHASE7.md` has the full threat-model table) closes the basic
vectors: a killed agent is reported at the next start (`UNEXPECTED_STOP`),
STRICT usage survives database tampering (floors live outside the DB), STRICT
rules re-arm their autostart entry, the extension going silent while a STRICT
website rule is armed raises a visible alert, clock rollbacks at startup are
detected against the last-seen time, and an opt-in watchdog task revives a
killed agent within about a minute.

**The ceiling, stated plainly:** this is a self-control tool, not parental-
control malware. An administrator can always win eventually — kill the agent,
delete the watchdog task, delete the profile folder, and never start it again.
Every one of those steps is *visible* (audit trail, Task Scheduler, the
folder), and the design goal is that bypassing costs more friction than it
saves, not that it is impossible. What the project will never do: kernel
drivers, rootkit/stealth techniques, credential theft, AV interference,
hidden remote control.

## 5. Data flows (the complete list)

1. **App monitoring:** psutil enumerates process names; the foreground exe is
   read via Win32. Matched against your rules; counted in seconds.
2. **Website monitoring:** the extension reports the *active tab's* domain +
   focus state, only while you enable it, only to your local agent.
3. **Game detection (League/VALORANT/R.E.P.O./TFT):** process table; optional
   local evidence — Riot's Live Client API on `127.0.0.1:2999` (loopback,
   read-only) and log-file freshness under your own user profile.
4. **Enforcement:** close/block/wait decisions → local actions + audit rows.

Every flow stays on this machine except two, listed in section 2: the update
check, and the site icon for a website rule.

## 6. Reporting problems

This is a personal open project: file an issue with the version
(`TimeManager.exe --version`) and, for enforcement bugs, the relevant rows
from `--security` and the dashboard's *Recent enforcement* panel — they are
designed to be complete enough to explain any action after the fact. Please
do not paste your `agent_token` anywhere; rotate it instead.
