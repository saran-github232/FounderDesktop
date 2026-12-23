# FounderDesktop

A local, visible, **Gemini-only** Skydive-style desktop assistant for Windows (tested) and macOS (untested until run on native macOS hardware).

> **Exclusive Provider Rule**: FounderDesktop uses the official **Google Gen AI Python SDK (`google-genai`)** and Gemini models exclusively for voice understanding, fast browser command routing, screen understanding, step planning, and visual verification. Automatic **Gemini-to-Gemini** model failover switches to the next best accessible free-tier Gemini model if one returns `404`/`429`/`503`/timeout — never substituting a non-Gemini provider.

---

## Highlights

- **Ultra-Compact Top-Center Voice Capsule (`196 × 44 px`)**
  - Floats cleanly at the top center of your screen with only **3 visible controls**:
    1. **5-bar Voice Waveform Indicator** — completely still at rest when the mic is off, and smoothly animates with live microphone amplitude when listening or thinking.
    2. **Microphone Button** — morphs into a pulsing red recording indicator while listening.
    3. **Send Button (`↑`)** — submits immediately while recording, or opens a slim inline text command box when idle.
  - Tap the tiny **`⋮` menu** (or right-click) to open **Studio / API Key**, switch modes, manage **Browser Permission**, toggle **Voice Reply**, open the **Practice Lab**, trigger **Emergency Stop (`2× Esc`)**, or quit.
- **Continuous Bilingual Voice (English + తెలుగు / Tanglish), Line-by-Line Queue & Spoken Reply**
  - Click the microphone **once** and it **stays ON continuously** until you click it off, say `"stop listening"` / `"turn off mic"`, or press **`2× Esc`** / **`Ctrl+Shift+F12`**.
  - Streams each spoken command **line by line through a FIFO queue** while keeping a `250ms` pre-roll buffer (no clipped first syllables), silently skipping background silence, and briefly muting mic pickup during local TTS replies (echo guard).
  - Fluently understands **English, Telugu (`తెలుగు`), and mixed Telugu-English (Tanglish)** speech and text — with instant `<1ms` routing for phrases like `"క్రోమ్ తెరువు"`, `"క్రోమ్ మూసివేయి"`, `"youtube open cheyi"`, `"notepad close chey"`.
  - Switch language anytime from `⋮ → Language (EN / తెలుగు)` (`Auto` / `English` / `తెలుగు`).
  - Speaks short replies back out loud via native Windows `SAPI.SpVoice` (`pywin32`, auto-selecting a Telugu SAPI voice if installed on Windows) / macOS `say`.
- **Fast Screen Analysis (`1024px` JPEG Compression)**
  - Resizes and JPEG-compresses window captures before sending to Gemini, shrinking ~2 MB PNGs down to ~60–90 KB for much faster analysis while keeping UI text crisp.
  - Trigger anytime via `⋮ → Analyze Active Screen` or by asking `"analyze screen"` / `"what is on my screen"` / `"screen lo em undi"`.
- **One-Time Permissions Control Center (Toggle On Once)**
  - In **Studio → Permissions & Gemini**, enable any or all of **9 persisted safe desktop permissions** saved locally in `%LOCALAPPDATA%\FounderDesktop\memory.json` (plus **`Enable All Safe Permissions`** / **`Revoke All`**):
    1. Screen & Window Capture (client area + GPU browser fallback)
    2. Mouse & Keyboard Input (clicks, double-click, typing, scrolling, safe nav keys)
    3. Browser Control (open URLs, tabs, Chrome / Edge / Brave / Firefox)
    4. **Play Media & Videos** (YouTube search & direct `watch?v=` auto-play in browser — zero Gemini `503` wait!)
    5. Launch & Close Ordinary Apps (Chrome, Explorer, Notepad, Calc, Paint, VS Code, Settings)
    6. File Explorer & Safe Folders (verified non-executable folders/files)
    7. Microphone & Local Voice Reply (in-memory mic VAD + `SAPI.SpVoice` TTS)
    8. Auto-Run Without Repeated Consent Popups (skips per-step consent modals after one-time approval)
    9. Local Memory & Command Learning (instant `<1ms` repeat cache)
