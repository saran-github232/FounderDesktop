# FounderDesktop

A local, visible, **Gemini-only** Skydive-style desktop computer-use assistant for Windows (tested) and macOS (untested until run on native macOS hardware).

> **Exclusive Provider Rule**: This application uses the official **Google Gen AI Python SDK (`google-genai`)** and Gemini models exclusively for screen understanding, step planning, visual verification, and optional Live API streaming (`v1beta`). Automatic provider switching is disabled. If Gemini is unavailable or unconfigured, AI work pauses and never substitutes another model.

## Skydive-Inspired Capabilities (Clean-Room, Gemini-Powered)
- **Modern Dark Studio UI**: Obsidian navigation rail (`Command Studio`, `Permissions & Gemini`, `Artifacts`), hero natural-language command bar, quick-action chips, live step timeline, and target window monitor.
- **4 Operating Modes**:
  - **Preview**: Read-only client capture and masking (default on startup).
  - **Guide (Overlay)**: Projects a transparent, click-through **on-screen annotation overlay** highlighting UI elements without sending any mouse/keyboard input.
  - **Approve**: Strict single-action approval binding (`Approve Once` / `Reject` / `Cancel`).
  - **Auto**: Rapid multi-step command loop across ordinary safe apps with real-time overlay, policy enforcement, and human-priority takeover detection.
- **Floating Command HUD**: Compact draggable always-on-top pill bar with status dot, quick command input, `Pause`, and `STOP`.
- **Human Priority Safety**:
  - **Cursor takeover detection**: Moving your mouse (`>28px`) immediately pauses autonomous control.
  - **Double-press `Esc`** (within `0.65s`) + global **`Ctrl+Shift+F12`** hotkey + visible **`STOP`** button.
- **Live Feed & Gemini Live API Foundation**: 1 FPS client-only window preview toggle + `GeminiLiveBridge` (`google-genai` `v1beta` bidirectional readiness check).
- **Expanded Safe Actions**: `click`, `double_click`, `type_text`, allowlisted single navigation `press_key`, `scroll`, `highlight`, `wait`, `done`, `ask_user`.

## Architecture

```mermaid
flowchart TD
    User["User (Visible Controls)"] --> UI["MainWindow (PySide6 UI Thread)"]
    UI --> Perm["Permissions & Gemini Tab"]
    UI --> Art["Artifacts Tab (7-Day Retention)"]
    UI --> Prac["Local Practice Window"]

    UI -->|"QThread Worker"| Ctrl["RunController"]
    Ctrl --> Capture["Native Adapter (PrintWindow / ScreenCaptureKit)"]
    Capture --> Redact["Local Crop & Privacy Masking"]
    Redact -->|"Consent Dialog (Image + Task + Model + Dest)"| Gemini["GeminiAssistantClient (google-genai)"]
    Gemini --> Contract["Strict Pydantic Contract (Single Action JSON)"]
    Contract --> Policy["SafetyPolicy (App/Action/Limit Checks)"]
    Policy --> Approval["Single-Action ApprovalToken Binding"]
    Approval -->|"Approve Once + Recheck Focus/Geometry/Frame"| Exec["Native Executor (SendInput / Quartz)"]
    Exec --> Verify["StepVerifier (Deterministic Practice / Gemini Crops)"]
    Verify --> Store["ArtifactStore (Sanitized JSON + Opt-In Redacted PNGs)"]
    Stop["Visible Stop + Global Hotkey (Ctrl+Shift+F12)"] -->|"Cancel + Release Inputs + Discard Late Responses"| Ctrl
```

## Module Layout

