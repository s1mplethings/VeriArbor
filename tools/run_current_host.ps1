param(
    [string]$Python = 'python',
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Arguments
)
$ErrorActionPreference = 'Stop'
& $Python -X utf8 -m veriarbor @Arguments
exit $LASTEXITCODE
