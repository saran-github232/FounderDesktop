# Permission Checklist & Revocation Guide

## Windows 11

| Permission / Control | Needed For | How to Check / Configure | How to Revoke |
| :--- | :--- | :--- | :--- |
| **Window Capture (`PrintWindow`)** | Client-only capture of ordinary non-elevated windows | Open **Permissions & Gemini** tab → **Test**. No admin rights required. | Close app or leave input disabled (Preview Mode). |
| **Input Control (`SendInput`)** | Single approved click, type, or scroll at normal user privilege | Check **Enable single-action approved input** only when ready. | Uncheck box, press **STOP**, or close app. |
| **Windows Credential Manager (`keyring`)** | Persisting Gemini API key securely | Verified automatically in **Permissions & Gemini** tab. | Click **Clear Key** in-app or delete `FounderDesktop.Gemini` under Credential Manager → Windows Credentials. |
| **Emergency Stop Hotkey (`Ctrl+Shift+F12`)** | Global immediate stop + held-input release | Verified in **Permissions & Gemini** → **Test**. Input stays disabled if registration fails. | Unregisters automatically on app close. |
| **Artifact Storage** | Sanitized timeline records (7-day cleanup) | `%LOCALAPPDATA%\FounderDesktop\runs` | **Artifacts** tab → **Clear History**, or delete the folder. |

> Elevated windows, UAC prompts, and lock/protected screens are intentionally blocked. Never run this assistant as Administrator to bypass UIPI.

## macOS (Untested on This Host)

| Permission / Control | System Settings Path | Notes |
| :--- | :--- | :--- |
| **Screen Recording** | `System Settings > Privacy & Security > Screen & System Audio Recording` | Enable the actual requesting app (e.g., `Python`, `FounderDesktop.app`, or terminal) and reopen the app. Toggle off to revoke. |
| **Accessibility** | `System Settings > Privacy & Security > Accessibility` | Enable the actual requesting app and reopen. Toggle off to revoke. |
| **macOS Keychain** | Keychain Access (`FounderDesktop.Gemini`) | Use **Clear Key** in-app or delete the Keychain entry to revoke. |
| **Artifact Storage** | `~/Library/Application Support/FounderDesktop/runs` | Clear in **Artifacts** tab or delete folder. |