- **Global Shortcuts (Works From Any App)**
  - **`Ctrl+Tab`**: Toggle the top-center voice capsule **ON / OFF** instantaneously (falls back to `Ctrl+Shift+Space` / `Ctrl+Alt+Space` only if occupied; hiding the panel also stops continuous listening cleanly).
  - **`Ctrl+Shift`** *(press & release together alone)*: Toggle the **continuous microphone ON / OFF** (optimized zero-idle-scan watcher with 12ms polling, cached mic device/key state, and debounce; ignores combos like `Ctrl+Shift+T` so normal typing never accidentally toggles the mic).
  - **`Ctrl+Shift+F12`** or **`2× Esc`**: Immediate **Emergency Stop** (cancels pending work, stops mic, clears queue, releases held inputs).
- **Zero-Token Responsive Voice Confirmations**
  - Local spoken replies (`"Opening Google Chrome"`, `"Closing Google Chrome"`, `"Paused for your security..."`) run **100% locally via Windows `SAPI.SpVoice` / macOS `say`**, consuming **zero Gemini tokens and zero API credits**.
- **Local Memory & Adaptive Command Learning (`Local Memory` tab)**
  - Saves standing instructions, shortcut aliases (e.g., `"remember my project folder is C:\AndroidPro\FounderDesktop"`), and frequently used safe commands locally with automatic secret scrubbing.
  - Repeated safe commands execute straight from the local cache in **`< 1ms`** without waiting for a cloud round-trip. *(Stores local instructions, shortcuts, and habits read by Gemini; does not retrain neural network weights.)*
- **Sub-Millisecond Local System Router (Same-Window Reuse)**
  - Instantly opens/closes ordinary apps (`Chrome`, `Edge`, `Brave`, `Firefox`, `File Explorer`, `Notepad`, `Calculator`, `Paint`, `VS Code`, `Settings`).
  - **Same-window File Explorer navigation**: `"open downloads"` or `"open downloads in the same window"` reuses your existing File Explorer window via Windows `Shell.Application` COM `Navigate()` instead of spawning a new window (say `"in a new window"` if you want a separate window).
  - **Same-window Browser Tabs & URLs**: `"open new tab"`, `"close tab"`, `"reopen tab"`, `"next tab"`, `"previous tab"` (and Telugu/Tanglish `"కొత్త ట్యాబ్ తెరువు"` / `"kotha tab open cheyi"`) operate inside your existing browser window via `Ctrl+T`/`Ctrl+W`/`Ctrl+Shift+T`/`Ctrl+Tab`. Opening URLs (`"open youtube"`, searches) also opens in a **new tab inside the same window** by default unless you ask `"in a new window"`.
  - Blocks executable/script auto-launch (`.exe`, `.bat`, `.cmd`, `.ps1`, `.vbs`, `.msi`, `.reg`).
- **Automatic Gemini Setup & Gemini-to-Gemini Failover**
  - Stores your API key in **Windows Credential Manager** / **macOS Keychain** via `keyring` (with memory-only fallback).
  - Automatically discovers accessible Gemini models, prioritizes fast stable models (`flash-lite` → `flash` → `helium`), verifies with a synthetic image + schema probe, and **automatically fails over to the next best accessible Gemini model** on `404`/`429`/`503`/timeout (while never switching away from Google Gemini).
  - Outbound Gemini `response_schema` models omit `additionalProperties` for REST compatibility while strict extra-field rejection remains enforced locally in `PlannedAction`.
- **4 Operating Modes & Full Studio Dashboard**
  - **Preview**: Read-only client-area capture, crop, and local privacy masking (default on startup).
  - **Guide**: Transparent, click-through **on-screen annotation overlay** highlighting UI elements with zero OS input.
  - **Approve**: Single-action approval binding (`Approve Once` / `Reject` / `Cancel`) bound to run, window, PID, frame hash, action digest, geometry/DPI, and 60s expiry.
  - **Auto**: Rapid multi-step command loop across ordinary safe apps with policy checks and human-priority override.
- **Human-Priority Safety**
  - **Cursor takeover detection**: Moving your mouse (`>28px`) immediately pauses autonomous control.
  - **Emergency stop**: **`2× Esc`** (within `0.65s`), global **`Ctrl+Shift+F12`** hotkey, and visible **`STOP`** button cancel pending work, release held inputs, and discard late responses.
  - **Hard limits**: Stops after **10 steps**, **2 consecutive unchanged frames** (full-resolution diff so localized typing is detected accurately), or **2 minutes**.
  - **Blocked categories**: Shells, elevated/UAC windows, passwords, payments, sending external messages, deletion, and security dialogs hand off manually.
