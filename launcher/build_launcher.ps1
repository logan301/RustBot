# Builds "Start Rust Bot.exe" into the bot folder using the C# compiler that ships with Windows (.NET Framework 4).
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe' }
$out = Join-Path (Split-Path $PSScriptRoot -Parent) 'Start Rust Bot.exe'
& $csc /nologo /target:winexe /r:System.Windows.Forms.dll "/out:$out" (Join-Path $PSScriptRoot 'StartRustBot.cs')
if ($LASTEXITCODE -eq 0) { Write-Host "Built $out" -ForegroundColor Green }
