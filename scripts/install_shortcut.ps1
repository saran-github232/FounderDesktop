# Creates Desktop, Start Menu (with global Ctrl+Shift+Space launch hotkey), and optional Startup shortcuts.
param(
    [switch]$EnableStartup,
    [switch]$DisableStartup
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $root "dist\FounderDesktop\FounderDesktop.exe"
$icon = Join-Path $root "app\assets\founderdesktop.ico"

if (-not (Test-Path $exe)) {
    Write-Error "Packaged executable not found at $exe. Build with PyInstaller first."
    exit 1
}

$wsh = New-Object -ComObject WScript.Shell

$desktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "FounderDesktop.lnk"
$startMenuLnk = Join-Path ([Environment]::GetFolderPath("Programs")) "FounderDesktop.lnk"
$startupLnk = Join-Path ([Environment]::GetFolderPath("Startup")) "FounderDesktop.lnk"

foreach ($lnkPath in @($desktopLnk, $startMenuLnk)) {
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = $exe
    $sc.WorkingDirectory = Split-Path -Parent $exe
    if (Test-Path $icon) {
        $sc.IconLocation = $icon
    }
    $sc.Description = "FounderDesktop - Gemini-only voice and desktop assistant (Ctrl+Shift+Space)"
    # Bind Windows-level launch hotkey on Start Menu shortcut so Ctrl+Shift+Space can start the app!
    if ($lnkPath -eq $startMenuLnk) {
        $sc.Hotkey = "Ctrl+Shift+Space"
    }
    $sc.Save()
    Write-Host "Shortcut created: $lnkPath"
}

if ($EnableStartup) {
    $sc = $wsh.CreateShortcut($startupLnk)
    $sc.TargetPath = $exe
    $sc.Arguments = "--background"
    $sc.WorkingDirectory = Split-Path -Parent $exe
    if (Test-Path $icon) {
        $sc.IconLocation = $icon
    }
    $sc.Description = "FounderDesktop background tray listener (Ctrl+Shift+Space)"
    $sc.Save()
    Write-Host "Startup background shortcut enabled: $startupLnk"
}

if ($DisableStartup -and (Test-Path $startupLnk)) {
    Remove-Item $startupLnk -Force
    Write-Host "Startup background shortcut removed: $startupLnk"
}
