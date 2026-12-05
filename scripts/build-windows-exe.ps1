$ErrorActionPreference = "Stop"
$LaptopRoot = Resolve-Path (Join-Path $PSScriptRoot "..\Laptop")
Set-Location $LaptopRoot

$PyInstaller = Join-Path $LaptopRoot ".venv\Scripts\pyinstaller.exe"
if (-not (Test-Path $PyInstaller)) {
    throw "PyInstaller not found at $PyInstaller"
}

& $PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name ClipSync `
    --specpath "build" `
    --icon "$LaptopRoot\assets\icon.ico" `
    --add-data "$LaptopRoot\web;web" `
    --add-data "$LaptopRoot\assets;assets" `
    --collect-all customtkinter `
    --hidden-import pystray._win32 `
    --hidden-import uvicorn.logging `
    --hidden-import uvicorn.loops.auto `
    --hidden-import uvicorn.protocols.http.auto `
    --hidden-import uvicorn.protocols.websockets.auto `
    --hidden-import uvicorn.lifespan.on `
    main.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE (close ClipSync.exe if it is currently running)."
}

Write-Host "Built: $LaptopRoot\dist\ClipSync.exe"
