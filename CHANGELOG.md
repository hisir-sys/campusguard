# Retra Desktop — Update Notes

## Fight model updated: Stella4 XS v3

- The fight model is now **Stella4 XS v3** (int8, about 4 MB, CPU only). It looks at 8 frames 0.4 s apart, about 2.9 seconds of video, instead of 4. On the school's two test clips the fight clip peaks at 1.00 and the calm clip never goes above 0.19.
- The v2 files were removed. A saved setting that points at v2 switches to v3 automatically. Alert rules and thresholds are unchanged.
- Only the int8 file could be used: the float32 `.onnx` came without its weights data file, so it is not included.

## New name: Retra

- CampusGuard is now **Retra** everywhere you see it: the app, installer, shortcuts, start-up entry, window titles, alerts, reports and documentation. The installer is `Retra-Setup.exe`.
- Nothing is lost on update: settings, incidents, footage, saved camera passwords and sign-in stay where they were. The update replaces the old shortcuts and the old start-up entry automatically.
- The release also keeps a `CampusGuard-Setup.exe` copy so copies installed before the rename can still update themselves.

## Fewer false alarms in a rush or mass movement

- The app now notices when most people in view are running or moving fast in the same direction (break, dismissal, a corridor emptying). While that is happening, a fight alert needs stronger proof: one check must reach 92%, or three checks of 80% or more within the usual 9 seconds. Normal rules apply again about 3 seconds after the crowd settles.
- A real fight with bystanders around is not affected, because people standing or shuffling are not counted as a rush.
- `detection_diagnostics.csv` has two new columns, `crowd` (rush, flow or blank) and `people_fast_pct`, so you can see when this guard was active.

## New fight model: Stella4 XS v2 (replaces all earlier models)

- The app now uses one fight model, **Stella4 XS v2**: your own X3D-XS network (about 3 million parameters), trained on 5,030 clips. It runs on the CPU through ONNX Runtime, about 58 ms per check on a test machine, and needs no GPU.
- The earlier models (Spontim 1.0 MC3-18, the R(2+1)D model, SlowFast) and their files were removed. Saved settings that named them switch to Stella4 XS automatically.
- It looks at 4 frames 0.4 s apart. On the school's two test clips every check on the calm clip scored 0.04 or lower, and the fight clip reached 0.97. The alert rules (one check at 0.80 or higher, or two checks above the threshold within 9 seconds) and the 0.65 default threshold are unchanged.
- `models/` also holds the source weights (`stella4_xs_v2.pt`) and an OpenVINO copy. `scripts/export_stella4_xs.py` rebuilds the ONNX after retraining. The app's start-up check now loads the model and runs one clip, so a broken build is caught.

## Fewer false alarms: the app learns from "False alarm"

- When you mark alerts from one camera as **False alarm** (3 or more in 3 days, and none confirmed as a real fight), that camera's fight threshold goes up by 3 points automatically. A toast tells you and has **Undo**.
- It only ever raises the threshold, at most +10 points, at most once every 6 hours per camera. A camera with a confirmed fight in the last 3 days is never made less sensitive. You can still set sensitivity by hand per camera.

## Smooth live video

- Each camera's picture is now drawn by its own thread on a steady clock, separate from the AI. Before, the picture came from the same thread that ran the person detector, so the video froze every time an analysis step took long, and busy PCs were capped at 3 pictures a second.
- Rate: up to 25 pictures a second per camera with few cameras; with many cameras the window shares a total budget of about 300 pictures a second (10 cameras about 25 each, 40 cameras about 7 each, never below 5).
- Boxes, skeletons and the FIGHT DETECTED label are drawn on the newest frame from the latest analysis result, so they stay in step with the video. Previews are sent at most 960 px wide (640 px with more than 9 cameras) to keep the window light.
- The AI itself is unchanged: same checks, same alert rules, same clip buffer.

## Every camera can have its own fight model (Settings → Model sharing)

- New setting **"Give every camera its own fight model and checking thread"**, on by default for this round of testing. Each camera loads its own copy of the model (about 130 MB each for R(2+1)D) and runs its own checks on its own thread, so cameras no longer wait in a shared line. With the setting off, cameras share one model and a small pool of workers as before.
- Together with the 9-second rule (80% on one check, or two fight checks within 9 s) you can now compare both ways on the same 10 cameras.
- Fix: switching the detection model while the app runs no longer double-feeds the clip buffer.
- Memory: 10 cameras use about 1.3 GB for models in this mode; 40 to 60 cameras would need 5 to 8 GB, so switch it off for the school deployment unless the PC has plenty of memory.

