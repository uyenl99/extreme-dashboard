param(
    [string]$WebRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$BaseRef = "origin/main"
)

$ErrorActionPreference = "Stop"
$git = "C:\Users\uyenl\.cache\codex-runtimes\codex-primary-runtime\dependencies\native\git\cmd\git.exe"

function Read-GitUtf8File([string]$Ref, [string]$Path) {
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $git
    $startInfo.Arguments = "-C `"$WebRoot`" show `"${Ref}:$Path`""
    $startInfo.UseShellExecute = $false
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardOutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    [void]$process.Start()
    $content = $process.StandardOutput.ReadToEnd()
    $errorText = $process.StandardError.ReadToEnd()
    $process.WaitForExit()
    if ($process.ExitCode -ne 0) { throw "Could not read ${Ref}:$Path from Git: $errorText" }
    return $content
}

function Assert-Contains([string]$Path, [string[]]$RequiredText) {
    $content = Get-Content -LiteralPath (Join-Path $WebRoot $Path) -Raw
    foreach ($text in $RequiredText) {
        if (-not $content.Contains($text)) {
            throw "Daily publication guard failed: $Path is missing required site marker: $text"
        }
    }
}

function Assert-NotContains([string]$Path, [string[]]$ForbiddenText) {
    $content = Get-Content -LiteralPath (Join-Path $WebRoot $Path) -Raw
    foreach ($text in $ForbiddenText) {
        if ($content.Contains($text)) {
            throw "Daily publication guard failed: $Path contains forbidden site marker: $text"
        }
    }
}

function Assert-ContainsAny([string]$Path, [string[]]$AllowedText) {
    $content = Get-Content -LiteralPath (Join-Path $WebRoot $Path) -Raw
    foreach ($text in $AllowedText) {
        if ($content.Contains($text)) { return }
    }
    throw "Daily publication guard failed: $Path is missing every allowed site marker: $($AllowedText -join ', ')"
}

function Assert-SectionRowCount([string]$Path, [string]$Heading, [int]$ExpectedRows) {
    $content = Get-Content -LiteralPath (Join-Path $WebRoot $Path) -Raw
    $start = $content.IndexOf("<h2>$Heading</h2>")
    $end = if ($start -ge 0) { $content.IndexOf('</section>', $start) } else { -1 }
    if ($start -lt 0 -or $end -lt 0) {
        throw "Daily publication guard failed: $Path is missing section: $Heading"
    }
    $section = $content.Substring($start, $end - $start)
    $rows = ([regex]::Matches($section, '<tr>')).Count - 1
    if ($rows -ne $ExpectedRows) {
        throw "Daily publication guard failed: $Path section '$Heading' has $rows rows; expected $ExpectedRows."
    }
}

$allowedPaths = @(
    '^api/_member-content/(extreme-os|mean-reversion|momentum|momentum2|momentum-stocks|haa)\.html$',
    '^haa\.html$',
    '^combined-portfolio\.html$',
    '^data/haa/[a-zA-Z0-9_]+\.(csv|json)$',
    '^data/performance_summary\.json$',
    '^extreme-os\.html$',
    '^performance-details\.html$',
    '^index\.html$',
    '^members\.html$',
    '^strategies\.html$',
    '^mean-reversion\.html$',
    '^momentum\.html$',
    '^momentum2\.html$',
    '^momentum-stocks\.html$',
    '^inflation-compass/(monthly_pnl_by_year\.csv|summary\.csv|wealth\.png)$'
)

