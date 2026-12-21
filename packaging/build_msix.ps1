# Build the Microsoft Store package (MSIX) from the app build.ps1 made.
#   powershell -ExecutionPolicy Bypass -File packaging\build_msix.ps1
# Needs packaging\dist\ArenaStatTracker (run build.ps1 first) and the Windows SDK (makeappx.exe).
# Output: packaging\Output\ArenaStatTracker-<version>.msix, unsigned: the Store signs it after
# certification. Upload it in Partner Center > Arena Stat Tracker > Packages.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$version = (python -c "import arena_stat_tracker;print(arena_stat_tracker.__version__)")
$parts = $version.Split('.')
# The Store wants four numbers and the last one must be 0.
$msixVersion = (($parts + @('0', '0', '0'))[0..2] -join '.') + '.0'
$stage = "packaging\msix-stage"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory $stage | Out-Null
Copy-Item packaging\dist\ArenaStatTracker "$stage\ArenaStatTracker" -Recurse
# Tells the app it is the Store version: no GitHub updates and no live deck guess (update.store_package).
Set-Content "$stage\ArenaStatTracker\STORE_PACKAGE" "Microsoft Store version"
Copy-Item packaging\msix\Assets "$stage\Assets" -Recurse
$manifest = (Get-Content packaging\msix\AppxManifest.xml -Raw).Replace('Version="0.0.0.0"', "Version=""$msixVersion""")
[IO.File]::WriteAllText((Join-Path $PWD "$stage\AppxManifest.xml"), $manifest)
$makeappx = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\makeappx.exe" |
    Sort-Object FullName -Descending | Select-Object -First 1
if (-not $makeappx) { throw "makeappx.exe not found: install the Windows 10/11 SDK" }
New-Item -ItemType Directory packaging\Output -Force | Out-Null
$out = "packaging\Output\ArenaStatTracker-$version.msix"
& $makeappx.FullName pack /d $stage /p $out /o
if ($LASTEXITCODE -ne 0) { throw "makeappx failed" }
Write-Host "Store package: $out (MSIX version $msixVersion)"
