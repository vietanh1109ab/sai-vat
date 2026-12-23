# Persistent UI Automation helper: reads an HWND per line on stdin,
# writes "x y w h" (physical pixels) for Antigravity's model-selector button, or "none".
$ErrorActionPreference = "Stop"

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class AgyDpi {
    [DllImport("shcore.dll")] public static extern int SetProcessDpiAwareness(int value);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
"@
try {
    [void][AgyDpi]::SetProcessDpiAwareness(1)
} catch {
    try { [void][AgyDpi]::SetProcessDPIAware() } catch {}
}

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$prefix = "Select model, current: "
$btnCond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::Button
)

$cachedHwnd = [IntPtr]::Zero
$cachedEl = $null

function Get-ValidRect($el) {
    if ($null -eq $el) { return $null }
    try {
        $name = $el.Current.Name
        if (-not $name -or -not $name.StartsWith($prefix, [System.StringComparison]::Ordinal)) {
            return $null
        }
        if ($el.Current.IsOffscreen) { return $null }
        $r = $el.Current.BoundingRectangle
        if ([double]::IsInfinity($r.X) -or [double]::IsNaN($r.X) -or
            [double]::IsInfinity($r.Y) -or [double]::IsNaN($r.Y) -or
            [double]::IsInfinity($r.Width) -or [double]::IsNaN($r.Width) -or
            [double]::IsInfinity($r.Height) -or [double]::IsNaN($r.Height) -or
            $r.Width -le 0 -or $r.Height -le 0) {
            return $null
        }
        return $r
    } catch {
        return $null
    }
}

function Find-ModelButton([IntPtr]$hwnd) {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    if ($null -eq $root) { return $null }
    $buttons = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $btnCond)
    foreach ($b in $buttons) {
        $r = Get-ValidRect $b
        if ($null -ne $r) {
            return @($b, $r)
        }
    }
    return $null
}

while ($null -ne ($line = [Console]::In.ReadLine())) {
    $text = $line.Trim()
    if (-not $text) { continue }
    $raw = [int64]0
    if (-not [int64]::TryParse($text, [ref]$raw) -or $raw -le 0) {
        [Console]::Out.WriteLine("none")
        [Console]::Out.Flush()
        continue
    }
    $hwnd = [IntPtr]::new($raw)
    $rect = $null
    try {
        if ($null -ne $cachedEl -and $cachedHwnd -eq $hwnd) {
            $rect = Get-ValidRect $cachedEl
            if ($null -eq $rect) {
                $cachedEl = $null
                $cachedHwnd = [IntPtr]::Zero
            }
        }
        if ($null -eq $rect) {
            $found = Find-ModelButton $hwnd
            if ($null -ne $found) {
                $cachedEl = $found[0]
                $cachedHwnd = $hwnd
                $rect = $found[1]
            } else {
                $cachedEl = $null
                $cachedHwnd = [IntPtr]::Zero
            }
        }
    } catch {
        $cachedEl = $null
        $cachedHwnd = [IntPtr]::Zero
        $rect = $null
    }
    if ($null -ne $rect) {
        [Console]::Out.WriteLine(("{0} {1} {2} {3}" -f
            [int][Math]::Round($rect.X),
            [int][Math]::Round($rect.Y),
            [int][Math]::Round($rect.Width),
            [int][Math]::Round($rect.Height)))
    } else {
        [Console]::Out.WriteLine("none")
    }
    [Console]::Out.Flush()
}