- **Privacy-by-Default Artifacts**
  - Images stay in memory unless you opt in to saving redacted PNGs.
  - Logs/exports scrub API keys, raw typed text (`[REDACTED text, N chars]`), URL paths, and private window titles.
  - Sanitized run history auto-cleans after **7 days** under `%LOCALAPPDATA%\FounderDesktop\runs` (Windows) or `~/Library/Application Support/FounderDesktop/runs` (macOS).

---

## Architecture

```mermaid
flowchart TD
    User["User (Voice / Text / Click)"] --> Capsule["FloatingCommandHUD (196x44 Voice Capsule)"]
    Capsule --> Voice["VoiceRecorder (QtMultimedia + VAD)"]
    Voice -->|"In-memory WAV"| Gemini["GeminiAssistantClient (google-genai)"]
    Gemini -->|"Transcript + Reply"| TTS["LocalVoiceSpeaker (SAPI / say)"]
    Capsule -->|"Menu / Settings"| Studio["MainWindow Studio (Permissions, Artifacts, Practice Lab)"]

    Capsule --> Perm["Browser & Window Permission Gate"]
    Perm --> Fast["open_url (Validated http/https Browser Launch)"]
    Perm --> Ctrl["RunController"]
    Ctrl --> Capture["Native Adapter (PrintWindow + GPU Client-Rect Fallback)"]
    Capture --> Redact["Local Crop & Privacy Masking"]
    Redact --> Gemini
    Gemini --> Contract["Strict Pydantic PlannedAction (Local extra=forbid)"]
    Contract --> Policy["SafetyPolicy + Hard Limits"]
    Policy --> Overlay["ScreenAnnotationOverlay (Click-Through Guide)"]
    Policy --> Approval["Single-Action ApprovalToken Binding"]
    Approval --> Exec["Native Executor (SendInput / Quartz)"]
    Exec --> Verify["StepVerifier (Deterministic Practice / Gemini Crops)"]
    Verify --> Store["ArtifactStore (Sanitized JSON + 7-Day Cleanup)"]
    Stop["2x Esc / Ctrl+Shift+F12 / Stop / Mouse Takeover"] --> Ctrl
```

---

## Module Layout

| Path | Responsibility |
| :--- | :--- |
| `run.py`, `app/main.py` | Entry point (`--studio`, `--with-practice`, `--smoke-test`; defaults to top-center voice capsule) |
| `app/voice.py` | `VoiceRecorder` (in-memory `QtMultimedia` mic capture, RMS waves, VAD auto-stop) & `LocalVoiceSpeaker` (Windows `SAPI.SpVoice` / macOS `say`) |
| `app/models.py` | Strict `PlannedAction` validator, Gemini REST-compatible outbound schemas (`GeminiActionSchema`, `ProbeSchema`, `VerificationResponse`, `VoiceCommandSchema`) |
| `app/gemini_client.py` | Official `google-genai` wrapper: model discovery & ranking, synthetic probe, `plan_fast_command`, `understand_voice_command`, `plan_next_step`, `verify_step_change` |
| `app/live_session.py` | `GeminiLiveBridge` (`google-genai` `v1beta` Live API capability check & client factory) |
| `app/config.py` | Hard limits, 7-day retention, safe username-free storage paths |
| `app/credentials.py` | `keyring` OS vault wrapper (`WinVaultKeyring` / macOS Keychain) + memory-only fallback |
| `app/redaction.py` | Key/bearer scrubbing, title sanitization, URL/text redaction, crop/mask, full-res frame diff |
| `app/policy.py` | Safety rules blocking shells, elevated targets, passwords, payments, sending, deletion, security dialogs |
| `app/approvals.py` | Single-use `ApprovalToken` bound to run, window, PID, frame hash, action digest, geometry, expiry |
| `app/verifier.py` | Deterministic `PracticeWindow` checks + Gemini before/after crop verification |
| `app/artifacts.py` | Sanitized timeline storage, opt-in redacted PNGs, MD/JSON export preview, delete/clear, 7-day cleanup |
| `app/controller.py` | Thread-safe orchestration, Pause, Emergency Stop, `2× Esc`, cursor takeover, Guide mode |
| `app/adapters/windows.py` | `PrintWindow` + safe GPU client-rect fallback, `SendInput`, allowlisted safe keys, browser detection, `open_url_in_browser`, overlay filtering, `RegisterHotKey` |
| `app/adapters/macos.py` | `ScreenCaptureKit` / `Quartz` / `AXIsProcessTrusted` *(untested on macOS)* |
| `app/ui/floating_hud.py` | Ultra-compact `196 × 44 px` top-center voice capsule, resting/moving 5-bar wave indicator, morphing mic button, compact response/approval bubble |
| `app/ui/overlay_window.py` | Transparent click-through on-screen highlight & reticle overlay |
| `app/ui/main_window.py` | Full dark Studio dashboard, auto-model probing, command queueing, browser permission gate, voice orchestration |
| `app/memory.py` | `LocalMemoryStore`: persisted 8 permission toggles, standing instructions, aliases, `<1ms` learned command cache, secret scrubbing |
| `app/system_actions.py` | Sub-millisecond local router & executor for safe `open_app`, `close_app`, `open_path`, `open_url` (blocks scripts/executables) |
| `app/ui/memory_tab.py` | Dedicated **Local Memory** tab to manage instructions, shortcut aliases, and learned commands |
| `app/ui/permissions_tab.py` | 8 persisted one-time permission toggles (`Enable All` / `Revoke All`), status cards, API key & Gemini model picker |
| `app/ui/artifacts_tab.py` | Timeline viewer, redacted before/after images, export preview, delete/clear |
| `app/ui/practice_window.py` | Isolated dark local Practice Lab (`text_field` + `Save` + `Reset`) |
| `app/ui/theme.py` | Shared obsidian & indigo design system |
| `tests/test_core.py` | `37` offline pytest checks covering schema, voice PCM/WAV, `open_url`, masking, frame diffs, policy, approvals, DPI, redaction, failures, `2× Esc`, cursor takeover, and Guide mode |
| `scripts/` | Repeatable `setup.ps1`, `launch.ps1`, `setup.sh` *(untested)*, `launch.sh` *(untested)* |

