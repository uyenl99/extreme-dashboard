param(
    [switch]$NoPublish,
    [string]$TargetCheckout = ""
)

$ErrorActionPreference = "Stop"

$revMurphyRoot = "C:\junk\stocks\RevMurphy"
$backtestOutput = Join-Path $revMurphyRoot "output_long_only_5x0_100_no_cluster_next_open"
$dailyPriceRoot = Join-Path (Split-Path -Parent $revMurphyRoot) "shared_data\daily"
. (Join-Path $PSScriptRoot "automation_paths.ps1")
$workspaceRoot = Get-ExtremeDashboardAutomationWorkspaceRoot
$stateRoot = Get-ExtremeDashboardAutomationStateRoot
$checkout = if ($TargetCheckout) { $TargetCheckout } else { Join-Path $workspaceRoot "extreme-dashboard" }
$logDirectory = Join-Path $stateRoot "logs"
$python = Join-Path $revMurphyRoot ".venv\Scripts\python.exe"
$git = "C:\Users\uyenl\.cache\codex-runtimes\codex-primary-runtime\dependencies\native\git\cmd\git.exe"
$gh = "C:\Program Files\GitHub CLI\gh.exe"
$previewBranch = "automation/mean-reversion-daily-preview"
$today = Get-Date -Format "yyyy-MM-dd"
$modeTag = "long-only-5x0-no-cluster-moo-backtest"
$Publish = -not $NoPublish
$log = Join-Path $logDirectory "mean-reversion-$modeTag-$today.log"
$commandLog = Join-Path $logDirectory "mean-reversion-$modeTag-$today-commands.log"
$privateMemberRoot = Join-Path $stateRoot "member-pages"
$privateMeanReversionPage = Join-Path $privateMemberRoot "mean-reversion-members.html"

New-Item -ItemType Directory -Force -Path $stateRoot, $logDirectory, $privateMemberRoot | Out-Null
function Invoke-MeanPython {
    param([string]$Executable, [string[]]$Arguments, [string]$Stage)
    # Windows PowerShell 5 treats stderr as ErrorRecord objects. Drain the entire
    # stream, redact credentials, then check the native exit status.
    $ErrorActionPreference = 'Continue'
    if (-not (Test-Path -LiteralPath $Executable)) { throw "Missing Python for $Stage" }
    Write-Output "Mean Reversion - $Stage"
    & $Executable -u @Arguments 2>&1 | ForEach-Object {
        $_.ToString() -replace '(?i)(api[_-]?key|access_token|token)=([^&\s]+)', '$1=[redacted]'
    } | Tee-Object -FilePath $commandLog -Append -ErrorAction Stop
    $code = $LASTEXITCODE
    if ($code -ne 0) { throw "Mean Reversion $Stage failed (exit $code). See $commandLog" }
}

Start-Transcript -Path $log -Append

