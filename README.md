# FounderDesktop

A local, visible, **Gemini-only** Skydive-style desktop assistant for Windows (tested) and macOS (untested until run on native macOS hardware).

> **Exclusive Provider Rule**: FounderDesktop uses the official **Google Gen AI Python SDK (`google-genai`)** and Gemini models exclusively for voice understanding, fast browser command routing, screen understanding, step planning, and visual verification. Automatic provider switching is disabled — if Gemini is unavailable or unconfigured, AI work pauses and never substitutes another model.

---

## Highlights

- **Ultra-Compact Top-Center Voice Capsule (`196 × 44 px`)**
  - Floats cleanly at the top center of your screen with only **3 visible controls**:
    1. **5-bar Voice Waveform Indicator** — completely still at rest when the mic is off, and smoothly animates with live microphone amplitude when listening or thinking.
    2. **Microphone Button** — morphs into a pulsing red recording indicator while listening.
    3. **Send Button (`↑`)** — submits immediately while recording, or opens a slim inline text command box when idle.
  - Tap the tiny **`⋮` menu** (or right-click) to open **Studio / API Key**, switch modes, manage **Browser Permission**, toggle **Voice Reply**, open the **Practice Lab**, trigger **Emergency Stop (`2× Esc`)**, or quit.
- **Live Voice In, Auto-Detect & Spoken Reply Out**
  - Captures microphone audio **in memory only** via bundled `PySide6.QtMultimedia` (zero disk recordings, zero extra installs).
  - **Smart Voice Activity Detection (VAD)** automatically detects when you pause speaking (`1.25s` silence) and sends the audio directly to Gemini.
  - Speaks short replies back out loud via native Windows `SAPI.SpVoice` (`pywin32`) / macOS `say` (no extra cloud TTS provider).
- **Explicit Browser Control Permission & Fast Command Routing**
  - Detects installed browsers (`Google Chrome`, `Microsoft Edge`, `Brave`, `Firefox`) and **asks `Allow Browser` / `Deny` right beneath the capsule** before opening or controlling any browser.
  - Validates and opens safe `http://` / `https://` URLs directly in your approved browser (`open_url`) in a single Gemini call (blocks `javascript:`, `file://`, shell characters, and disallowed schemes).
  - Filters background OS overlay hosts (such as `NVIDIA Overlay.exe` and `TextInputHost.exe`) out of the window picker.
  - Includes a safe **client-rect-only** fallback when `PrintWindow` returns a blank frame on GPU-accelerated browsers (only when that exact non-elevated target window is foregrounded — never full desktop).
- **Automatic Gemini Setup & Schema Compatibility**
  - Stores your API key in **Windows Credential Manager** / **macOS Keychain** via `keyring` (with memory-only fallback).
  - Automatically lists accessible Gemini models, skips unavailable/503 models, prioritizes fast stable models (`flash-lite` → `flash` → `helium`), and verifies with a synthetic image + schema probe.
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
| `app/ui/permissions_tab.py` | 6 permission cards (Capture, Input, Browser Control, Gemini Access, Artifact Storage, Emergency Stop) + API key & model picker |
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

# Run packaged Windows executable (rebuild with PyInstaller after code changes)
.\dist\FounderDesktop\FounderDesktop.exe
```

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
  - `pytest -v`: **37 passed**
  - Live Gemini verification with user key: `gemini-3.5-flash-lite` (`4.20s` probe) & `gemini-4-helium` (`10.38s` probe), `plan_fast_command` returned exact `open_url` JSON (`6.06s`)
  - Live `PrintWindow` capture (`650×325`, `1.25×` DPI), `RegisterHotKey` (`Ctrl+Shift+F12`), `QtMultimedia` microphone input, `SAPI.SpVoice` TTS (`2` voices), tiny `196×44` capsule rest/motion wave check, and inline browser permission gate.
- **Known Limitations**:
  - **Packaged executable**: `dist\FounderDesktop\FounderDesktop.exe` should be rebuilt with PyInstaller to pick up the latest voice capsule, Gemini schema, and browser-permission commits.
  - **macOS support**: [macos.py](app/adapters/macos.py) and zsh scripts remain **untested until run on native macOS hardware**.
  - **Live bidirectional Gemini Live audio streaming**: `GeminiLiveBridge` (`v1beta`) is scaffolded; current voice flow sends recorded in-memory WAV clips to Gemini and speaks replies locally via `SAPI.SpVoice`.
  - **Elevated / UAC / protected windows**: Intentionally blocked at normal user privilege; complete those steps manually.
