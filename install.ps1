param(
    [switch]$Popup,
    [switch]$NoPopup,
    [switch]$NoCodexRule,
    [switch]$Yes,
    [string]$HomeDir
)
$ErrorActionPreference = 'Stop'
$MinCodexVersion = [version]'0.180.0'
if ($Popup -and $NoPopup) { throw 'Cannot combine -Popup and -NoPopup.' }
$isolated = $PSBoundParameters.ContainsKey('HomeDir')
if (-not $isolated) { $HomeDir = $HOME }
$HomeDir = (Get-Item -LiteralPath $HomeDir).FullName
$receipt = Join-Path $HomeDir '.sai-vat-install.json'
$state = [PSCustomObject]@{ claude = $null; codex = $null; agy = $null; popup = $null; codexRule = $null }
if (Test-Path -LiteralPath $receipt) {
    $loaded = Get-Content -LiteralPath $receipt -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($k in 'claude', 'codex', 'agy', 'popup', 'codexRule') {
        if ($loaded.PSObject.Properties[$k]) { $state.$k = $loaded.$k }
    }
}

function Save-SaiVatReceipt {
    $state | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $receipt -Encoding UTF8
}

function Get-SaiVatHash($Path) {
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
}

$wantPopup = !$NoPopup
$installPopup = $false
if ($wantPopup) {
    $scriptPath = Join-Path $PSScriptRoot 'popup\quota-popup.pyw'
    $startup = if ($isolated) { Join-Path $HomeDir 'Startup' } else { [Environment]::GetFolderPath('Startup') }
    $link = Join-Path $startup 'Sai Vat Quota.lnk'
    $popupError = $null
    if ((Test-Path -LiteralPath $link) -and (!$state.popup -or (Get-SaiVatHash $link) -ne $state.popup.hash)) {
        $popupError = "Existing shortcut left unchanged: $link"
    } else {
        $pyCmd = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        $python = if ($pyCmd) { $pyCmd.Source } else { $null }
        $pythonw = $null
        if ($python) {
            $pythonw = & $python -B -c "import sys, tkinter, PIL, pathlib; assert sys.version_info >= (3,10); print(pathlib.Path(sys.executable).with_name('pythonw.exe'))" 2>$null
        }
        if (!$python -or $LASTEXITCODE -ne 0 -or !$pythonw -or !(Test-Path -LiteralPath $pythonw -PathType Leaf)) {
            $popupError = 'Popup requires Python 3.10+, pythonw.exe, tkinter and Pillow.'
        }
    }
    if ($popupError) {
        if ($Popup) { throw $popupError }
        Write-Warning "$popupError Skill installation will continue without popup."
    } else {
        $installPopup = $true
    }
}

$targets = @(
    @{ name = 'claude'; cmd = 'claude'; parents = @(); base = (Join-Path $HomeDir '.claude') }
    @{ name = 'codex';  cmd = 'codex';  parents = @(); base = (Join-Path $HomeDir '.codex') }
    @{ name = 'agy';    cmd = 'agy';    parents = @((Join-Path $HomeDir '.gemini')); base = (Join-Path $HomeDir '.gemini\config') }
)