## Alerts judged over 9 seconds, and 80% is a fight

- **80% or more on any single check is a fight** and raises the alert straight away (it was 92%).
- **Between the fight threshold (default 65%) and 80%**, two such checks inside 9 seconds raise the alert. A calm or "possible" check in between no longer cancels the first one; only the 9-second window matters, so it does not matter how often a busy camera happens to be checked.
- **The tile keeps showing FIGHT DETECTED for 9 seconds** after the last fight check instead of flicking back to green on the next calm-looking check.
- Trade-off: a single wrong 80%+ check now causes a false alarm. If that happens in testing, raise `FightDecision.STRONG_SINGLE_CHECK`.

## SlowFast removed; many more cameras alert with R(2+1)D

- **SlowFast (stella3) is removed from the app** and its model file is gone from the install. A saved setting that still says SlowFast moves to R(2+1)D automatically.
- **Why only 1 or 2 of 10 cameras alerted:** every camera's check waited in one line for one model run, and the checks were also locked to one at a time, so each camera was checked only every several seconds and an alert needed two checks in a row.
- **Checks now run side by side** (up to 4 at once, depending on the PC's cores).
- **One very confident check (92% or more) now raises the alert by itself.** Checks between 65% and 92% still need a second one. Trade-off: a single wrong 92%+ check can now cause a false alarm; if that happens, raise `STRONG_SINGLE_CHECK`.

## SlowFast now alerts on a busy PC (same 10-camera test, R(2+1)D alerted but SlowFast never did)

- **Found from your screen recordings:** with R(2+1)D selected most cameras turned red during the boxing clip; with SlowFast selected all 10 stayed green for the whole recording, even on clear fighting.
- **Cause:** SlowFast needs 4.3 s of unbroken video, R(2+1)D only about 1 s. On a busy PC the analysis thread stalled for more than a second at a time, the one-slot frame mailbox threw away the frames in between, and the clip buffer was cleared at every hole, so SlowFast's buffer never filled.
- **Fix:** the clip buffer is now fed by each camera's capture thread, which sees every frame and never waits for the AI, so a busy analysis thread no longer leaves holes. The "stall resets the clip" limit is also raised from 1 s to 2 s.

## More fights raise an alert

- **Seen in a 10-camera test:** boxes and the red FIGHT DETECTED state work again, but on most tiles showing the fight no alert was raised.
- **Fight streaks no longer break on one borderline check:** an alert needs two fight checks in a row, and a single check just under the fight line (POSSIBLE) between them used to reset the count. One such check is now allowed; two in a row still end the streak.
- **More CPU for the fight checks:** while a camera is calm, people boxes refresh every 8th frame instead of every 4th and the pose overlay every 16th instead of every 8th. During an alert they refresh at the old rate. Boxes and pose never switch off.

## Fix: fights stayed green and no boxes (caused by the "boxes only during an alert" setting)

- **Symptom:** tiles showed 91%, 86% but stayed green, no alert, and no boxes, skeletons or pose.
- **Cause:** the "Draw people boxes only during an alert" setting (added in the previous update, on by default) switched the people detector off while a camera was NORMAL. The "a fight needs two people" check then saw zero people, turned every fight back to NORMAL, and the camera never left NORMAL, so the detector never came back on.
- **Fix:** the setting is retired. The people detector, tracking and pose always run again, and a regression test guards it.

## Fight checks are never paused

- Removed the "PC too busy, checks paused" guard. Every camera keeps being checked whatever the PC load; the old rule skipped a check when its frames were spread too far apart, which could leave a fight unwatched.
- The "PC BUSY" / "ANALYSER BEHIND" messages no longer appear on the tiles. Coverage is still written to `detection_diagnostics.csv` for troubleshooting.
- Trade-off: on a very overloaded PC a check can now run on slightly stretched clips instead of being skipped. Fewer cameras or the "boxes only during an alert" setting keep it accurate.

## No blind spots: every moment of every camera is checked, and the tile shows how much

- **The worry:** a fight that happens "between checks" could be missed. Each check looks at a 4.3 s window (SlowFast) and a new one starts every 2.1 s, so the windows overlap by half and nothing falls in a gap, as long as a camera gets its turn within 4.3 s.
- **Fair turns:** one worker now serves the camera that has gone longest without a check, always on that camera's newest frames, so no camera starves and no clip is stale.
- **Measured, not assumed:** each camera tracks the share of the last minute that a finished check has covered. Below 90% the tile says "PC BUSY: WATCHING x%" and the diagnostics CSV records `coverage_pct`.
- **More CPU for checks:** new setting "Draw people boxes only during an alert" (on by default). While a camera is NORMAL the detector and pose models are skipped, because the fight models judge the whole scene; boxes appear once an alert starts.

## Cameras no longer wait for the fight model (SlowFast and R(2+1)D)

- **Cause of "everything stays green" in the 10-camera fight test:** all cameras shared one model and queued for it, so each camera's thread could stall for seconds at every check, lose the frames it had collected and never finish a clip. The checks for the two newer models now run on one background worker; the camera keeps collecting frames while its clip is being checked, and each camera has at most one clip waiting.
- **New log file:** `detection_diagnostics.csv` in the app's data folder gets one line per camera every 15 seconds: frames arriving, frames analysed, how many frames the clip has, checks done, highest fight probability seen, seconds per check, and any error. If a fight is missed again, send this file.
- Checked end to end through the full pipeline on a fight clip: 9 checks, highest probability 0.99, "FIGHT DETECTED" raised.

## New models see fights on a busy PC; the tile says when checks are paused

- **Found in a 10-camera fight test:** with the newer models nothing was flagged. Not a hard-coded answer: scored through the app's own classifier on a fight clip, SlowFast flagged 22 of 29 checks and R(2+1)D 39 of 61, and calm footage flagged almost nothing. On a PC with all cores busy the app analyses only some frames of each camera, and the "clip stretched too far apart" guard (added for the false-alarm fix) then pauses every check.
- **Fix (SlowFast and R(2+1)D):** every camera frame, including the ones the analysis skips, now goes into the clip buffer on a steady 15 fps grid, so a busy PC still gives the model evenly spaced clips. A long stall (a check running) restarts the clip instead of gluing frames across the gap.
- The camera tile now shows **"PC TOO BUSY, CHECKS PAUSED"** whenever checks are being skipped, so a silent camera is no longer mistaken for a calm one.
- Spontim 1.0 is unchanged.

## Choose the detection model (Spontim 1.0, SlowFast, R(2+1)D)

- **Settings > Detection model** now lists three models you can swap between (the change restarts detection): Spontim 1.0 (default), **Spontim 2 (SlowFast)** and **Spontim 3 (R(2+1)D)**. The model files are included in the app (`models/spontim_slowfast.pth`, `models/spontim_r2plus1d.pth`).
- The new models use their own input rules (224 px, 32+8 or 16 frames) and treat output 1 as "fight". The old model stays as it was. The clip buffer keeps small copies of frames so long clips do not use much memory.
- SlowFast needs the `pytorchvideo` package. If it is missing, the camera shows "MODEL NOT LOADED" with the reason.
- First measurements are in the model comparison spreadsheet: SlowFast separated a calm clip from a fight best; R(2+1)D is about 5x heavier than the old model on a CPU. Two short clips are not proof: re-test on your own footage.

## False alarms when the PC is busy, and a tool to measure them

- **Found by a 10-camera test on a 12-thread laptop with calm classroom footage:** the PC sat at 100% CPU and the app reported "fight" at 90-100% on ordinary teaching. Cause 1: when the PC cannot keep up, the 16 frames the fight model looks at are spread over many seconds, so normal movement looks like fast fighting. Measured offline on that clip: 4 of 35 checks above 65% at the true 15 fps, 13 of 17 at 7.5 fps, 3 of 3 at 1.9 fps.
- **Fix:** a check whose 16 frames span more than 1.6 s is now skipped, not trusted. The camera shows "ANALYSER BEHIND" and an old fight is no longer left on screen. This stops fake fights under overload; it also means an overloaded PC watches less, so the camera count for a PC must be set where the analyser keeps up.
- **Not fixed:** even at the true frame rate, this classroom clip still raised one alert (two checks of 91% and 95% in a row). That is the model, not the PC: it needs classroom and corridor footage with no fights as extra training examples. `scripts/score_video.py` scores any video at its true speed and prints alerts per threshold (and false alarms per hour with `--calm`).
- One fight check costs hundreds of milliseconds of CPU, so many cameras with constant movement cannot fit on an ordinary laptop. Real corridors are mostly still (the motion gate skips them); a classroom is not.

## Silent test mode, relaxed hours and staying awake

- **Silent test mode** (Settings > Phone alerts): the app detects and records everything but sends no pop-up, sound, phone alert or phone push. Run it for the first week or two at a school to see how many false alarms there would have been before anyone is bothered. **What did silent mode catch?** shows the count, the busiest cameras and hours, and how many you marked as false alarms.
- **Relaxed hours per camera** (camera form): between two times (a gym during sports period, assembly, recess) a detection is still recorded with its clip but graded Low, and nobody is alerted. Also settable over the server API (`relaxed_start`, `relaxed_end`).
- **Stays awake:** Windows is asked not to sleep while Retra runs (setting "Stay awake", on by default). A laptop with the lid closed can still sleep depending on its power plan: set "When I close the lid: Do nothing".
- **The account's alert numbers are now used.** Numbers saved on the website account are filled into "Alert numbers" when this PC has none, and updated when you save them in Your account.
- The website no longer sends a phone push for an incident held back by silent mode or relaxed hours.
- Tested with fakes only (rules, storage, sync payload); not yet on real cameras.

## Edit your account (shared with the website and phone app)

- **Settings > General now has a "Your account" section:** change your name, school or college name, your phone number and the phone numbers that get alerts (up to 5). It saves to the same account profile the website and the phone app use, so a change in one place shows up in the others.
- The sign-in email is shown but cannot be changed here.
- **Not wired yet:** the alert numbers are stored with the account, but the desktop's own WhatsApp sending still uses the numbers in its alert settings.
- Tested with fakes only (profile client and settings page); not yet against the live website API.

## One office PC watching 40-60 cameras

- **Settings page now has Building numbers, IT / health numbers and "Camera offline after"** (before, these could only be set on the server). Fixed a bug where changing any setting silently reset the settings that have no box on the page (clip frame rate, lead-in/follow-on seconds, disk limit, ...).
- **The desktop app now sends health notices too:** when a camera has had no picture for the chosen minutes (default 5), when it is back, and when the clip disk is low, to the IT numbers / ntfy. One message per outage; many cameras dropping together is one message. Cameras you stopped yourself are not reported.
- **New "crowd" engine profile** for a PC with no GPU watching more than 12 cameras: analyses at most 640 px wide, runs the motion check less often, and draws live previews at 3 fps instead of full speed. Saved clips are unchanged (they come from the full-quality buffer).
- **Camera-limit heads-up:** if there are more cameras than this PC is estimated to handle (about 4 per CPU core and 6 per GB of RAM, at most 120; 150 with a GPU), a notice appears once. This is a cautious estimate, not a measurement; run the load test on the school's PC.
- Tested with fakes only; not yet on a real school laptop.

## Built for schools with several buildings (server mode)

- **Smoother incident clips, with a lead-in and a follow-on.** Clips used to be cut from the frames the AI happened to look at, so they could look choppy when the AI ran behind. A separate short buffer now keeps *every* camera frame (compressed, a few seconds per camera, never a 24/7 recording). A clip starts **5 s before** the detection and ends **8 s after** things calm down (both changeable per school and per camera), saved at about **20 fps** (settings: `clip_fps` 8-30, `clip_width` 480-1920). Not tested on real cameras.
- **Per-camera tuning:** quiet hours (the AI is paused between two times, e.g. a gym at night 22:00-06:00), clip start/end seconds, sensitivity and building. Set in the camera form (app), in the CSV (`quiet_start`, `quiet_end`, `pre_roll`, `post_roll`, `group`, `sensitivity`) or over the server API (`POST /cameras/<id>/tuning`).
- **The headless server now sends the phone alerts itself.** Before, only the desktop app did. The head of the school (`alert_numbers`) gets every alert; people for a building (`building_numbers`, one line per building such as `Main Building: 98... , 97...`) are added when the camera's group matches. Nobody gets the same alert twice. Configure with `--alert-numbers`, `--building-numbers`, `--escalation-numbers`, `--health-numbers`, `--whatsapp-mode`, `--whatsapp-phone-id`, `--whatsapp-token`, `--ntfy-topic`.
- **Health monitoring:** the server tells the IT contacts when a camera has had no picture for 5 minutes (changeable), when it is back, and when the disk running the clips is low. One message per outage; many cameras dropping together (a switch or the recorder) is a single message.
- **Camera limit per server:** `--max-cameras 150 | 250 | 1000` (default 250). A full server refuses more cameras and says so; `/status` reports `camera_capacity` and `camera_slots_free`.
- **CSV import takes up to 1000 cameras per file**, plus the new columns above.
- **Not tested here:** a real WhatsApp send, real cameras, GPU load at 150-250 cameras per server. Benchmark on the school's own hardware first.

## Import cameras from CSV, and fewer popups

- **Import CSV** (new, on the Cameras page): add many cameras in one go. Columns: `name`, `type` (RTSP, HTTP, MJPEG, IP, USB) and `address` are required; `port`, `path`, `username`, `password`, `group`, `sensitivity` (Sensitive, Default, Cautious, Strict) and `ai` (yes/no) are optional. Column names are matched loosely (for example "Camera Name", "IP Address", "Zone"), and Excel's "CSV (Comma delimited)" files, semicolon files and UTF-8 files all work. **Download template** gives a ready file; rows starting with `#` are ignored.
- You see a **preview first**: every row is checked with the same rules as the Add camera form (bad IPs, missing names or types, wrong sensitivity, credentials inside a URL, USB with a password), cameras already added or repeated in the file are skipped, and only the ready rows are imported. Usernames and passwords go to the Windows credential vault as before; passwords are never shown in the preview. Up to 500 cameras per file.
- **One notice instead of a pile.** A camera that cannot connect used to show a new popup on every retry. Now a problem is announced once, and several cameras failing together share one message ("5 cameras need attention: …"), which updates in place. Identical popups no longer stack, and an import shows a single summary.
- **Not tested here:** import on a real Windows PC with the credential vault and live cameras (tested with fakes and the dialog driven offscreen).

## Camera setup: any address, and network scan

- **Any IP address or host name works.** A camera can be on the local network or reachable over the internet: public and private IPv4, IPv6 and host names are all accepted, and a bad address now says what is wrong (for example "999.1.1.1 is not a valid IP address") instead of failing generically. Typing a public address shows a reminder that the camera's port must be forwarded on its router and that it needs a strong password.
- **Scan network** (new, in the camera form): looks for ONVIF cameras and open RTSP ports (554 and 8554) on the network this PC is on, in the background with a Stop button. Each camera found gets its own username, password and stream path; **Add** unlocks only after that camera passes **Test**, and changing anything afterwards asks for a new test. It scans only this PC's own private /24 network, so use it on networks you have permission to scan. Some networks block discovery; typing the address still works.
- Passwords are still never placed inside the camera address; they are passed separately and encoded.
- Fixed: disabled primary buttons looked enabled, and table headers were a pale bar with faint text in dark mode.
- Added checks that every name one file imports from another exists (`scripts/check_cross_references.py`, also run by the tests).
- **Not tested here:** discovery against real cameras and a real school network (tested with a local socket, a faked ONVIF reply and the dialog driven offscreen).

## Floor map, notifications and launch

- **Floor map** (new page under Home): import floor-plan images, drag cameras onto the plan or click a camera and then the plan, move or remove pins. Pins show camera status and pulse coral while the camera has a new incident. Plans and pins are saved on this PC.
- **Fight detected** is now the v3 modal: a scrim, a glass card with the severity pill, incident, camera, confidence and time, and Review clip / Dismiss. Critical alerts keep sounding until dismissed.
- Notices are v3 toasts in the bottom-right corner (they used to go to a hidden status bar, so they were never seen). Marking an incident confirmed or a false alarm offers **Undo**.
- Launch: the logo plays on the v3 graphite colours, then fades into the grey thinking orb while the app loads.
- Navigation rail: eased hover, dock-style icon magnify, a label bubble beside each icon and a keyboard focus ring; Home panel rows slide on hover.
- Removed the old dashboard, charts, history and camera pages, the old top and bottom bars and other unused code.

## v3 interface

- New look across the whole desktop app: graphite surfaces with a coral signal colour, Inter for text, Outfit for titles and JetBrains Mono for figures, in dark and light.
- New Dashboard, Incidents (list, clip, notes, confirm / false alarm, WhatsApp), Alerts (channels and history), Services (pause, reconnect, start with Windows) and Settings tabs, plus a Ctrl K command palette and a Simulate alert button.
- Cameras is now a card grid with **Edit** (new), Disable/Enable AI, Reconnect and Remove. The camera form also sets zone and alert sensitivity.
- Login and the app and installer icon use the three-pill logo.
- Fixed: old rows stayed painted over new ones in the Incidents, Alerts and Dashboard lists; a Python error printed on shutdown from the overlay's event filter; unreadable text on the How it works steps in light mode.
- **Not tested here:** live YOLO detection, WhatsApp Cloud and ntfy delivery, GPU video decoding and a real school RTSP network. The blur behind dialogs is approximated with a translucent layer.

## Phase 3–4: remote desktop client and school server installer

- Added a token-protected remote server viewer with camera health, polled JPEG previews, incident/alert actions, clip playback, camera management and CSV import. Local mode remains the default and uses the existing desktop workflow.
- Added a bounded HTTP client with timeouts, retry/backoff for GET requests, clear authentication/network/TLS errors, and remote server-token storage in Windows Credential Manager.
- Added a camera-scoped snapshot endpoint with authentication, rate limiting, response size limits, and watcher expiry.
- Added a separate Inno Setup server installer, per-user installation, footage folder and storage-cap setup, optional LAN firewall rule, server sign-in/token/status shortcuts, and an uninstall prompt that preserves data by default.
- Added a Windows CI validation workflow for Python 3.14, compile checks, the full pytest suite, dark/light viewer renders at 0/5/120 cameras, and a dedicated server-installer artifact.
- The installer intentionally excludes model checkpoints. The model weights are not part of the server-installer deliverable; schools must provide licensed checkpoints. Note: the repository's current models/ tree still contains checkpoint files, so repository-level model licensing/redistribution should be reviewed separately before making the source repository public.
- **Verification limits:** automated Windows CI does not test a real school RTSP/NVR deployment, actual Windows Task Scheduler boot credentials, UAC/firewall behavior on a school PC, or sustained 100–120 camera throughput. Those require manual validation on the target hardware.


## Python 3.14 migration

- `requirements.txt` minimum versions bumped to the first release of each
  package that ships official Python 3.14 wheels:
  - `torch>=2.9` (PyTorch 2.9 was the first release with official CPython
    3.14 wheels; 2.5 would try to build from source on 3.14 and likely fail)
  - `torchvision>=0.24` (matching torch 2.9)
  - `opencv-python>=4.13.0.92` (first version with a 3.14 wheel — earlier
    versions have no cp314 build and pip would try to compile from source)
  - `numpy>=2.1.3` (added as an explicit dependency — it's imported
    directly in `ai_pipeline.py`, and older numpy releases don't publish
    3.14 wheels either)
  - `PySide6>=6.9`, `ultralytics>=8.4`, `keyring>=25.5` — bumped to the
    first versions confirmed building/working on 3.14
- `setup_windows.bat` now creates the venv with `py -3.14` instead of
  `py -3.11`.
- `README.md` setup instructions updated from Python 3.11 to 3.14.
- 3.13 still works fine with this codebase if 3.14 isn't available yet on
  your machine — nothing in the source is 3.14-specific, only the pinned
  dependency floors changed.

## Bug review

Went through every file in `campusguard/` and `campusguard/ui/` line by
line (camera threading, SQLite schema/queries, credential vault, settings
validation, AI pipeline, and all five UI pages) looking for real issues —
race conditions, unhandled exceptions, resource leaks, off-by-ones, dead
code paths.

**Honest result: no functional bugs were found.** The codebase was already
solid — capture and analysis run on separate threads with a one-slot
mailbox that correctly discards stale frames, camera failures are caught
and reported without crashing the app, the SQLite cooldown logic correctly
prevents duplicate incidents, and credentials never touch the database or
the camera list. Nothing was rewritten for the sake of it.

If something specific breaks for you when you actually run it, tell me
what you see (error text, which screen, which camera source type) and
I'll fix that concretely rather than guessing at problems that aren't
there.