---

## Quick Start (Windows)

```powershell
# 1. Setup isolated Python 3.12 virtual environment and locked dependencies
.\scripts\setup.ps1

# 2. Launch the compact top-center voice capsule (default)
.\scripts\launch.ps1
```

### Additional Launch Options

```powershell
# Open directly in the full Studio dashboard
.\scripts\launch.ps1 --studio

# Also open the isolated Practice Lab window
.\scripts\launch.ps1 --with-practice

# Run the offline unit test suite
.\.venv\Scripts\python.exe -m pytest -v

# Run packaged Windows executable
.\dist\FounderDesktop\FounderDesktop.exe

# Create Desktop & Start Menu shortcuts (one-click launch, no console window)
.\scripts\install_shortcut.ps1
```

### Desktop App, Instant Tray Shortcuts & System Tray
- **Desktop & Start Menu Shortcut**: Run `.\scripts\install_shortcut.ps1` to place custom-icon **FounderDesktop** shortcuts on your Desktop and Start Menu (clears any stale Explorer launch hotkey because Windows `.lnk` files do not support `Ctrl+Tab`).
- **Instant Background Mode (`--background`)**: Toggle **"Start FounderDesktop quietly in System Tray when Windows starts"** in **Studio → Permissions & Gemini** (or run `.\scripts\install_shortcut.ps1 -EnableStartup`) so **`Ctrl+Tab`** (panel ON/OFF) and **`Ctrl+Shift`** (mic ON/OFF) respond instantaneously from any app.
- **Single-Instance IPC**: Double-clicking the Desktop icon while FounderDesktop is already running wakes the existing instance instead of spawning duplicates.
- **Shortcuts Reference Card**: Open **Studio → Permissions & Gemini** anytime to see all shortcuts at a glance.
- **System Tray Icon**: Right-click the tray icon to show the voice capsule (`Ctrl+Tab`), open **Studio / Settings / Local Memory / Artifacts**, trigger Emergency Stop (`2× Esc`), or **Quit FounderDesktop**.

