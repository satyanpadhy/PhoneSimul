# PhoneSimul test menu: starts the local test PBX and runs common checks by number.
# Started by "PhoneSimul Test Menu.cmd" in the project folder (double-click it).
#
#   menu.ps1               interactive menu
#   menu.ps1 -Run 1,4,5    run those checks without the menu; exit code = number of failures
param([string[]]$Run)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root
if (-not $Run) { $Host.UI.RawUI.WindowTitle = "PhoneSimul test menu" }

$exe = Join-Path $Root ".venv\Scripts\phonesimul.exe"
$py = Join-Path $Root ".venv\Scripts\python.exe"

function Stop-WithMessage([string]$Message) {
    Write-Host $Message -ForegroundColor Red
    if (-not $Run) { Read-Host "Press Enter to close" | Out-Null }
    exit 1
}

function Read-Answer([string]$Prompt) {
    $answer = Read-Host $Prompt
    if ($null -eq $answer) { exit 0 }   # input closed
    return $answer.Trim()
}

if (-not (Test-Path $exe)) { Stop-WithMessage "PhoneSimul is not installed in .venv. See docs\installation.md." }
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Stop-WithMessage "WSL is not installed. Run 'wsl --install -d Ubuntu' once (needs a restart)."
}

Write-Host "Starting the test PBX (Asterisk in WSL)..." -ForegroundColor Cyan
try {
    . (Join-Path $PSScriptRoot "start-test-pbx.ps1")
} catch {
    Stop-WithMessage "Could not start the test PBX: $_"
}
$cfg = "configs\test_pbx.yaml"
$ip = ((wsl.exe -d Ubuntu -e hostname -I).Trim() -split "\s+")[0]

function Show-Result([int]$Code) {
    if ($Code -eq 0) { Write-Host "`nResult: OK" -ForegroundColor Green }
    else { Write-Host "`nResult: FAILED (exit code $Code)" -ForegroundColor Red }
    return $Code
}

function Invoke-PhoneSimul([string[]]$Arguments) {
    Write-Host ""
    Write-Host "> phonesimul $($Arguments -join ' ')" -ForegroundColor DarkGray
    & $exe @Arguments | Out-Host   # keep its output on screen, out of the return value
    return Show-Result $LASTEXITCODE
}

# Runs one menu choice; returns its exit code (0 = OK)
function Invoke-Choice([string]$Choice) {
    switch ($Choice) {
        "1" { return Invoke-PhoneSimul @("-c", $cfg, "register") }
        "2" { return Invoke-PhoneSimul @("-c", $cfg, "call", "700", "-d", "8", "--dtmf", "1", "--dtmf-delay", "6") }
        "3" { return Invoke-PhoneSimul @("-c", $cfg, "call", "601", "-d", "20") }   # 600 has a 22 s prompt first
        "4" { return Invoke-PhoneSimul @("-c", $cfg, "call", "486", "--expect-code", "486", "--no-audio") }
        "5" { return Invoke-PhoneSimul @("-q", "-c", $cfg, "scenario", "scenarios\test-pbx") }
        "6" { return Invoke-PhoneSimul @("-q", "-c", $cfg, "loadtest", "800", "-a", "1001", "--rate", "5",
                                         "--max-calls", "50", "--hold", "5", "--progress-interval", "5",
                                         "--min-success-rate", "99") }
        "7" {
            $env:PHONESIMUL_IT_CONFIG = (Resolve-Path $cfg).Path
            $env:PHONESIMUL_IT_TARGET = "sip:600@$ip"
            $env:PHONESIMUL_IT_BUSY = "sip:486@$ip"
            Write-Host ""
            Write-Host "> pytest tests\integration" -ForegroundColor DarkGray
            & $py -m pytest tests\integration -v -p no:cacheprovider | Out-Host
            return Show-Result $LASTEXITCODE
        }
        "8" {
            $number = Read-Answer "Number to call (e.g. 700, 600, 1002)"
            if (-not $number) { return 0 }
            $secs = Read-Answer "Seconds to stay connected [20]"
            if (-not $secs) { $secs = "20" }
            $digits = Read-Answer "DTMF digits to send after 5 s (empty = none)"
            $callArgs = @("-c", $cfg, "call", $number, "-d", $secs)
            if ($digits) { $callArgs += @("--dtmf", $digits, "--dtmf-delay", "5") }
            return Invoke-PhoneSimul $callArgs
        }
        "9" {
            Start-Process -FilePath $exe -ArgumentList "-c", $cfg -WorkingDirectory $Root
            Write-Host "The PhoneSimul window is opening (accounts 1001 and 1002 register automatically)."
            return 0
        }
        "A" {
            $failed = 0
            foreach ($c in "1", "4", "5", "6", "7") { if ((Invoke-Choice $c) -ne 0) { $failed++ } }
            Write-Host ""
            if ($failed -eq 0) { Write-Host "All quick checks passed." -ForegroundColor Green }
            else { Write-Host "$failed quick check(s) failed." -ForegroundColor Red }
            return $failed
        }
        default { Write-Host "Unknown choice: $Choice" -ForegroundColor Yellow; return 1 }
    }
}

if ($Run) {
    $Run = $Run -split ","   # powershell -File passes "-Run 1,4,5" as one string
    $failures = 0
    foreach ($c in $Run) { if ((Invoke-Choice $c.Trim().ToUpper()) -ne 0) { $failures++ } }
    exit $failures
}

while ($true) {
    Write-Host ""
    Write-Host "==================== PhoneSimul test menu ====================" -ForegroundColor Cyan
    Write-Host " Test PBX: sip:$ip   (extensions 1001 and 1002)"
    Write-Host ""
    Write-Host "  1  Register both extensions"
    Write-Host "  2  Call the IVR (700) and press 1 - you hear it on your speakers/headset"
    Write-Host "  3  Echo test (601) for 20 s - speak and hear yourself"
    Write-Host "  4  Busy test (486) - expects 486 Busy Here"
    Write-Host "  5  Automated scenarios: IVR, echo audio and hold (no sound)"
    Write-Host "  6  Load test: 50 calls through the PBX"
    Write-Host "  7  Run the integration tests"
    Write-Host "  8  Call any number..."
    Write-Host "  9  Open the PhoneSimul window (GUI) with the test PBX"
    Write-Host "  A  Run all quick checks (1, 4, 5, 6, 7) - no sound"
    Write-Host "  S  Stop the test PBX and exit"
    Write-Host "  Q  Exit (the test PBX keeps running)"
    Write-Host ""
    $choice = (Read-Answer "Choose").ToUpper()
    if ($choice -eq "Q") { exit 0 }
    if ($choice -eq "S") {
        . (Join-Path $PSScriptRoot "start-test-pbx.ps1") -Stop
        Start-Sleep -Seconds 2
        exit 0
    }
    if (-not $choice) { continue }
    [void](Invoke-Choice $choice)
    if ($choice -ne "9") { Read-Answer "`nPress Enter to return to the menu" | Out-Null }
}
