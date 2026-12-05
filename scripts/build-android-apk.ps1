param(
    [string]$Arch = "arm64-v8a"
)

$ErrorActionPreference = "Stop"
$MobileRoot = Resolve-Path (Join-Path $PSScriptRoot "..\Mobile")
Set-Location $MobileRoot

$sdk = $env:ANDROID_HOME
if (-not $sdk) { $sdk = $env:ANDROID_SDK_ROOT }
if (-not $sdk -and (Test-Path "$env:LOCALAPPDATA\Android\Sdk")) { $sdk = "$env:LOCALAPPDATA\Android\Sdk" }
if (-not $sdk -and (Test-Path "C:\Android\Sdk")) { $sdk = "C:\Android\Sdk" }

if (-not $sdk -or -not (Test-Path $sdk)) {
    throw "Android SDK not found. Install Android SDK into C:\Android\Sdk (or set ANDROID_HOME) and re-run."
}

$env:ANDROID_HOME = $sdk
$env:ANDROID_SDK_ROOT = $sdk
$env:EXPO_NO_TELEMETRY = "1"
if (-not $env:GRADLE_OPTS) {
    $env:GRADLE_OPTS = "-Djava.net.preferIPv4Stack=true"
} elseif ($env:GRADLE_OPTS -notmatch "preferIPv4Stack") {
    $env:GRADLE_OPTS = "$($env:GRADLE_OPTS) -Djava.net.preferIPv4Stack=true"
}

if (Test-Path ".\android\gradlew.bat") {
    Write-Host "Applying Expo config plugins to the existing Android project..."
    @'
const { getConfig } = require('@expo/config');
const { compileModsAsync } = require('@expo/config-plugins');
const { getPrebuildConfigAsync } = require('@expo/prebuild-config');
const projectRoot = process.cwd();
const platforms = ['android'];
const packageName = getConfig(projectRoot).exp.android.package;
getPrebuildConfigAsync(projectRoot, { platforms, packageName })
  .then(({ exp }) => compileModsAsync(exp, { projectRoot, platforms }))
  .catch((error) => { console.error(error); process.exitCode = 1; });
'@ | & node
    if ($LASTEXITCODE -ne 0) { throw "Expo config plugins failed." }
} else {
    Write-Host "Generating native Android project via Expo prebuild..."
    & .\node_modules\.bin\expo.cmd prebuild --platform android --no-install
    if ($LASTEXITCODE -ne 0) { throw "Expo prebuild failed." }
}

$gradleDistDir = Join-Path $MobileRoot ".gradle-dist"
$gradleZip = Join-Path $gradleDistDir "gradle-8.10.2-bin.zip"
if (-not (Test-Path $gradleZip) -or (Get-Item $gradleZip).Length -lt 100000000) {
    New-Item -ItemType Directory -Force -Path $gradleDistDir | Out-Null
    Write-Host "Downloading Gradle 8.10.2 via curl..."
    & curl.exe -L --retry 3 --connect-timeout 20 -o $gradleZip "https://services.gradle.org/distributions/gradle-8.10.2-bin.zip"
    if ($LASTEXITCODE -ne 0) { throw "Failed to download Gradle 8.10.2." }
}

$wrapperProps = Join-Path $MobileRoot "android\gradle\wrapper\gradle-wrapper.properties"
if (Test-Path $wrapperProps) {
    $localFileUri = ([System.Uri]$gradleZip).AbsoluteUri -replace "^file:///", "file\:///"
    $lines = Get-Content $wrapperProps | ForEach-Object {
        if ($_ -match "^distributionUrl=") { "distributionUrl=$localFileUri" }
        elseif ($_ -match "^networkTimeout=") { "networkTimeout=120000" }
        else { $_ }
    }
    Set-Content -Path $wrapperProps -Value $lines -Encoding ASCII
}

Push-Location ".\android"
try {
    Write-Host "Building Release APK ($Arch)..."
    & .\gradlew.bat assembleRelease "-PreactNativeArchitectures=$Arch"
    if ($LASTEXITCODE -ne 0) { throw "Gradle assembleRelease failed." }
} finally {
    Pop-Location
}

$apkSrc = ".\android\app\build\outputs\apk\release\app-release.apk"
if (-not (Test-Path $apkSrc)) {
    throw "Expected APK not found at $apkSrc"
}

New-Item -ItemType Directory -Force -Path ".\dist" | Out-Null
Copy-Item -Force $apkSrc ".\dist\ClipSync.apk"
Write-Host "Built: $MobileRoot\dist\ClipSync.apk"