### First-Time Setup Inside the App
1. Click **`⋮` → `Open Studio / API Key`** on the top-center capsule.
2. Under **Permissions & Gemini**, paste your Gemini API key (**Save Key** stores it in Windows Credential Manager; never commit or paste keys in chat).
3. FounderDesktop automatically finds and verifies an accessible Gemini model (preferring fast stable `flash-lite` models).
4. Close/minimize Studio and use the top-center capsule:
   - **Tap the mic** to speak (waves move live while speaking and sit still when off). Pause briefly and Gemini auto-transcribes, replies out loud, and runs your task.
   - **Tap `↑`** to type a command instead.
   - For browser commands (e.g., *"open youtube and search lo-fi music"*), click **`Allow Browser`** when prompted beneath the capsule.

---

## Quick Start (macOS — Untested)

```zsh
# Untested on macOS — verify on native macOS hardware
chmod +x scripts/setup.sh scripts/launch.sh
./scripts/setup.sh
./scripts/launch.sh
```

---

## Code Signing & Distribution Notes

- **Windows**: Local `.venv` runs require no signing. PyInstaller outputs (`dist\FounderDesktop\FounderDesktop.exe`) are unsigned and may trigger SmartScreen warnings on other PCs; production sharing requires Authenticode signing (`signtool`).
- **macOS**: Requires Developer ID signing, Hardened Runtime, notarization, and TCC usage descriptions for Screen Recording, Accessibility, and Microphone.

## Uninstall & Permission Revocation

1. Quit `FounderDesktop` (`⋮ → Quit`).
2. Open **Studio → Permissions & Gemini → Clear Key** (or delete `FounderDesktop.Gemini` in Windows Credential Manager / macOS Keychain).
3. Delete run history at `%LOCALAPPDATA%\FounderDesktop` (Windows) or `~/Library/Application Support/FounderDesktop` (macOS).
4. Delete this repository folder (including `.venv`, `build`, `dist`).
5. *(Optional)* Uninstall Python 3.12 with `winget uninstall --id Python.Python.3.12 -e`.
6. See [PERMISSION_CHECKLIST.md](PERMISSION_CHECKLIST.md) for OS permission revocation details.

---

## Verification Status & Known Limitations

- **Verified on Windows 11 x64**:
  - `pytest -v`: **46 passed** (includes diverse-tier `503` Gemini failover, `media` playback permission upgrade, direct YouTube `watch?v=` auto-play routing including `"Open Chrome in YouTube and open YouTube in Chrome and play the Rathinam song"`, rapid multi-`QThread` lifecycle safety preventing `Qt6Core.dll 0xc0000409`, `Ctrl+Tab` panel toggle, `Ctrl+Shift` mic tap, persisted Gemini preferred model, TLS/runtime error classification, security auto-pause guard, continuous multi-utterance mic & FIFO command queue, echo guard, Telugu/Tanglish routing, fast JPEG screen compression, adaptive memory cache, 9 persisted permission toggles, same-window File Explorer & browser tabs, `open_url`, `open_app`/`close_app`/`open_path`, voice PCM/WAV, schema, policy, DPI, approvals, redaction, `2× Esc`, cursor takeover, and Guide mode)
  - Global hotkeys: `Ctrl+Tab` (panel ON/OFF), `Ctrl+Shift` tap (mic ON/OFF), & `Ctrl+Shift+F12` (emergency stop) all registered live
  - Local fast-route benchmark: `0.713ms` (`Close Google Chrome`)
  - Live Gemini verification with user key: `gemini-3.5-flash-lite` (`4.20s` probe) & `gemini-4-helium` (`10.38s` probe), `plan_fast_command` returned exact `open_url` JSON (`6.06s`)
  - Live `PrintWindow` capture (`650×325`, `1.25×` DPI), `QtMultimedia` mic input, `SAPI.SpVoice` TTS (`2` voices), tiny `196×44` capsule rest/motion waves, and one-time approval flow.
- **Known Limitations**:
  - **Packaged executable**: `dist\FounderDesktop\FounderDesktop.exe` should be rebuilt with PyInstaller to pick up the latest voice capsule, Gemini schema, and browser-permission commits.
  - **macOS support**: [macos.py](app/adapters/macos.py) and zsh scripts remain **untested until run on native macOS hardware**.
  - **Live bidirectional Gemini Live audio streaming**: `GeminiLiveBridge` (`v1beta`) is scaffolded; current voice flow sends recorded in-memory WAV clips to Gemini and speaks replies locally via `SAPI.SpVoice`.
  - **Elevated / UAC / protected windows**: Intentionally blocked at normal user privilege; complete those steps manually.