foreach ($t in $targets) {
    $agent = $t.name
    $base = $t.base
    $newBase = !(Test-Path -LiteralPath $base -PathType Container)
    if ($newBase -and ($isolated -or !(Get-Command $t.cmd -ErrorAction SilentlyContinue))) { continue }
    $newRoot = ($t.parents.Count -gt 0) -and !(Test-Path -LiteralPath $t.parents[0] -PathType Container)
    $skills = Join-Path $base 'skills'
    $dest = Join-Path $skills 'sai-vat'
    $backup = Join-Path $base 'sai-vat.before-install'
    foreach ($parent in ($t.parents + @($base, $skills))) {
        if ((Test-Path -LiteralPath $parent) -and
            ((Get-Item -LiteralPath $parent -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected a regular folder: $parent"
        }
    }
    $previous = $state.$agent
    $exists = Test-Path -LiteralPath $dest
    if ($exists) {
        if (!$Yes) {
            $answer = Read-Host "Replace $dest ? [y/N]"
            if ($answer -notin 'y', 'yes') { continue }
        }
        $item = Get-Item -LiteralPath $dest -Force
        if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected a regular folder: $dest"
        }
    }
    if (!$previous) {
        if ($exists -and (Test-Path -LiteralPath $backup)) { throw "Backup already exists: $backup" }
        $entry = [PSCustomObject]@{
            root = $newRoot
            base = $newBase
            skills = !(Test-Path -LiteralPath $skills)
            backup = $exists
            doc = $null
            script = $null
        }
        if ($exists) {
            if ((Resolve-Path -LiteralPath $dest).Path -ne $dest) { throw "Unexpected path: $dest" }
            Move-Item -LiteralPath $dest -Destination $backup
        }
        $state.$agent = $entry
    } else {
        $entry = $previous
    }
    $scripts = Join-Path $dest 'scripts'
    if (Test-Path -LiteralPath $scripts) {
        if ((Get-Item -LiteralPath $scripts -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Expected a regular folder: $scripts"
        }
    }
    [IO.Directory]::CreateDirectory($scripts) | Out-Null
    $source = Join-Path $PSScriptRoot 'skill\sai-vat'
    foreach ($file in 'SKILL.md', 'scripts\delegate.py') {
        $key = if ($file -eq 'SKILL.md') { 'doc' } else { 'script' }
        $from = Join-Path $source $file
        $to = Join-Path $dest $file
        if ($key -eq 'doc') {
            # The Codex example has to name this machine's installed script, or its rule will not match.
            $installed = (Join-Path $scripts 'delegate.py').Replace('\', '/')
            $bytes = [Text.UTF8Encoding]::new($false).GetBytes(
                [IO.File]::ReadAllText($from).Replace('{{DELEGATE_PY}}', $installed))
            $sha = [Security.Cryptography.SHA256]::Create()
            $entry.doc = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '')
            $sha.Dispose()
            Save-SaiVatReceipt
            [IO.File]::WriteAllBytes($to, $bytes)
        } else {
            $entry.$key = Get-SaiVatHash $from
            Save-SaiVatReceipt
            Copy-Item -LiteralPath $from -Destination $to -Force
        }
    }
    Write-Host "Installed $dest"
    if ($agent -eq 'codex' -and !$NoCodexRule) {
        $rules = Join-Path $base 'rules'
        $rule = Join-Path $rules 'sai-vat.rules'
        $newRules = !(Test-Path -LiteralPath $rules)
        if (!$newRules -and ((Get-Item -LiteralPath $rules -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected a regular folder: $rules"
        }
        if (Test-Path -LiteralPath $rule) {
            $item = Get-Item -LiteralPath $rule -Force
            if (!$state.codexRule -or $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                (Get-SaiVatHash $rule) -ne $state.codexRule.hash) {
                Write-Warning "Existing rule left unchanged: $rule"
                continue
            }
        } else {
            [IO.Directory]::CreateDirectory($rules) | Out-Null
            $scriptFile = Join-Path $scripts 'delegate.py'
            $line = 'prefix_rule(pattern=["python", ["{0}", "{1}"]], decision="allow")' -f
                $scriptFile.Replace('\', '/'), $scriptFile.Replace('\', '\\')
            $writer = [IO.StreamWriter]::new([IO.File]::Open($rule, 'CreateNew', 'Write'), [Text.UTF8Encoding]::new($false))
            try { $writer.WriteLine($line) } finally { $writer.Dispose() }
            $state.codexRule = [PSCustomObject]@{ hash = Get-SaiVatHash $rule; rules = $newRules }
            Save-SaiVatReceipt
        }
        Write-Warning "This rule lets Python run only the installed delegate.py outside the Codex sandbox: $rule"
    }
}

if (!$state.claude -and !$state.codex -and !$state.agy) {
    Write-Host 'No skill installed. Check your Claude Code, Codex or Antigravity setup.'
}
$codexCmd = Get-Command codex -ErrorAction SilentlyContinue | Select-Object -First 1
if ($codexCmd) {
    $codexExe = $codexCmd.Source
    if ([IO.Path]::GetExtension($codexExe) -ne '.exe') {
        $npmOpenAi = Join-Path (Split-Path -Parent $codexExe) 'node_modules\@openai'
        if (Test-Path -LiteralPath $npmOpenAi -PathType Container) {
            $native = Get-ChildItem -LiteralPath $npmOpenAi -Directory -Filter 'codex*' -ErrorAction SilentlyContinue |
                ForEach-Object { Get-ChildItem -LiteralPath $_.FullName -Recurse -File -Filter 'codex.exe' -ErrorAction SilentlyContinue } |
                Select-Object -First 1
            if ($native) { $codexExe = $native.FullName }
        }
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $verOut = (& $codexExe --version 2>&1 | Out-String)
    } catch {
        $verOut = ''
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($verOut -match '(\d+\.\d+\.\d+)' -and ([version]$Matches[1] -lt $MinCodexVersion)) {
        Write-Warning "codex $($Matches[1]) is older than $MinCodexVersion. Update with: npm install -g @openai/codex@latest"
    }
}
if ($installPopup) {
    $newStartup = !(Test-Path -LiteralPath $startup)
    if ($newStartup) { [IO.Directory]::CreateDirectory($startup) | Out-Null }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($link)
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = '"{0}" --startup-link "{1}"' -f $scriptPath, $link
    $shortcut.WorkingDirectory = Split-Path -Parent $scriptPath
    $shortcut.IconLocation = (Join-Path $PSScriptRoot 'popup\quota.ico') + ',0'
    $shortcut.Save()
    $state.popup = [PSCustomObject]@{
        hash = Get-SaiVatHash $link
        startup = [bool]($newStartup -or ($state.popup -and $state.popup.startup))
    }
    Save-SaiVatReceipt
    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = $pythonw
    $start.Arguments = $shortcut.Arguments
    $start.WorkingDirectory = $shortcut.WorkingDirectory
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    if ($isolated) {
        foreach ($name in 'HOME','USERPROFILE','LOCALAPPDATA','APPDATA') { $start.EnvironmentVariables[$name] = $HomeDir }
        $start.EnvironmentVariables['PATH'] = Join-Path $env:SystemRoot 'System32'
    }
    $process = [Diagnostics.Process]::Start($start)
    Write-Host "Popup started (PID $($process.Id)). Shortcut: $link"
}
