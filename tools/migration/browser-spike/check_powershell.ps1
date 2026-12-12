$ErrorActionPreference = 'Stop'
foreach ($name in @('run-reader.ps1','verify_package.ps1')) {
    $tokens = $null
    $errors = $null
    $path = Join-Path $PSScriptRoot $name
    $null = [System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
    if ($errors.Count -gt 0) {
        $errors | ForEach-Object { Write-Host "$($name): $($_.Message)" }
        throw "Invalid PowerShell: $name"
    }
    Write-Host "PASS syntax: $name"
}