try {
    if (-not (Test-Path $python)) { throw "Python runtime not found: $python" }
    if (-not (Test-Path $git)) { throw "Git executable not found: $git" }
    if (-not (Test-Path $gh)) { throw "GitHub CLI not found: $gh" }
    if (-not (Test-Path $dailyPriceRoot)) { throw "Daily price cache not found: $dailyPriceRoot" }
    if (-not $env:POLYGON_API_KEY) {
        throw "POLYGON_API_KEY is not available to the scheduled task user."
    }

    if (-not $Publish -and -not $TargetCheckout) { throw "TargetCheckout is required when Publish is false." }
    if ($Publish -and -not (Test-Path (Join-Path $checkout ".git"))) {
        & $git clone "https://github.com/uyenl99/extreme-dashboard.git" $checkout
        if ($LASTEXITCODE -ne 0) { throw "Initial dashboard clone failed." }
    }

    if ($Publish) {
    & $git -C $checkout fetch origin main
    if ($LASTEXITCODE -ne 0) { throw "Could not fetch main." }
    & $git -C $checkout ls-remote --exit-code --heads origin $previewBranch | Out-Null
    if ($LASTEXITCODE -eq 0) {
        & $git -C $checkout fetch origin "+refs/heads/$previewBranch`:refs/remotes/origin/$previewBranch"
        if ($LASTEXITCODE -ne 0) { throw "Could not refresh the daily preview branch lease." }
    }
    elseif ($LASTEXITCODE -eq 2) {
        & $git -C $checkout update-ref -d "refs/remotes/origin/$previewBranch"
        Write-Output "Daily preview branch does not exist yet; it will be created from main."
    }
    else {
        throw "Could not query the daily preview branch."
    }
    & $git -C $checkout reset --hard origin/main
    if ($LASTEXITCODE -ne 0) { throw "Could not clean the disposable automation checkout." }
    & $git -C $checkout checkout -B $previewBranch origin/main
    if ($LASTEXITCODE -ne 0) { throw "Could not reset the daily preview branch." }
    }

    Push-Location $revMurphyRoot
    try {
        Invoke-MeanPython -Executable $python -Stage 'backtest' -Arguments @("main_long_short_next_open.py", '--end', $today, '--output-dir', $backtestOutput, '--no-force-final-exit', '--max-tickers', '0', '--long-positions', '5', '--long-only', '--long-gross-ratio', '1.0', '--max-per-cluster', '0')
    }
    finally { Pop-Location }

    Push-Location $checkout
    try {
        $memberPage = Join-Path $checkout "members.html"
        $nextOrders = Join-Path (Split-Path -Parent $privateMeanReversionPage) "mean-reversion-next-orders.json"
        $calendarPython = "C:\Users\uyenl\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
        $previousPythonPath = $env:PYTHONPATH
        try {
            $env:PYTHONPATH = "$checkout;C:\junk\stocks\HAA\.packages"
            Invoke-MeanPython -Executable $calendarPython -Stage 'next-session alerts' -Arguments @("mean_reversion_next_orders.py", '--source', $backtestOutput, '--price-source', $dailyPriceRoot, '--output', $nextOrders)
        }
        finally { $env:PYTHONPATH = $previousPythonPath }
        Invoke-MeanPython -Executable $python -Stage 'public page' -Arguments @("generate_mean_reversion_page.py", '--source', $backtestOutput, '--price-source', $dailyPriceRoot, '--output', "mean-reversion.html", '--audience', 'public', '--members-page', $memberPage)
        Invoke-MeanPython -Executable $python -Stage 'member page' -Arguments @("generate_mean_reversion_page.py", '--source', $backtestOutput, '--price-source', $dailyPriceRoot, '--next-orders', $nextOrders, '--output', $privateMeanReversionPage, '--audience', 'member', '--members-page', $memberPage)
        Write-Output "Private Mean Reversion member page: $privateMeanReversionPage"

        if (-not $Publish) {
            Write-Output "Mean Reversion files generated for the shared batch; publishing deferred."
            return
        }

        & $git add -- mean-reversion.html strategies.html members.html
        & $git diff --cached --quiet
        if ($LASTEXITCODE -eq 0) {
            Write-Output "No Mean Reversion website changes to publish."
            return
        }

        & $git config user.name "Extreme Dashboard Automation"
        & $git config user.email "uyenl99@users.noreply.github.com"
        & $git commit -m "Update Mean Reversion MOO backtest $today"
        if ($LASTEXITCODE -ne 0) { throw "Automated commit failed." }

        $unexpectedChanges = & $git status --porcelain
        if ($LASTEXITCODE -ne 0) { throw "Could not verify the automation checkout after commit." }
        if ($unexpectedChanges) {
            throw "Unexpected tracked or untracked files remain after the automated commit: $($unexpectedChanges -join ', ')"
        }

        & $git push --force-with-lease -u origin $previewBranch
        if ($LASTEXITCODE -ne 0) { throw "Could not push the daily preview branch." }

        $branchReady = $false
        for ($attempt = 1; $attempt -le 24 -and -not $branchReady; $attempt++) {
            $savedErrorActionPreference = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            $compareJson = & $gh api "repos/uyenl99/extreme-dashboard/compare/main...$previewBranch" 2>$null
            $compareExitCode = $LASTEXITCODE
            $ErrorActionPreference = $savedErrorActionPreference
            if ($compareExitCode -eq 0) {
                $comparison = $compareJson | ConvertFrom-Json
                $branchReady = [int]$comparison.ahead_by -gt 0
            }
            if (-not $branchReady) {
                Write-Output "Preview branch is not visible ahead of main yet; retrying ($attempt/24)."
                Start-Sleep -Seconds 5
            }
        }
        if (-not $branchReady) { throw "Preview branch did not become visible ahead of main." }

        $prUrl = $null
        for ($attempt = 1; $attempt -le 12 -and -not $prUrl; $attempt++) {
            $savedErrorActionPreference = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            $prListJson = & $gh pr list --repo "uyenl99/extreme-dashboard" --head $previewBranch --state open --json url 2>$null
            $prListExitCode = $LASTEXITCODE
            $ErrorActionPreference = $savedErrorActionPreference
            if ($prListExitCode -eq 0) {
                $openPr = $prListJson | ConvertFrom-Json | Select-Object -First 1
                if ($openPr) { $prUrl = $openPr.url }
            }
            if ($prUrl) { break }

            $savedErrorActionPreference = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            $createOutput = & $gh pr create --repo "uyenl99/extreme-dashboard" --draft --base main --head $previewBranch --title "Daily Mean Reversion preview" --body "Automated Mean Reversion refresh for $today. Review the Vercel preview before merging." 2>&1
            $createExitCode = $LASTEXITCODE
            $ErrorActionPreference = $savedErrorActionPreference
            if ($createExitCode -eq 0) {
                $prUrl = "$createOutput".Trim()
                break
            }
            Write-Output "PR creation attempt $attempt/12 failed: $createOutput"
            Start-Sleep -Seconds 10
        }
        if (-not $prUrl) { throw "Could not create or find the daily preview pull request after 12 attempts." }
        Write-Output "Daily preview PR: $prUrl"
    }
    finally { Pop-Location }
}
finally { Stop-Transcript }
