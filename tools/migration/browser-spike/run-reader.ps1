param(
    [string]$Url,
    [switch]$VerifyOnly
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$manifest = Get-Content -LiteralPath (Join-Path $root 'manifest.json') -Raw | ConvertFrom-Json
if ($manifest.schema -ne 1 -or $manifest.files.Count -eq 0) { throw 'Unknown or empty package manifest' }
$expected = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
foreach ($entry in $manifest.files) {
    $relative = [string]$entry.path
    if ([IO.Path]::IsPathRooted($relative) -or $relative -match '(^|/)\.\.(/|$)' -or $relative.Contains('\')) {
        throw 'Invalid manifest path'
    }
    if ([string]::IsNullOrWhiteSpace($relative) -or $relative.Contains(':') -or $relative -eq 'manifest.json' -or
        $relative -match '(^|/)\.(/|$)' -or $relative -match '(^|/)
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $entry.sha256) {
        throw "SHA256 mismatch: $relative"
    }
}
foreach ($required in @('playwright_read_chapter.exe','fuul-browser-spike.exe','driver/node.exe','driver/package/cli.js','build-info.json','run-reader.ps1','README.md')) {
    if (-not $expected.Contains($required)) { throw "Required package file not listed: $required" }
}
$prefix = $root.TrimEnd('\','/') + [IO.Path]::DirectorySeparatorChar
foreach ($item in Get-ChildItem -LiteralPath $root -Recurse -Force) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected reparse point: $($item.FullName)" }
    if ($item.PSIsContainer) { continue }
    $relative = $item.FullName.Substring($prefix.Length).Replace('\','/')
    if ($relative -ne 'manifest.json' -and -not $expected.Contains($relative)) {
        throw "Unexpected package file: $relative"
    }
}
Write-Host "Verified $($manifest.files.Count) packaged files."
if ($VerifyOnly) { exit 0 }
if ($Url -cnotmatch '^https://(www\.69shuba\.com|101kanshu\.com|101kks\.com)/txt/[0-9]{1,20}/[0-9]{1,20}\.html?$') {
    throw 'Specify one authorized public first-page chapter URL with -Url'
}
$confirmation = Read-Host 'Read this one public chapter in a temporary Chrome profile? Type YES to confirm'
if ($confirmation -cne 'YES') { exit 2 }
$env:PLAYWRIGHT_DRIVER_PATH = Join-Path $root 'driver'
foreach ($name in @('PLAYWRIGHT_NODE_EXE','PLAYWRIGHT_CLI_JS','NODE_OPTIONS','NODE_PATH')) {
    Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
}
& (Join-Path $root 'playwright_read_chapter.exe') (Join-Path $root 'fuul-browser-spike.exe') $Url '--allow-public-read'
exit $LASTEXITCODE
 -or
        $entry.sha256 -cnotmatch '^[0-9a-f]{64}
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $entry.sha256) {
        throw "SHA256 mismatch: $relative"
    }
}
Write-Host "Verified $($manifest.files.Count) packaged files."
if ($VerifyOnly) { exit 0 }
if ($Url -cnotmatch '^https://(www\.69shuba\.com|101kanshu\.com|101kks\.com)/txt/[0-9]{1,20}/[0-9]{1,20}\.html?$') {
    throw 'Specify one authorized public first-page chapter URL with -Url'
}
$confirmation = Read-Host 'Read this one public chapter in a temporary Chrome profile? Type YES to confirm'
if ($confirmation -cne 'YES') { exit 2 }
$env:PLAYWRIGHT_DRIVER_PATH = Join-Path $root 'driver'
foreach ($name in @('PLAYWRIGHT_NODE_EXE','PLAYWRIGHT_CLI_JS','NODE_OPTIONS','NODE_PATH')) {
    Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
}
& (Join-Path $root 'playwright_read_chapter.exe') (Join-Path $root 'fuul-browser-spike.exe') $Url '--allow-public-read'
exit $LASTEXITCODE
 -or $entry.bytes -lt 0 -or
        -not $expected.Add($relative)) {
        throw 'Invalid or duplicate manifest entry'
    }
    $file = Join-Path $root $relative
    $item = Get-Item -LiteralPath $file -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Length -ne $entry.bytes) { throw "File size or type mismatch: $relative" }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $entry.sha256) {
        throw "SHA256 mismatch: $relative"
    }
}
Write-Host "Verified $($manifest.files.Count) packaged files."
if ($VerifyOnly) { exit 0 }
if ($Url -cnotmatch '^https://(www\.69shuba\.com|101kanshu\.com|101kks\.com)/txt/[0-9]{1,20}/[0-9]{1,20}\.html?$') {
    throw 'Specify one authorized public first-page chapter URL with -Url'
}
$confirmation = Read-Host 'Read this one public chapter in a temporary Chrome profile? Type YES to confirm'
if ($confirmation -cne 'YES') { exit 2 }
$env:PLAYWRIGHT_DRIVER_PATH = Join-Path $root 'driver'
foreach ($name in @('PLAYWRIGHT_NODE_EXE','PLAYWRIGHT_CLI_JS','NODE_OPTIONS','NODE_PATH')) {
    Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
}
& (Join-Path $root 'playwright_read_chapter.exe') (Join-Path $root 'fuul-browser-spike.exe') $Url '--allow-public-read'
exit $LASTEXITCODE
