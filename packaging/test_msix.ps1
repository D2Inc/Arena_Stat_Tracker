# Install the Store package for real on a throwaway Windows build machine and check that it runs.
# It signs a copy with a temporary certificate, so only run it on CI: it needs admin rights and
# trusts that certificate machine-wide. The .msix that goes to the Store stays unsigned.
$ErrorActionPreference = "Stop"
if (-not $env:CI) { throw "Only for the build machine: this trusts a temporary certificate." }
Set-Location (Split-Path $PSScriptRoot -Parent)
$msix = Get-Item packaging\Output\*.msix | Select-Object -First 1
$copy = Join-Path $env:RUNNER_TEMP "store-test.msix"
Copy-Item $msix.FullName $copy -Force
[xml]$manifest = Get-Content packaging\msix\AppxManifest.xml -Raw
$publisher = $manifest.Package.Identity.Publisher
$name = $manifest.Package.Identity.Name

$cert = New-SelfSignedCertificate -Type Custom -Subject $publisher -KeyUsage DigitalSignature `
    -CertStoreLocation Cert:\CurrentUser\My -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3", "2.5.29.19={text}")
$cer = Join-Path $env:RUNNER_TEMP "store-test.cer"
Export-Certificate -Cert $cert -FilePath $cer | Out-Null
Import-Certificate -FilePath $cer -CertStoreLocation Cert:\LocalMachine\TrustedPeople | Out-Null
$signtool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" |
    Sort-Object FullName -Descending | Select-Object -First 1
& $signtool.FullName sign /fd SHA256 /sha1 $cert.Thumbprint $copy
if ($LASTEXITCODE -ne 0) { throw "signtool failed" }

# Stats left by the regular installer, which the Store version should copy and leave alone.
$regular = Join-Path $env:LOCALAPPDATA "ArenaStatTracker"
New-Item -ItemType Directory "$regular\tracker" -Force | Out-Null
Set-Content "$regular\tracker\deck_styles.json" '{"Test deck": "control"}'
$before = @(Get-ChildItem $regular -Recurse -File).Count

Add-AppxPackage $copy
$pkg = Get-AppxPackage $name
if (-not $pkg) { throw "the package didn't install" }
Write-Host "Installed $($pkg.PackageFullName)"
$data = Join-Path $env:LOCALAPPDATA "Packages\$($pkg.PackageFamilyName)\LocalState\ArenaStatTracker"
$page = "$data\tracker\dashboard.html"

Start-Process explorer.exe "shell:AppsFolder\$($pkg.PackageFamilyName)!ArenaStatTracker"
for ($i = 0; $i -lt 60 -and -not (Test-Path $page); $i++) { Start-Sleep 1 }
$running = @(Get-Process ArenaStatTracker -ErrorAction SilentlyContinue)
Write-Host "Processes: $($running.Count)"
if (Test-Path $data) { Get-ChildItem $data -Recurse -File | ForEach-Object { Write-Host "  $($_.FullName) $($_.Length)" } }
Get-Content "$data\tracker.log", "$data\watch.log" -ErrorAction SilentlyContinue
if ($running.Count -lt 2) { throw "expected the window and its watcher to be running" }
if (-not (Test-Path $page)) { throw "other programs can't see the stats page at $page" }
if (-not (Test-Path "$data\tracker\deck_styles.json")) { throw "the regular version's stats weren't copied" }
if (@(Get-ChildItem $regular -Recurse -File).Count -ne $before) { throw "the regular version's folder changed" }
$running | Stop-Process -Force
Start-Sleep 2
Remove-AppxPackage $pkg.PackageFullName
if (Test-Path $page) { Write-Host "Note: the data folder is still there after uninstall" } else { Write-Host "Uninstall removed the app's data" }
Write-Host "Store package test passed"
