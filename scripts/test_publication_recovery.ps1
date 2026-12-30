$ErrorActionPreference = 'Stop'
$path = Join-Path $PSScriptRoot 'update_strategy_card_independent.ps1'
$tokens = $null
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw $errors[0] }
foreach ($name in 'Wait-ForWorkflowRun','Test-DeploymentIncludesCommit','Wait-ForPages') {
    $node = $ast.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name },$true)
    . ([scriptblock]::Create($node.Extent.Text))
}
$gh = 'mock'; $repo = 'test/dashboard'
function Start-Sleep { param($Seconds) }
function Invoke-NativeQuiet([scriptblock]$Action) {
    $script:calls++
    if ($script:calls -gt 400) { throw 'Unexpected polling loop' }
    $cmd = $Action.ToString()
    if ($cmd -match 'actions/runs') {
        if ($script:calls -eq 1) { return @{ExitCode=1} }
        if ($script:calls -le 385) { return @{ExitCode=0;Output='{"status":"in_progress"}'} }
        return @{ExitCode=0;Output='{"status":"completed","conclusion":"success"}'}
    }
    if ($cmd -match 'compare/') { return @{ExitCode=0;Output=$script:comparison} }
    if ($cmd -match 'POST') { $script:rebuilds++; return @{ExitCode=0} }
    $status = if ($script:calls -le 3) { 'errored' } else { 'built' }
    return @{ExitCode=0;Output=(@{commit=$script:deployed;status=$status} | ConvertTo-Json -Compress)}
}
$script:calls = 0
if ((Wait-ForWorkflowRun '123').conclusion -ne 'success') { throw 'Delayed workflow did not recover' }
$sha = 'a' * 40
$script:deployed = 'b' * 40
foreach ($script:comparison in @('behind','diverged','ahead')) {
    if ((Test-DeploymentIncludesCommit $sha $script:deployed) -ne ($script:comparison -eq 'ahead')) { throw 'Bad ancestry check' }
}
if (-not (Test-DeploymentIncludesCommit $sha $sha)) { throw 'Exact build rejected' }
$script:calls = 0
$script:rebuilds = 0
Wait-ForPages $sha
if ($script:rebuilds -ne 1) { throw 'Expected exactly one rebuild request' }
Write-Host 'PASS: delayed workflow, transient lookup, exact and descendant deployments, stale build rejection, one rebuild'
