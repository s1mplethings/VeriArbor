param(
    [string]$HostRoot = 'F:/CGKN-LeanLoop-V1-20261101',
    [string]$Python = 'D:/anaconda/python.exe',
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$HostArguments
)
$ErrorActionPreference = 'Stop'
$coreRoot = Split-Path $PSScriptRoot -Parent
$priorPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = "$coreRoot/src;$HostRoot" + $(if ($priorPythonPath) { ";$priorPythonPath" } else { '' })
    & $Python -c "import veriarbor,cgkn,sys; print('Core='+veriarbor.__file__+' Host='+cgkn.__file__,file=sys.stderr)"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $Python "$HostRoot/scripts/run_goal_driven.py" @HostArguments
    exit $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $priorPythonPath
}
