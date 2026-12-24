param([string]$HomeDir)
$ErrorActionPreference = 'Stop'
$isolated = $PSBoundParameters.ContainsKey('HomeDir')
if (!$isolated) { $HomeDir = $HOME }
$HomeDir = (Get-Item -LiteralPath $HomeDir).FullName
$receipt = Join-Path $HomeDir '.sai-vat-install.json'
if (!(Test-Path -LiteralPath $receipt)) { Write-Host 'Nothing installed.'; return }
$loaded = Get-Content -LiteralPath $receipt -Raw -Encoding UTF8 | ConvertFrom-Json
$state = [PSCustomObject]@{ claude = $null; codex = $null; agy = $null; popup = $null; codexRule = $null }
foreach ($k in 'claude', 'codex', 'agy', 'popup', 'codexRule') {
    if ($loaded.PSObject.Properties[$k]) { $state.$k = $loaded.$k }
}

function Test-SaiVatChanged($Path, $Hash) {
    if (!(Test-Path -LiteralPath $Path)) { return $false }
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $true }
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Hash
}

function Remove-SaiVatEmptyDirectory($Path) {
    if ((Test-Path -LiteralPath $Path -PathType Container) -and
        !(Get-ChildItem -LiteralPath $Path -Force | Select-Object -First 1)) {
        [IO.Directory]::Delete($Path)
    }
}

if ($state.codexRule) {
    $base = Join-Path $HomeDir '.codex'
    $rules = Join-Path $base 'rules'
    $rule = Join-Path $rules 'sai-vat.rules'
    $linked = @($base, $rules) | Where-Object {
        (Test-Path -LiteralPath $_) -and ((Get-Item -LiteralPath $_ -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)
    }
    if ($linked -or (Test-SaiVatChanged $rule $state.codexRule.hash)) {
        Write-Warning "Rule changed since installation. Kept $rule"
    } else {
        if (Test-Path -LiteralPath $rule) { Remove-Item -LiteralPath $rule }
        if ($state.codexRule.rules) { Remove-SaiVatEmptyDirectory $rules }
        $state.codexRule = $null
    }
}

$targets = @(
    @{ name = 'claude'; parents = @(); base = (Join-Path $HomeDir '.claude') }
    @{ name = 'codex';  parents = @(); base = (Join-Path $HomeDir '.codex') }
    @{ name = 'agy';    parents = @((Join-Path $HomeDir '.gemini')); base = (Join-Path $HomeDir '.gemini\config') }
)

foreach ($t in $targets) {
    $agent = $t.name
    $entry = $state.$agent
    if (!$entry) { continue }
    $base = $t.base
    $skills = Join-Path $base 'skills'
    $dest = Join-Path $skills 'sai-vat'
    $backup = Join-Path $base 'sai-vat.before-install'
    $scripts = Join-Path $dest 'scripts'
    $doc = Join-Path $dest 'SKILL.md'
    $script = Join-Path $scripts 'delegate.py'
    $linked = @($t.parents + @($base, $skills, $dest, $scripts)) | Where-Object {
        (Test-Path -LiteralPath $_) -and ((Get-Item -LiteralPath $_ -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)
    }
    if ($linked -or (Test-SaiVatChanged $doc $entry.doc) -or (Test-SaiVatChanged $script $entry.script)) {
        Write-Warning "Skill changed since installation. Kept $dest"
        continue
    }
    foreach ($path in $doc, $script) {
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
    }
    Remove-SaiVatEmptyDirectory $scripts
    Remove-SaiVatEmptyDirectory $dest
    if ($entry.backup) {
        if ((Test-Path -LiteralPath $dest) -or !(Test-Path -LiteralPath $backup -PathType Container)) {
            Write-Warning "Cannot restore $backup automatically. Check $dest"
            continue
        }
        if ((Resolve-Path -LiteralPath $backup).Path -ne $backup -or
            ((Get-Item -LiteralPath $backup -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Unexpected backup path: $backup"
        }
        Move-Item -LiteralPath $backup -Destination $dest
    }
    if ($entry.skills) { Remove-SaiVatEmptyDirectory $skills }
    if ($entry.base) { Remove-SaiVatEmptyDirectory $base }
    if ($entry.PSObject.Properties['root'] -and $entry.root -and $t.parents.Count -gt 0) {
        Remove-SaiVatEmptyDirectory $t.parents[0]
    }
    $state.$agent = $null
    Write-Host "Removed skill for $agent"
}

if ($state.popup) {
    $startup = if ($isolated) { Join-Path $HomeDir 'Startup' } else { [Environment]::GetFolderPath('Startup') }
    $link = Join-Path $startup 'Sai Vat Quota.lnk'
    if (Test-SaiVatChanged $link $state.popup.hash) {
        Write-Warning "Shortcut changed since installation. Kept $link"
    } else {
        if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link }
        if ($state.popup.startup) { Remove-SaiVatEmptyDirectory $startup }
        $state.popup = $null
        Write-Host 'Removed popup shortcut.'
    }
}
if ($state.claude -or $state.codex -or $state.agy -or $state.popup -or $state.codexRule) {
    $state | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $receipt -Encoding UTF8
} else {
    Remove-Item -LiteralPath $receipt
}
