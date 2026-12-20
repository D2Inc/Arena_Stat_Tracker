# Build MTGBotTracker.exe and the installer on Windows (the GitHub workflow runs the same steps).
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# Needs Python 3.10+, Inno Setup 6 (iscc.exe) and the MSVC build tools (to compile PyInstaller's
# bootloader). Output: packaging\Output\MTGBotTracker-Setup-<version>.exe plus SHA256SUMS.txt
#
# To cut antivirus false positives:
# - PyInstaller's bootloader is compiled here from source, not the prebuilt one shipped on PyPI
#   (that exact binary is shared by malware packed with PyInstaller, so scanners flag it);
# - no UPX compression (packed executables look suspicious);
# - one-folder build (no self-extracting one-file exe) with a version resource.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
python -m pip install --upgrade pip wheel setuptools
$env:PYINSTALLER_COMPILE_BOOTLOADER = "1"
python -m pip install --force-reinstall --no-binary pyinstaller "pyinstaller>=6.11,<7"
python -m pip install .
$version = (python -c "import tomllib;print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")
python -m PyInstaller --noconfirm --clean --windowed --noupx --name MTGBotTracker `
    --version-file packaging\version_info.txt `
    --collect-submodules mtgbot --collect-data mtgbot `
    --distpath packaging\dist --workpath packaging\build packaging\tracker_entry.py
$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) { $iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
& $iscc "/DAppVersion=$version" packaging\installer.iss
$setup = Get-ChildItem packaging\Output\*.exe | Select-Object -First 1
$exe = Get-Item packaging\dist\MTGBotTracker\MTGBotTracker.exe
($setup, $exe) | ForEach-Object { "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $_.Name } |
    Set-Content packaging\Output\SHA256SUMS.txt
Get-Content packaging\Output\SHA256SUMS.txt
