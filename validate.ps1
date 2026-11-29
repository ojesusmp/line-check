param([Parameter(Mandatory = $true)][string]$Path)
$text = [System.IO.File]::ReadAllText($Path)
$errors = $null
[void][System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$null, [ref]$errors)
if ($errors -and $errors.Count -gt 0) {
    $errors | ForEach-Object { $_.Message }
    exit 2  # exit 2 == parse error -> validate.py emits a block
}
exit 0
