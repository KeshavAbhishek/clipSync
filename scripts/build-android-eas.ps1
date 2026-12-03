$ErrorActionPreference = "Stop"
$MobileRoot = Resolve-Path (Join-Path $PSScriptRoot "..\Mobile")
Set-Location $MobileRoot

Write-Host "Checking Expo EAS login status..."
npx --yes eas-cli whoami
if ($LASTEXITCODE -ne 0) {
    Write-Host "Please log in to your Expo account (free at expo.dev):"
    npx --yes eas-cli login
    if ($LASTEXITCODE -ne 0) {
        throw "Expo login failed."
    }
}

Write-Host "Starting EAS Android APK cloud build (preview profile)..."
npx --yes eas-cli build -p android --profile preview
