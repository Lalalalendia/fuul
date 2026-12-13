param([Parameter(Mandatory=$true)][string]$Package)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$root = (Resolve-Path -LiteralPath $Package).Path
$launcher = Join-Path $root 'run-reader.ps1'
$pwsh = (Get-Process -Id $PID).Path
function Test-Manifest([bool]$ShouldPass) {
    & $pwsh -NoLogo -NoProfile -File $launcher -VerifyOnly
    $passed = $LASTEXITCODE -eq 0
    if ($passed -ne $ShouldPass) { throw "Unexpected manifest verification result; expected pass=$ShouldPass" }
}
Test-Manifest $true
$file = Join-Path $root 'README.md'
$original = [IO.File]::ReadAllBytes($file)
try {
    $changed = $original.Clone()
    $changed[0] = $changed[0] -bxor 1
    [IO.File]::WriteAllBytes($file, $changed)
    Test-Manifest $false
} finally {
    [IO.File]::WriteAllBytes($file, $original)
}
$extra = Join-Path $root 'unlisted-fixture.txt'
try {
    [IO.File]::WriteAllText($extra, 'unexpected file fixture')
    Test-Manifest $false
} finally {
    Remove-Item -LiteralPath $extra -Force -ErrorAction SilentlyContinue
}
Test-Manifest $true
Write-Host 'PASS PowerShell manifest: clean, tampered, extra file, restored'
