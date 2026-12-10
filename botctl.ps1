# Rust bot control: start | stop | restart | status | login
param([Parameter(Mandatory = $true)][ValidateSet('start', 'stop', 'restart', 'status', 'login')][string]$Action)

$BotDir = $PSScriptRoot
$PidFile = Join-Path $BotDir 'bot.pid'
$Python = Join-Path $BotDir '.venv\Scripts\python.exe'

function Get-BotProcess {
    if (-not (Test-Path $PidFile)) { return $null }
    $botPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if (-not $botPid) { return $null }
    $p = Get-Process -Id ([int]$botPid) -ErrorAction SilentlyContinue
    if ($p -and $p.ProcessName -like 'python*') { return $p }
    Remove-Item $PidFile -ErrorAction SilentlyContinue   # stale file from a crash
    return $null
}

function Start-Bot {
    if (Get-BotProcess) {
        Write-Host 'The bot is already running. (Use Restart Bot to restart it.)' -ForegroundColor Yellow
        return
    }
    # Own window so you can see the log. Closing that window also stops the bot.
    Start-Process -FilePath 'cmd.exe' -WorkingDirectory $BotDir `
        -ArgumentList '/k', "title Rust Bot (close this window to stop the bot) && `"$Python`" watchdog.py"
    for ($i = 0; $i -lt 20 -and -not (Get-BotProcess); $i++) { Start-Sleep -Milliseconds 500 }
    if (Get-BotProcess) { Write-Host 'Bot started. Its log is in the "Rust Bot" window.' -ForegroundColor Green }
    else { Write-Host 'Bot did not start - check the "Rust Bot" window for an error.' -ForegroundColor Red }
}

function Stop-Bot {
    $p = Get-BotProcess
    if (-not $p) { Write-Host 'The bot is not running.' -ForegroundColor Yellow; return }
    # Also close the "Rust Bot" window (cmd.exe) and the venv launcher that started it.
    $procs = Get-CimInstance Win32_Process
    $chain = @($p.Id)
    $cur = $procs | Where-Object ProcessId -eq $p.Id
    while ($cur -and $cur.ParentProcessId) {
        $parent = $procs | Where-Object ProcessId -eq $cur.ParentProcessId
        if (-not $parent -or $parent.Name -notin @('python.exe', 'cmd.exe')) { break }
        if ($parent.Name -eq 'cmd.exe' -and $parent.CommandLine -notlike '*Rust Bot*') { break }
        $chain += $parent.ProcessId
        $cur = $parent
    }
    foreach ($id in $chain) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
    Remove-Item $PidFile -ErrorAction SilentlyContinue
    Write-Host 'Bot stopped.' -ForegroundColor Green
}

if (-not (Test-Path $Python)) {
    Write-Host 'The bot is not installed yet - double-click install.bat first.' -ForegroundColor Red
    exit 1
}

switch ($Action) {
    'start'   { Start-Bot }
    'stop'    { Stop-Bot }
    'restart' { Stop-Bot; Start-Sleep -Seconds 2; Start-Bot }
    'status'  {
        $p = Get-BotProcess
        if ($p) { Write-Host "The bot is RUNNING (since $($p.StartTime))." -ForegroundColor Green }
        else { Write-Host 'The bot is NOT running.' -ForegroundColor Yellow }
    }
    'login'   {
        $wasRunning = [bool](Get-BotProcess)
        Stop-Bot
        Push-Location $BotDir
        & $Python setup_pairing.py
        Pop-Location
        if ($LASTEXITCODE -eq 0) { Write-Host ''; Start-Bot }
        elseif ($wasRunning) { Write-Host 'Login failed - bot left stopped.' -ForegroundColor Red }
    }
}