$changedPaths = & $git -C $WebRoot diff --name-only "$BaseRef...HEAD"
if ($LASTEXITCODE -ne 0) { throw "Daily publication guard could not inspect changed files." }
foreach ($path in $changedPaths) {
    $normalized = $path.Replace('\', '/')
    if (-not ($allowedPaths | Where-Object { $normalized -match $_ })) {
        throw "Daily publication guard blocked an unapproved file change: $normalized"
    }
}

# Daily generators may refresh only the generated statistics blocks on the
# public strategies page. Mask those blocks, then require every other byte to
# match main so an old generator cannot replace navigation or layout.
$baseIndex = (Read-GitUtf8File $BaseRef "strategies.html") -replace "`r`n?", "`n"
$baseIndex = $baseIndex.TrimEnd()
$currentIndex = [System.IO.File]::ReadAllText((Join-Path $WebRoot "strategies.html"), (New-Object System.Text.UTF8Encoding($false))) -replace "`r`n?", "`n"
$currentIndex = $currentIndex.TrimEnd()
function Mask-GeneratedCardStats([string]$Content) {
    return [regex]::Replace(
        $Content,
        '(?s)<p class="card-stats">.*?</p>',
        '<p class="card-stats">__GENERATED_STRATEGY_STATS__</p>'
    )
}
if (-not ((Mask-GeneratedCardStats $baseIndex) -ceq (Mask-GeneratedCardStats $currentIndex))) {
    throw "Daily publication guard blocked changes outside generated strategy statistics on strategies.html."
}

$baseMembers = (Read-GitUtf8File $BaseRef "members.html") -replace "`r`n?", "`n"
$baseMembers = $baseMembers.TrimEnd()
$currentMembers = [System.IO.File]::ReadAllText((Join-Path $WebRoot "members.html"), (New-Object System.Text.UTF8Encoding($false))) -replace "`r`n?", "`n"
$currentMembers = $currentMembers.TrimEnd()
function Mask-GeneratedMemberStats([string]$Content) {
    return [regex]::Replace(
        $Content,
        '(?s)<p class="home-stats">.*?</p>',
        '<p class="home-stats">__GENERATED_MEMBER_STATS__</p>'
    )
}
if (-not ((Mask-GeneratedMemberStats $baseMembers) -ceq (Mask-GeneratedMemberStats $currentMembers))) {
    throw "Daily publication guard blocked changes outside generated member statistics on members.html."
}

Assert-Contains "members.html" @(
    'id="strategy-directory"',
    'members.html?strategy=extreme-os',
    'members.html?strategy=momentum',
    'members.html?strategy=momentum2',
    'members.html?strategy=haa',
    'members.html?strategy=momentum-stocks',
    'members.html?strategy=mean-reversion',
    'Sharpe Ratio</span><span class="negative">',
    'Max DD Since 2013</span>',
    '>View Current Results</a>',
    'id="nav-signout-button"',
    '<script src="member.js?v=home16" defer></script>',
    '<a href="risk-disclosure.html">Risk Disclosure</a>',
    '<a href="hypothetical-performance.html">Hypothetical Performance Disclosure</a>'
)
Assert-Contains "member.js" @(
    'const MEMBER_DIRECTORY_URL = "members.html?view=strategies&nav=13"',
    'location.replace(MEMBER_DIRECTORY_URL)',
    'function showMemberDirectory()',
    'showMemberNavigation(true)',
    'showMemberNavigationPending()',
    '$("member-home-link").href = "index.html"',
    '$("member-strategies-link").href = visible ? MEMBER_DIRECTORY_URL : "strategies.html"',
    'recover?redirect_to=${encodeURIComponent(redirectTo)}',
    'This password-reset link is invalid or expired. Request a new one.'
)
Assert-Contains "site-auth-nav.js" @(
    'const SESSION_KEY = "eti_member_session"',
    'const MEMBER_DIRECTORY_URL = "/members.html?view=strategies&nav=13"',
    'async function hasActiveMembership()',
    'fetch("/api/member-access"',
    'finishNavigation(nav, false)',
    'homeLink.href = "/index.html"',
    'findLink(nav, "Login")?.remove()',
    'billing.textContent = "Manage billing"',
    'signOut.textContent = "Sign out"',
    'navigationObserver = new MutationObserver(() => applyNavigationWhenReady())',
    'root.classList.remove("auth-nav-pending")'
)
Assert-Contains "api/member-page.js" @(
    'const MEMBER_DIRECTORY_URL = "members.html?view=strategies&nav=13"',
    '<a href="index.html">Home</a>',
    'localStorage.removeItem("eti_member_session")',
    'Manage billing',
    'Sign out'
)
Assert-NotContains "members.html" @('<a id="member-login-link"')
Assert-NotContains "members.html" @('Loading strategies')
Assert-NotContains "member.js" @('show("loading"')
Assert-NotContains "member.js" @('history.pushState')
Assert-NotContains "member.js" @('openMemberStrategy')
Assert-Contains "index.html" @(
    '<a href="members.html">Login</a>',
    'location.replace("/members.html"+location.hash)',
    '<script src="/site-auth-nav.js?v=5"></script>',
    '<h1>Two decades of trading experience. A new generation of systematic research.</h1>',
    '<a class="button secondary" href="extreme-os.html">Review the Extreme OS record</a>',
    '<small>THE NEW RESEARCH PRIORITY</small>',
    '<h2>Lower drawdown by design</h2>',
    '<b>Lower historical drawdowns than SPY in backtests</b>',
    'Hypothetical results, not live performance. Lower backtest drawdown does not guarantee lower future risk.'
)
Assert-Contains "strategies.html" @(
    '<a href="members.html">Login</a>',
    '<script src="/site-auth-nav.js?v=5"></script>',
    '<h1>Trading Strategies</h1>',
    '<h2>Extreme OS</h2>',
    '<h2>MoMoEtf1</h2>',
    '<h2>MoMoEtf2</h2>',
    '<h2>Hybrid Asset Allocation (HAA)</h2>',
    '<h2>MoMo Stocks</h2>',
    '<h2>Mean Reversion</h2>',
    '<h2>Combined Portfolio</h2>',
    'href="combined-portfolio.html"'
)
foreach ($publicPage in @(
    "about.html",
    "contact.html",
    "extreme-os.html",
    "hypothetical-performance.html",
    "mean-reversion.html",
    "momentum.html",
    "momentum2.html",
    "haa.html",
    "momentum-stocks.html",
    "privacy.html",
    "refund-cancellation.html",
    "risk-disclosure.html",
    "subscribe.html",
    "terms.html"
)) {
    Assert-Contains $publicPage @('<script src="/site-auth-nav.js?v=5"></script>')
}
foreach ($memberPage in @(
    "api/_member-content/extreme-os.html",
    "api/_member-content/mean-reversion.html",
    "api/_member-content/momentum.html",
    "api/_member-content/momentum2.html",
    "api/_member-content/haa.html",
    "api/_member-content/momentum-stocks.html"
)) {
    Assert-Contains $memberPage @('<script src="/site-auth-nav.js?v=5"></script>')
}
foreach ($memberPage in @(
    "api/_member-content/momentum.html",
    "api/_member-content/momentum2.html",
    "api/_member-content/momentum-stocks.html"
)) {
    Assert-Contains $memberPage @(
        '<script src="/site-auth-nav.js?v=5"></script>',
        'metric-value positive',
        'metric-value negative'
    )
}
foreach ($memberPage in @(
    "api/_member-content/momentum.html",
    "api/_member-content/momentum2.html",
    "api/_member-content/momentum-stocks.html"
)) {
    Assert-Contains $memberPage @(
        '<h2>Current Partial Month</h2>',
        '<th>Ticker</th>',
        '<th>Entry Date</th>',
        '<th>Shares</th>',
        '<th>Entry Price</th>',
        '<th>Current Price</th>',
        '<th>Position Value</th>',
        '<th>Open P/L</th>',
        '<th>Open P/L %</th>'
    )
}
Assert-Contains "api/_member-content/momentum-stocks.html" @(
    'title="Partial month-to-date through',
    ' open</td>'
)
Assert-NotContains "api/_member-content/momentum-stocks.html" @(
    '<th>VIX 30d MA</th>',
    '<th>SPY 10d RV</th>',
    '<th>Realized Vol</th>',
    '<th>VIX MA</th>'
)
foreach ($memberPage in @(
    "api/_member-content/momentum.html",
    "api/_member-content/momentum2.html",
    "api/_member-content/momentum-stocks.html"
)) {
    Assert-SectionRowCount $memberPage "Latest 20 Historical Trades" 20
}


Assert-Contains "combined-portfolio.html" @('Combined Portfolio', 'Drawdown', 'Monthly', '5 bps')
Assert-Contains "combined-portfolio.html" @('<nav class="site-nav">', 'href="strategies.html"', 'href="about.html"', 'href="contact.html"', '<script src="/site-auth-nav.js?v=5"></script>')
Assert-Contains "index.html" @('<article class="combined-highlight">', 'href="phase1-site/combined-portfolio.css"')
Assert-Contains "strategies.html" @('<div class="card combined-highlight">', 'href="phase1-site/combined-portfolio.css"')
Assert-Contains "members.html" @('href="combined-portfolio.html"')
Assert-Contains "members.html" @('<div class="home-card combined-highlight">', 'href="phase1-site/combined-portfolio.css?v=2"')
Assert-Contains "api/_member-content/mean-reversion.html" @("<h2>Next Day's MOO Orders</h2>", 'Signal date:', 'MOO execution date:', 'Fill prices are not yet known.')
Assert-Contains "api/_member-content/mean-reversion.html" @('data-default-position-weight="0.2"', '<script src="/position-calculator.js" defer></script>')
Assert-Contains "position-calculator.js" @("Next Day's MOO Orders", 'Estimated Value', 'Reference Close', 'defaultPositionWeight')
Assert-NotContains "api/_member-content/mean-reversion.html" @('<h2>Latest MOO Orders</h2>', 'Latest order execution date:')
Assert-NotContains "haa.html" @('data-model-weights', 'id="current-month"', '<h2>Latest Alert</h2>')
Assert-Contains "api/_member-content/haa.html" @('data-model-weights', 'id="current-month"', '<h2>Latest Alert</h2>')
# The position table now describes the pricing date as "Mark-to-market through".
# Accept the prior wording as well so older generated pages can still be refreshed.
Assert-ContainsAny "api/_member-content/momentum2.html" @('Mark-to-market through ', 'Open through ')
Assert-ContainsAny "api/_member-content/momentum2.html" @('Executed; marked through', 'Pending next-session open')
Assert-SectionRowCount "api/_member-content/momentum2.html" "Latest 20 Historical Trades" 20
Assert-Contains "api/_member-content/momentum.html" @('<strong>Portfolio return:</strong>', '<strong>SPY:</strong>')
Assert-ContainsAny "api/_member-content/haa.html" @('Executed; marked through', 'Pending next-session open')
Assert-SectionRowCount "api/_member-content/haa.html" "Latest 20 Historical Trades" 20

Write-Host "Daily publication guard passed. Only approved strategy results changed; site and member UI are protected."
