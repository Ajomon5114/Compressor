# Build portable Windows LightByte.exe using PyInstaller
$ErrorActionPreference = "Stop"
python -m PyInstaller --noconfirm --clean LightByte.spec
Get-Item dist\LightByte.exe | Select-Object FullName, @{Name="SizeMB";Expression={[math]::Round($_.Length / 1MB, 2)}}
