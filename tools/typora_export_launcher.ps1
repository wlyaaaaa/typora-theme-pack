#Requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$InputPath,
    [Parameter(Mandatory)][ValidateSet('original','personal','company')][string]$Mode
)
$ErrorActionPreference = 'Stop'
$python = $env:TYPORA_THEME_PACK_PYTHON
if (-not ($python -and (Test-Path -LiteralPath $python -PathType Leaf))) {
    $root = Split-Path -Parent $PSScriptRoot
    $configPath = Join-Path $root '.typora-theme-pack.local.json'
    $python = $null
    if (Test-Path -LiteralPath $configPath -PathType Leaf) {
        $config = Get-Content -LiteralPath $configPath -Raw -Encoding utf8 | ConvertFrom-Json
        if ($config.python) {
            $candidate = [IO.Path]::GetFullPath($config.python, $root)
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { $python = $candidate }
        }
    }
}
$pythonArgs = @()
if (-not $python) {
    $py = Get-Command py -CommandType Application -ErrorAction SilentlyContinue
    if ($py) {
        $python = $py.Source
        $pythonArgs = @('-3')
    } else {
        $python = (Get-Command python -CommandType Application -ErrorAction Stop).Source
    }
}
$exporter = Join-Path $PSScriptRoot 'export_pdf.py'
& $python @pythonArgs -B -X utf8 $exporter --input $InputPath --mode $Mode
exit $LASTEXITCODE
