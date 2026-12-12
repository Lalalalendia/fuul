param(
    [string]$Url,
    [switch]$VerifyOnly
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$manifest = Get-Content -LiteralPath (Join-Path $root 'manifest.json') -Raw | ConvertFrom-Json
if ($manifest.schema -ne 1) { throw 'Unknown package manifest schema' }
foreach ($entry in $manifest.files) {
    $relative = [string]$entry.path
    if ([IO.Path]::IsPathRooted($relative) -or $relative -match '(^|/)\.\.(/|$)' -or $relative.Contains('\')) {
        throw 'Invalid manifest path'
    }
    $file = Join-Path $root $relative
    $item = Get-Item -LiteralPath $file
    if ($item.PSIsContainer -or $item.Length -ne $entry.bytes) { throw "File size mismatch: $relative" }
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
