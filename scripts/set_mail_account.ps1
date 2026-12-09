[CmdletBinding(SupportsShouldProcess = $true)]
param(
    # Which mailbox to turn on. Daou is excluded on purpose: it already runs in production.
    [Parameter(Mandatory = $true)]
    [ValidateSet("Gmail", "GmailWork", "Naver", "Hanmail")]
    [string]$Account,

    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$User,

    # Leave empty: the script asks for it without echoing. Exists only so tests can pass a value.
    [SecureString]$Password,

    [string]$EnvPath = ""
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $EnvPath) {
    $EnvPath = Join-Path $projectRoot ".env"
}
$EnvPath = [IO.Path]::GetFullPath($EnvPath)
if (-not (Test-Path -LiteralPath $EnvPath -PathType Leaf)) {
    throw "Dashboard .env file not found."
}

$prefix = switch ($Account) {
    "Gmail" { "MAIL_GMAIL" }
    "GmailWork" { "MAIL_GMAIL_WORK" }
    "Naver" { "MAIL_NAVER" }
    "Hanmail" { "MAIL_HANMAIL" }
}

$normalizedUser = $User.Trim()
if ($normalizedUser -notmatch '^[^\s@=#"'']+@[^\s@=#"'']+\.[^\s@=#"'']+$') {
    throw "Mail user must be a full e-mail address."
}

if (-not $Password) {
    $Password = Read-Host -AsSecureString "App password for $Account (input hidden)"
}
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Password)
try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
# Gmail shows app passwords in 4-letter groups ("abcd efgh ..."); IMAP needs them joined.
$plain = ($plain -replace '\s', '')
# App passwords (Gmail, Naver, Daum) are letters and digits only. Rejecting anything else keeps the
# value safe to write unquoted in .env (no '#', quotes or spaces that dotenv would reinterpret)
# and catches a pasted ordinary login password, which these accounts must never receive.
if ($plain -notmatch '^[A-Za-z0-9]{8,64}$') {
    throw "App password must be 8-64 letters or digits. Did you paste the normal login password?"
}

$settings = [ordered]@{
    "${prefix}_ENABLED"  = "true"
    "${prefix}_USER"     = $normalizedUser
    "${prefix}_PASSWORD" = $plain
}

$sourceLines = [IO.File]::ReadAllLines($EnvPath, [Text.Encoding]::UTF8)
$outputLines = New-Object System.Collections.Generic.List[string]
$written = @{}
foreach ($line in $sourceLines) {
    $matchedKey = $null
    foreach ($key in $settings.Keys) {
        # Exact key match: MAIL_GMAIL_USER must not swallow MAIL_GMAIL_WORK_USER.
        if ($line -match ('^\s*' + [Regex]::Escape($key) + '\s*=')) {
            $matchedKey = $key
            break
        }
    }
    if ($null -eq $matchedKey) {
        $outputLines.Add($line)
        continue
    }
    if (-not $written.ContainsKey($matchedKey)) {
        $outputLines.Add("$matchedKey=$($settings[$matchedKey])")
        $written[$matchedKey] = $true
    }
}
foreach ($key in $settings.Keys) {
    if (-not $written.ContainsKey($key)) {
        $outputLines.Add("$key=$($settings[$key])")
    }
}

if ($PSCmdlet.ShouldProcess($EnvPath, "enable $Account mail account")) {
    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    [IO.File]::WriteAllLines($EnvPath, $outputLines, $utf8NoBom)
    # Never print the password or the user; only which account changed.
    Write-Host "$Account mail account enabled. Re-apply ACL and restart the dashboard task."
}
$plain = $null