| Path | Responsibility |
| :--- | :--- |
| `app/main.py`, `run.py` | Application entry point (`--smoke-test`, `--with-practice`) |
| `app/models.py` | Strict Pydantic v2 `PlannedAction`, `VerificationResponse`, `ProbeSchema`, dataclasses |
| `app/config.py` | Hard limits (10 steps, 2 unchanged frames, 120s), 7-day retention, safe app data paths |
| `app/credentials.py` | `keyring` backend (Windows Credential Manager / macOS Keychain) + memory-only fallback |
| `app/redaction.py` | Secret scrubbing, private title sanitization, raw typed-text redaction, crop/mask/blank checks |
| `app/gemini_client.py` | Official `google-genai` wrapper: model list, synthetic probe, single-step plan, visual verify |
| `app/policy.py` | Blocks shells, elevated targets, passwords, payments, sending, deletion, security dialogs |
| `app/approvals.py` | Single-use `ApprovalToken` bound to run, window, process, frame hash, action digest, geometry, expiry |
| `app/verifier.py` | Deterministic Practice Window verification + Gemini before/after crop comparison |
| `app/artifacts.py` | Sanitized timeline storage, opt-in redacted images, MD/JSON export preview, 7-day cleanup |
| `app/controller.py` | Thread-safe run orchestration, Pause, Emergency Stop, stale-response generation counter |
| `app/adapters/windows.py` | `PrintWindow` client-only capture, `SendInput` (normal user), DPI/UAC/elevation checks, `RegisterHotKey` |
| `app/adapters/macos.py` | `ScreenCaptureKit` / `Quartz` / `AXIsProcessTrusted` *(untested on macOS)* |
| `app/ui/` | `main_window.py`, `permissions_tab.py`, `artifacts_tab.py`, `image_canvas.py`, `practice_window.py` |
| `tests/test_core.py` | Offline pytest suite covering schema, masking, policy, approvals, DPI, redaction, failures |
| `scripts/` | Repeatable `setup.ps1`, `launch.ps1`, `setup.sh` (untested), `launch.sh` (untested) |

## Quick Start (Windows)

```powershell
# 1. Setup virtual environment and install locked dependencies
.\scripts\setup.ps1

# 2. Launch the app (starts in Preview Mode with input disabled)
.\scripts\launch.ps1

# Or launch with the Practice Window already open
.\scripts\launch.ps1 --with-practice
```

### Direct venv Commands (without scripts)

```powershell
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe run.py --with-practice
```

## Quick Start (macOS — Untested)

```zsh
# Untested on macOS — run and verify on native macOS hardware
chmod +x scripts/setup.sh scripts/launch.sh
./scripts/setup.sh
./scripts/launch.sh
```

## Safety Guarantees

1. **Preview mode by default** — input execution is disabled until permissions and emergency stop are ready and the user explicitly arms input.
2. **Client-only window capture** — excludes the controller window, other apps, and notifications. Never falls back to raw desktop capture.
3. **Local cropping & privacy masking** — redaction masks are applied locally before showing the outgoing consent preview and before sending to Gemini.
4. **Prompt-injection defense** — visible text inside screenshots is treated strictly as untrusted data; only the user's task defines the goal.
5. **Single-action approval binding** — `Approve Once` binds to run ID, window handle, PID, frame hash, action digest, geometry/DPI, and a 60s expiry.
6. **Hard limits** — stops after **10 steps**, **2 consecutive unchanged frames**, or **2 minutes**.
7. **Privacy-by-default artifacts** — API keys stay in OS credential storage (or memory only); raw typed text and private window titles are never logged; images remain in memory unless opted in; persisted records auto-clean after 7 days.

## Code Signing & Distribution Notes

- **Windows**: Unpackaged local builds run directly via `.venv`. PyInstaller builds (`dist\FounderDesktop\FounderDesktop.exe`) are unsigned and may trigger Windows SmartScreen warnings if shared across machines. Production distribution should use an Authenticode code-signing certificate (`signtool`).
- **macOS**: Requires Developer ID signing, Hardened Runtime, notarization, and clear TCC usage descriptions for Screen Recording and Accessibility so permission grants persist across updates.

## Uninstall & Permission Revocation

1. Close `FounderDesktop`.
2. Open **Permissions & Gemini** → click **Clear Key** (or remove `FounderDesktop.Gemini` in Windows Credential Manager / macOS Keychain).
3. Delete local run history at `%LOCALAPPDATA%\FounderDesktop` (Windows) or `~/Library/Application Support/FounderDesktop` (macOS).
4. Delete this project directory (including `.venv`, `build`, `dist`).
5. *(Optional)* Uninstall Python 3.12 with `winget uninstall --id Python.Python.3.12 -e`.
6. See [PERMISSION_CHECKLIST.md](PERMISSION_CHECKLIST.md) for revoking OS capture/accessibility permissions.

## Platform Status & Limitations

- **Windows 11 x64**: Built, unit-tested, smoke-tested, and packaged with PyInstaller.
- **macOS (Apple Silicon / Intel)**: Adapter and zsh scripts are included, **marked untested until run on native macOS**. `ScreenCaptureKit` async screenshot bridge requires native macOS verification.
- **Elevated / UAC / protected windows**: Intentionally blocked at normal user privilege; complete those steps manually.
- **Live Gemini end-to-end run**: Requires the user to enter their own Gemini API key into the app's Credential Manager UI (never pasted in chat or stored in source control).
