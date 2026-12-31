# Opens the folder that `extension` is in on the left and Chrome's page for extensions on the right, ready for dragging.
# Tells what became of it in lines for the window: "::folder ok|no", "::page ok|paste|no".
param([string]$Folder, [Alias('Chrome')][string]$Browser, [int]$Below = 0)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
function Say([string]$Text) { [Console]::Out.WriteLine("::$Text") }
function Wait-For([scriptblock]$What, [double]$Seconds) {
    $end = [DateTime]::Now.AddSeconds($Seconds)
    do { $found = & $What; if ($found) { return $found }; Start-Sleep -Milliseconds 100 } while ([DateTime]::Now -lt $end)
}

Add-Type -Path "$PSScriptRoot\windows.cs"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
[void][Win]::SetProcessDPIAware()
$area = [Win]::WorkArea()
$high = $area.Bottom - $area.Top - $Below
$wide = [math]::Min($area.Right - $area.Left, $high * 2)  # not so far apart on a very wide screen
$start = $area.Left + [int](($area.Right - $area.Left - $wide) / 2)
$left = [int]($wide * 0.4)

# ---------------------------------------------------------------- the folder
try {
    $shell = New-Object -ComObject Shell.Application
    $showing = { @($shell.Windows() | Where-Object { try { $_.Document.Folder.Self.Path -eq $Folder } catch { $false } } | ForEach-Object { [IntPtr][long]$_.HWND }) }
    $before = & $showing
    Start-Process explorer.exe "/select,`"$Folder\extension`""
    $h = Wait-For { & $showing | Where-Object { $before -notcontains $_ } | Select-Object -First 1 } 6
    if (-not $h) { $h = & $showing | Select-Object -Last 1 }
    if ($h) { [Win]::Place($h, $start, $area.Top, $left, $high) }
    Say "folder $(if ($h) { 'ok' } else { 'no' })"
} catch { Say 'folder no' }

# ---------------------------------------------------------------- Chrome
# Chrome does not take chrome:// addresses from other programs. So a window of its own is opened, and the address is entered in it.
if (-not $Browser) { Say 'page no'; exit 0 }
$processName = [IO.Path]::GetFileNameWithoutExtension($Browser)
$address = if ($processName -eq 'msedge') { 'edge://extensions' } else { 'chrome://extensions' }
try {
    $edit = New-Object Windows.Automation.PropertyCondition ([Windows.Automation.AutomationElement]::ControlTypeProperty), ([Windows.Automation.ControlType]::Edit)
    $windows = { [Win]::Of($processName, 'Chrome_WidgetWin_1') }
    $bar = { param($h) try { [Windows.Automation.AutomationElement]::FromHandle($h).FindFirst('Descendants', $edit) } catch { } }
    $value = { param($e) try { $e.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value } catch { '' } }
    $before = & $windows
    Start-Process $Browser "$env:LIVESUB_CHROME_ARGS --new-window about:blank"
    $h = Wait-For { & $windows | Where-Object { $before -notcontains $_ -and (& $value (& $bar $_)) -eq 'about:blank' } | Select-Object -First 1 } 12
    $there = $false
    if ($h) {
        [Win]::Place($h, $start + $left, $area.Top, $wide - $left, $high)
        foreach ($try in 1, 2) {
            $e = & $bar $h
            $e.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue("$address/")
            $e.SetFocus()
            Start-Sleep -Milliseconds 250
            [Win]::Press($h, 0x2E, 0x53, $true)  # Delete: without what Chrome would like to complete it to
            Start-Sleep -Milliseconds 100
            [Win]::Press($h, 0x0D, 0x1C, $false)  # Enter
            Start-Sleep -Milliseconds 700
            $there = [bool](Wait-For { try { [Windows.Automation.AutomationElement]::FromHandle($h).Current.Name -notlike 'about:blank*' -and (& $value (& $bar $h)) -match "^$address/?$" } catch { $false } } 3)
            if ($there) { break }
        }
    }
    if (-not $there) { Set-Clipboard $address }
    Say "page $(if ($there) { 'ok' } else { 'paste' })"
} catch {
    try { Set-Clipboard $address } catch { }
    [Console]::Error.WriteLine($_.Exception.Message)
    Say 'page paste'
}
