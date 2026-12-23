# Creates Desktop and Start Menu shortcuts for the standalone FounderDesktop desktop app.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $root "dist\FounderDesktop\FounderDesktop.exe"
$icon = Join-Path $root "app\assets\founderdesktop.ico"

if (-not (Test-Path $exe)) {
    Write-Error "Packaged executable not found at $exe. Build with PyInstaller first."
    exit 1
}

$wsh = New-Object -ComObject WScript.Shell
$targets = @(
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "FounderDesktop.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Programs")) "FounderDesktop.lnk")
)

foreach ($lnkPath in $targets) {
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = $exe
    $sc.WorkingDirectory = Split-Path -Parent $exe
    if (Test-Path $icon) {
        $sc.IconLocation = $icon
    }
    $sc.Description = "FounderDesktop - Gemini-only voice and desktop assistant (Ctrl+Shift+Space)"
    $sc.Save()
    Write-Host "Shortcut created: $lnkPath"
}
