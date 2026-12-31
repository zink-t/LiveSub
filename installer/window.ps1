# The window of the installer. It asks where to, shows how setup.ps1 is getting on, and helps with the last step in Chrome.
param([switch]$Load)  # only load it: for the tests
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase, System.Windows.Forms

try {
    $xaml = [IO.File]::ReadAllText("$PSScriptRoot\window.xaml")
    $window = [Windows.Markup.XamlReader]::Load((New-Object Xml.XmlNodeReader ([xml]$xaml)))
    $ui = @{}
    [regex]::Matches($xaml, 'x:Name="(\w+)"') | ForEach-Object { $n = $_.Groups[1].Value; $e = $window.FindName($n); if ($e) { $ui[$n] = $e } }
    $icon = New-Object Windows.Media.Imaging.BitmapImage
    $icon.BeginInit(); $icon.CacheOption = 'OnLoad'; $icon.UriSource = [Uri]"$root\extension\icons\128.png"; $icon.EndInit()
    $window.Icon = $ui.Icon1.Source = $icon
    $window.TaskbarItemInfo = New-Object Windows.Shell.TaskbarItemInfo
} catch {
    [void][Windows.MessageBox]::Show("无法启动安装向导：$($_.Exception.Message)`n`n请确认已完整解压压缩包后再运行 install.bat。", 'LiveSub')
    exit 1
}
$release = ([IO.File]::ReadAllText("$root\extension\manifest.json") | ConvertFrom-Json).version

$job = $null           # the script that is running
$facts = $null         # what setup.ps1 -Check found
$page = 'choose'       # choose | work | drag | end
$target = ''; $data = ''
$record = New-Object System.Collections.Generic.List[string]
$go = @{ stage = 0; bar = 0.0; limit = 0.0; total = 1.0; done = 0.0; now = 0.0; error = ''; parts = $false; file = '' }
$dragged = [DateTime]::MaxValue
$ticks = 0

function Brush([string]$Name) { $window.FindResource($Name) }
function Show-Page([string]$Name) {
    $script:page = $Name
    foreach ($p in 'Choose', 'Work', 'Drag', 'End') { $ui["Page$p"].Visibility = if ($p -eq $Name) { 'Visible' } else { 'Collapsed' } }
}

# ---------------------------------------------------------------- running the scripts

function Start-Script([string]$File, [string[]]$Arguments, [scriptblock]$Line, [scriptblock]$End) {
    $i = New-Object Diagnostics.ProcessStartInfo "$PSHOME\powershell.exe"
    $i.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$File`" " + (($Arguments | ForEach-Object { if ($_ -match '[\s&()]' -or $_ -eq '') { "`"$_`"" } else { $_ } }) -join ' ')
    $i.UseShellExecute = $false; $i.CreateNoWindow = $true
    $i.RedirectStandardInput = $i.RedirectStandardOutput = $i.RedirectStandardError = $true
    $i.StandardOutputEncoding = $i.StandardErrorEncoding = New-Object Text.UTF8Encoding $false
    $p = [Diagnostics.Process]::Start($i)
    $p.StandardInput.Close()
    $script:job = @{ process = $p; out = $p.StandardOutput.ReadLineAsync(); err = $p.StandardError.ReadToEndAsync(); line = $Line; end = $End }
}

function Step-Script {
    # Takes in what the running script has said since the last time.
    while ($script:job -and $script:job.out.IsCompleted) {
        $j = $script:job
        $text = if ($j.out.IsFaulted) { $null } else { $j.out.Result }
        if ($null -eq $text) {
            if (-not $j.process.WaitForExit(50)) { return }
            $script:job = $null
            & $j.end $j.process.ExitCode $(if ($j.err.IsCompleted -and -not $j.err.IsFaulted) { $j.err.Result } else { '' })
            return
        }
        $j.out = $j.process.StandardOutput.ReadLineAsync()
        if ($text -match '^::(\w+) ?(.*)$') { & $j.line $Matches[1] $Matches[2] } elseif ($text.Trim()) { & $j.line 'log' $text }
    }
}

function Stop-Script {
    if (-not $script:job) { return }
    $p = $script:job.process
    $script:job = $null
    if (-not $p.HasExited) { & "$env:SystemRoot\System32\taskkill.exe" /PID $p.Id /T /F 2>&1 | Out-Null }
}

# ---------------------------------------------------------------- 1: where to

function Get-Default {
    # The user's folder, unless C: is nearly full and there is more room elsewhere.
    $drives = @([IO.DriveInfo]::GetDrives() | Where-Object { $_.DriveType -eq 'Fixed' -and $_.IsReady })
    $home_ = $drives | Where-Object { $_.Name -eq [IO.Path]::GetPathRoot($env:USERPROFILE) }
    $best = $drives | Sort-Object AvailableFreeSpace -Descending | Select-Object -First 1
    if ($home_ -and $home_.AvailableFreeSpace -lt 20GB -and $best.AvailableFreeSpace -gt $home_.AvailableFreeSpace) { return "$($best.Name)LiveSub" }
    return Join-Path $env:USERPROFILE 'LiveSub'
}

function Add-Fact([string]$Mark, [string]$Text, [string]$Link = '', [string]$Url = '') {
    $row = New-Object Windows.Controls.DockPanel
    $row.Margin = '0,4,0,4'
    $sign = New-Object Windows.Controls.TextBlock
    $sign.Width = 24; $sign.VerticalAlignment = 'Top'
    $sign.Text, $sign.Foreground = @{ ok = '✓', (Brush Ok); get = '↓', (Brush Sub); no = '✕', (Brush Bad); none = '–', (Brush Muted) }[$Mark]
    [void]$row.Children.Add($sign)
    if ($Link) {
        $b = New-Object Windows.Controls.Button
        $b.Style = Brush Link; $b.Content = $Link; $b.Tag = $Url; $b.VerticalAlignment = 'Top'; $b.Margin = '10,2,0,0'
        [Windows.Controls.DockPanel]::SetDock($b, 'Right')
        $b.Add_Click({ if ($this.Tag) { Start-Process $this.Tag } else { Start-Check } })
        [void]$row.Children.Add($b)
    }
    $t = New-Object Windows.Controls.TextBlock
    $t.Text = $Text; $t.FontSize = 13; $t.LineHeight = 20
    [void]$row.Children.Add($t)
    [void]$ui.Found.Children.Add($row)
}

function Select-Browser {
    $edge = $facts.edge -and (-not $facts.chrome -or $script:edgeChoice.IsChecked)
    $script:browserName = if ($edge) { 'Edge' } else { 'Chrome' }
    $script:browserExe = if ($edge) { $facts.edge } else { $facts.chrome }
    $script:extensionsPage = if ($edge) { 'edge://extensions' } else { 'chrome://extensions' }
}

function Show-Facts($f) {
    $script:facts = $f
    $ui.Found.Children.Clear()
    if ($f.python) { Add-Fact ok "Python $($f.version)" }
    else { Add-Fact get '未检测到 Python，安装时将自动下载（约 15 MB）。' }
    if ($f.chrome -and $f.edge) {
        $row = New-Object Windows.Controls.StackPanel
        $row.Orientation = 'Horizontal'; $row.Margin = '0,4,0,4'
        $label = New-Object Windows.Controls.TextBlock
        $label.Text = '加载扩展到'; $label.FontSize = 13
        [void]$row.Children.Add($label)
        foreach ($title in 'Google Chrome', 'Microsoft Edge') {
            $choice = New-Object Windows.Controls.RadioButton
            $choice.Content = $title; $choice.Foreground = $window.Foreground
            $choice.Margin = '16,0,0,0'; $choice.VerticalAlignment = 'Center'
            $choice.IsChecked = ($title -eq 'Microsoft Edge') -eq [bool]$f.preferEdge
            if ($title -eq 'Microsoft Edge') { $script:edgeChoice = $choice }
            [void]$row.Children.Add($choice)
        }
        [void]$ui.Found.Children.Add($row)
    } elseif ($f.edge) { Add-Fact ok 'Microsoft Edge 浏览器' }
    elseif ($f.chrome) { Add-Fact ok 'Google Chrome 浏览器' }
    else { Add-Fact no '未检测到浏览器，请安装 Microsoft Edge 或 Google Chrome。' }
    Select-Browser
    if ($f.gpu) { Add-Fact ok "检测到 $($f.gpu)，支持本地识别与翻译" }
    else { Add-Fact none '未检测到 NVIDIA 显卡，语音识别将使用在线服务' }

    # An installation that has its data beside it is renewed where it is; so is one that this very installer belongs to.
    $here = if ($f.own) { $f.before } elseif (Test-Path -LiteralPath "$root\data\venv") { $root } else { '' }
    $script:renew = [bool]$here
    if ($here) {
        $ui.ChooseTitle.Text = "更新到 LiveSub $release"
        $ui.ChooseSub.Text = '检测到已有安装'
        $ui.Install.Content = '更新'
        $ui.Place.Text = $here
        $ui.Place.IsEnabled = $ui.Browse.IsEnabled = $false
    } else {
        $ui.ChooseTitle.Text = "安装 LiveSub $release"
        if (-not $ui.Place.Text) { $ui.Place.Text = Get-Default }
    }
    Show-Room
}

function Test-Open([string]$Folder) {
    # Whether this user may make folders there. Told from its permissions, without trying: this runs at every key.
    while ($Folder -and -not (Test-Path -LiteralPath $Folder -ErrorAction SilentlyContinue)) { $Folder = Split-Path $Folder }
    if (-not $Folder) { return $true }
    try {
        $me = [Security.Principal.WindowsIdentity]::GetCurrent()
        $who = @($me.User.Value) + @($me.Groups | ForEach-Object Value)
        $may = $false
        foreach ($r in [IO.Directory]::GetAccessControl($Folder).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
            if ($who -notcontains $r.IdentityReference.Value -or ($r.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) { continue }
            if ([int]$r.FileSystemRights -band 0x50000004) { if ("$($r.AccessControlType)" -eq 'Deny') { return $false }; $may = $true }  # all, write, or making folders
        }
        return $may
    } catch { return $true }
}

function Show-Room {
    if (-not $facts) { return }
    $place = $ui.Place.Text.Trim()
    $ui.Wrong.Text = ''
    $drive = if ($place -match '^[A-Za-z]:\\') { [IO.DriveInfo]$place.Substring(0, 3) }
    $kept = $facts.data -and -not (Test-Path -LiteralPath (Join-Path $place 'data') -ErrorAction SilentlyContinue)
    $big, $small = if ($facts.gpu) { 6GB, 2.5 } else { 1.2GB, 0.6 }
    if (-not $facts.japanese) { $big += 0.2GB; $small += 0.2 }  # a dictionary comes along
    $text = if ($renew) { '' } elseif ($kept) { "原有配置与模型将保留在 $($facts.data)。" }
    else { "安装后约占 $small GB，安装过程需临时空间 $([math]::Round($big / 1GB)) GB。" }
    if ($drive -and $drive.IsReady) {
        if (-not $renew) { $text += "$($drive.Name.Substring(0, 1)) 盘可用空间：$([int][math]::Floor($drive.AvailableFreeSpace / 1GB)) GB。" }
        if (-not (Test-Open $place)) { $text += "`n" + ('该目录受系统保护，点击“{0}”后请在 UAC 弹窗中选择“是”。' -f $ui.Install.Content) }
        elseif (-not $renew -and -not $kept) { $text += "`n后续下载的本地模型也将存放在此目录。" }
        if (-not $renew -and -not $kept -and $drive.AvailableFreeSpace -lt $big) { $ui.Wrong.Text = '目标磁盘空间不足，请更换安装路径。' }
    } elseif ($place) { $ui.Wrong.Text = '请选择本地磁盘上的文件夹。' }
    $ui.Room.Text = $text
    $ui.Install.IsEnabled = [bool]$place -and -not $ui.Wrong.Text
}

function Start-Check {
    $ui.Install.IsEnabled = $false
    $ui.Found.Children.Clear()
    Add-Fact none '正在检测系统环境…'
    Start-Script "$root\setup.ps1" @('-Check', '-Report') { param($kind, $text) if ($kind -eq 'check') { Show-Facts ($text | ConvertFrom-Json) } } {
        param($code, $errors) if (-not $script:facts) { $ui.Found.Children.Clear(); Add-Fact no "环境检测失败：$errors" '重新检查' }
    }
}

function Select-Folder([string]$From) {
    # The dialog of today's Windows, which .NET keeps to itself; the old tree of folders if that should change.
    try {
        $d = New-Object Windows.Forms.OpenFileDialog
        $d.Title = '选择安装路径'; $d.AddExtension = $false; $d.CheckFileExists = $false; $d.DereferenceLinks = $true; $d.Multiselect = $false
        $d.InitialDirectory = $From
        $any = [Reflection.BindingFlags]'Instance, Public, NonPublic'
        $native = [Windows.Forms.FileDialog].Assembly.GetType('System.Windows.Forms.FileDialogNative+IFileDialog')
        $dialog = [Windows.Forms.OpenFileDialog].GetMethod('CreateVistaDialog', $any).Invoke($d, @())
        [void][Windows.Forms.OpenFileDialog].GetMethod('OnBeforeVistaDialog', $any).Invoke($d, @($dialog))
        $options = [Windows.Forms.FileDialog].GetMethod('GetOptions', $any).Invoke($d, @())
        [void]$native.GetMethod('SetOptions', $any).Invoke($dialog, @([uint32]($options -bor 0x20)))
        $owner = (New-Object Windows.Interop.WindowInteropHelper $window).Handle
        if ([int]$native.GetMethod('Show', $any).Invoke($dialog, @($owner)) -ne 0) { return '' }
        $args_ = New-Object object[] 1
        [void]$native.GetMethod('GetResult', $any).Invoke($dialog, $args_)
        $item = [Windows.Forms.FileDialog].Assembly.GetType('System.Windows.Forms.FileDialogNative+IShellItem')
        $sig = [Windows.Forms.FileDialog].Assembly.GetType('System.Windows.Forms.FileDialogNative+SIGDN')
        $out = @([Enum]::Parse($sig, 'SIGDN_FILESYSPATH'), $null)
        [void]$item.GetMethod('GetDisplayName', $any).Invoke($args_[0], $out)
        return [string]$out[1]
    } catch {
        $d = New-Object Windows.Forms.FolderBrowserDialog
        $d.Description = '选择安装路径'; $d.SelectedPath = $From
        if ($d.ShowDialog() -eq 'OK') { return $d.SelectedPath }
        return ''
    }
}

function Get-Place([string]$Chosen) {
    # A folder of its own inside the one that was chosen, unless that is empty or LiveSub's already.
    $Chosen = $Chosen.TrimEnd('\')
    if ($Chosen -notmatch '^[A-Za-z]:$' -and ((Split-Path $Chosen -Leaf) -eq 'LiveSub' -or -not @(Get-ChildItem -LiteralPath $Chosen -Force -ErrorAction SilentlyContinue | Select-Object -First 1).Count)) { return $Chosen }
    return "$Chosen\LiveSub"
}

# ---------------------------------------------------------------- 2: working

$names = '复制程序文件', '准备 Python', '下载组件', '注册浏览器宿主'

function Show-Steps {
    $ui.Steps.Children.Clear()
    for ($n = 0; $n -lt $names.Count; $n++) {
        $t = New-Object Windows.Controls.TextBlock
        $t.Margin = '0,0,0,9'; $t.FontSize = 13.5
        $mark, $color = if ($n -lt $go.stage) { '✓', 'Ok' } elseif ($n -eq $go.stage) { $(if ($go.error) { '✕', 'Bad' } else { '●', 'Sub' }) } else { '○', 'Muted' }
        $m = New-Object Windows.Documents.Run "$mark   "; $m.Foreground = Brush $color
        $r = New-Object Windows.Documents.Run $names[$n]; if ($n -gt $go.stage) { $r.Foreground = Brush Muted }
        $t.Inlines.Add($m); $t.Inlines.Add($r)
        [void]$ui.Steps.Children.Add($t)
    }
}

function Show-Bar {
    $ui.Bar.Value = $go.bar
    $ui.Percent.Text = "$([int][math]::Floor($go.bar * 100))%"
    $window.TaskbarItemInfo.ProgressValue = $go.bar
}

function Set-Stage([int]$Stage, [double]$From, [double]$To) { $go.stage = $Stage; $go.bar = [math]::Max($go.bar, $From); $go.limit = $To; Show-Steps }

function Read-Progress([string]$Kind, [string]$Text) {
    switch ($Kind) {
        'log' { $record.Add($Text); if ($ui.Log.IsVisible) { $ui.Log.AppendText("$Text`n"); $ui.Log.ScrollToEnd() } }
        'step' { $record.Add($Text); $ui.Doing.Text = $Text }
        'python' { Set-Stage 1 0.03 0.1 }
        'total' { $go.total = [double]$Text; $go.done = 0.0; $go.parts = $true; Set-Stage 2 0.1 0.1 }
        'file' { $go.file = ($Text -split ' ')[0] -replace '_', '-'; $ui.Doing.Text = "正在下载 $($go.file)…" }
        'bytes' {
            $now, $all = $Text -split ' ' | ForEach-Object { [double]$_ }
            $go.now = $now
            if ($all -ge 5MB) { $ui.Doing.Text = "正在下载 $($go.file)（$([int]($now / 1e6))/$([int]($all / 1e6)) MB）" }
            if ($now -ge $all) { $go.done += $all; $go.now = 0 }
            if ($go.parts) { $go.bar = [math]::Max($go.bar, 0.1 + 0.72 * [math]::Min(1.0, ($go.done + $go.now) / $go.total)); $go.limit = $go.bar }
            else { $go.bar = [math]::Max($go.bar, 0.03 + 0.05 * $now / $all) }  # Python itself
        }
        'unpack' { $ui.Doing.Text = '正在安装'; Set-Stage 2 0.82 0.97 }
        'register' { Set-Stage 3 0.97 1 }
        'done' { $script:target, $script:data = $Text -split '\|'; $go.bar = 1.0; $go.stage = 4; Show-Steps }
        'error' { $go.error = $Text -replace ' / ', "`n" }
    }
}

function Start-Install {
    $script:target = $ui.Place.Text.Trim().TrimEnd('\')
    $go.stage = 0; $go.bar = 0.0; $go.limit = 0.03; $go.done = 0.0; $go.now = 0.0; $go.error = ''; $go.parts = $false
    $record.Clear(); $ui.Log.Clear()
    $ui.WorkTitle.Text = if ($renew) { '正在更新' } else { '正在安装' }
    $ui.WorkSub.Text = '请稍候'; $ui.WorkSub.Foreground = Brush Muted
    $ui.Retry.Visibility = 'Collapsed'; $ui.Cancel.Content = '取消'; $ui.Doing.Text = '正在准备…'
    $window.TaskbarItemInfo.ProgressState = 'Normal'
    Show-Steps; Show-Bar; Show-Page Work
    Start-Script "$root\setup.ps1" @('-Report', '-Target', $target, '-Owner', [string](New-Object Windows.Interop.WindowInteropHelper $window).Handle) { param($kind, $text) Read-Progress $kind $text } { param($code, $errors) Complete-Install $code $errors }
}

function Complete-Install([int]$Code, [string]$Errors) {
    if ($Errors) { $record.Add($Errors) }
    if ($data) { try { [IO.File]::WriteAllLines("$data\install.log", $record) } catch { } }
    $window.TaskbarItemInfo.ProgressState = 'None'
    if ($Code -eq 0 -and $data) { Show-Bar; Show-Drag; return }
    if (-not $go.error) { $go.error = "安装程序异常终止：$Errors" }
    if ($go.stage -eq 0) { Show-Page Choose; $ui.Wrong.Text = $go.error; return }  # it is about the place
    $ui.WorkTitle.Text = '安装失败'
    $ui.WorkSub.Text = $go.error; $ui.WorkSub.Foreground = Brush Bad
    $ui.Doing.Text = ''; $ui.Retry.Visibility = 'Visible'; $ui.Cancel.Content = '返回'
    Show-Steps
}

# ---------------------------------------------------------------- 3: into Chrome

function Show-Drag {
    Select-Browser
    $ui.DragTitle.Text = "最后一步：加载 $browserName 扩展"
    if ($renew) {
        $ui.DragTitle.Text = "最后一步：在 $browserName 中刷新扩展"
        $ui.Second.Text = '若列表中没有 LiveSub，请启用开发者模式，选择“加载解压缩的扩展”并选中 extension 文件夹。'
        $ui.DragNote.Text = ''
        $ui.Picture.Visibility = 'Collapsed'
    } elseif ($facts.before) { $ui.DragNote.Text = '拖入后将自动覆盖旧版本，原有配置不受影响。' }
    else { $ui.DragNote.Text = '加载完成后将自动打开首次引导。' }
    if ($browserName -eq 'Edge' -and -not $renew) {
        $ui.Picture.Visibility = 'Collapsed'
        $ui.Second.Text = "点击「加载解压缩的扩展」，选择 $target\extension 文件夹。"
    }
    Show-First ok
    $area = [Windows.SystemParameters]::WorkArea
    $window.WindowState = 'Normal'
    $window.Width = 720; $window.Height = 310
    $window.Left = $area.Left + ($area.Width - $window.Width) / 2
    $window.Top = $area.Bottom - $window.Height - 8
    $window.Topmost = $true
    $ui.Caption1.Text = "安装目录：$target"
    Show-Page Drag
    if ([Windows.SystemParameters]::ClientAreaAnimation) {
        foreach ($e in $ui.Folder, $ui.Pointer) {
            $a = New-Object Windows.Media.Animation.DoubleAnimationUsingKeyFrames
            $a.Duration = [TimeSpan]::FromSeconds(3); $a.RepeatBehavior = 'Forever'
            foreach ($k in @(0, 0), @(0.5, 0), @(1.7, 108), @(2.7, 108)) {
                $ease = New-Object Windows.Media.Animation.SineEase; $ease.EasingMode = 'EaseInOut'
                [void]$a.KeyFrames.Add((New-Object Windows.Media.Animation.EasingDoubleKeyFrame $k[1], ([Windows.Media.Animation.KeyTime][TimeSpan]::FromSeconds($k[0])), $ease))
            }
            $e.RenderTransform.BeginAnimation([Windows.Media.TranslateTransform]::XProperty, $a)
        }
    }
    $script:dragged = [DateTime]::Now
    if (-not $Load) { Open-Both }
}

function Show-First([string]$How) {
    $do = if ($renew) { '点击 LiveSub 卡片上的刷新按钮。' } else { '开启“开发者模式”（已开启可跳过）。' }
    if ($browserName -eq 'Edge') { $do = $do.Replace('开发者模式', '开发人员模式') }
    $ui.First.Text = switch ($How) {
        'ok' { "在右侧扩展程序页面中，$do" }
        'paste' { "在 $browserName 地址栏粘贴已复制的 $extensionsPage 并回车，$do" }
        default { "安装 Edge 或 Chrome 后，打开对应浏览器的扩展管理页，$do" }
    }
}

function Open-Both {
    $ui.Again.IsEnabled = $false
    $source = [Windows.PresentationSource]::FromVisual($window)
    $scale = if ($source) { $source.CompositionTarget.TransformToDevice.M22 } else { 1 }
    Start-Script "$PSScriptRoot\open.ps1" @('-Folder', $target, '-Browser', $browserExe, '-Below', [string][int](($window.Height + 16) * $scale)) {
        param($kind, $text) if ($kind -eq 'page') { Show-First $text }
    } { $ui.Again.IsEnabled = $true; [void]$window.Activate() }
}

# ---------------------------------------------------------------- 4: finished

function Show-End([bool]$Seen) {
    $window.Topmost = $false
    $window.Width = 640; $window.Height = 400
    $area = [Windows.SystemParameters]::WorkArea
    $window.Left = $area.Left + ($area.Width - $window.Width) / 2; $window.Top = $area.Top + ($area.Height - $window.Height) / 2
    $use = '在直播或视频页面点击工具栏 LiveSub 图标即可使用（若未显示，可在右上角扩展菜单中将其固定）。'
    $ui.EndText.Text = if ($renew -or $facts.before) { $use } elseif ($Seen) { "已在 $browserName 中打开首次引导。`n$use" } else { "若首次引导未自动打开，请点击工具栏 LiveSub 图标。`n$use" }
    $ui.EndPlace.Text = "程序位于 $target，浏览器需持续读取此目录，请勿删除或移动。$(if ($target -ne $root) { '临时解压的安装包文件现可删除。' })"
    $ui.Caption1.Text = 'LiveSub'
    Show-Page End
}

# ---------------------------------------------------------------- events

$ui.Minimize.Add_Click({ $window.WindowState = 'Minimized' })
$ui.Close.Add_Click({ $window.Close() })
$ui.Finish.Add_Click({ $window.Close() })
$ui.Done.Add_Click({ Show-End $false })
$ui.Again.Add_Click({ Open-Both })
$ui.Place.Add_TextChanged({ Show-Room })
$ui.Install.Add_Click({ Start-Install })
$ui.Retry.Add_Click({ Start-Install })
$ui.Browse.Add_Click({
    $from = $ui.Place.Text
    while ($from -and -not (Test-Path -LiteralPath $from -ErrorAction SilentlyContinue)) { $from = Split-Path $from }
    $chosen = Select-Folder $from
    if ($chosen) { $ui.Place.Text = Get-Place $chosen }
})
$ui.Cancel.Add_Click({
    if ($job) {
        if ([Windows.MessageBox]::Show($window, '确定要中止安装吗？', 'LiveSub', 'YesNo', 'Question') -ne 'Yes') { return }
        Stop-Script
        $window.TaskbarItemInfo.ProgressState = 'None'
    }
    Show-Page Choose
})
$ui.Details.Add_Click({
    $open = $ui.Log.Visibility -ne 'Visible'
    $ui.Log.Visibility, $ui.Steps.Visibility = if ($open) { 'Visible', 'Collapsed' } else { 'Collapsed', 'Visible' }
    $ui.Details.Content = if ($open) { '收起详细日志' } else { '展开详细日志' }
    if ($open) { $ui.Log.Text = ($record -join "`n") + "`n"; $ui.Log.ScrollToEnd() }
})
$window.Add_Closing({
    if ($page -eq 'work' -and $job -and [Windows.MessageBox]::Show($window, '安装尚未完成，确定要中止吗？', 'LiveSub', 'YesNo', 'Question') -ne 'Yes') { $_.Cancel = $true; return }
    if ($page -ne 'drag') { Stop-Script }  # opening the two windows may go on
})

function Step-Window {
    $script:ticks++
    Step-Script
    if ($page -eq 'work' -and $job) {  # where there is nothing to measure the bar moves on a little, but never to the end
        $go.bar += ($go.limit - $go.bar) * 0.005
        Show-Bar
    }
    if ($page -eq 'drag' -and $ticks % 10 -eq 0) {  # the extension has started the program: it is in Chrome
        $f = New-Object IO.FileInfo "$data\server.json"
        if ($f.Exists -and $f.LastWriteTime -gt $dragged) { Show-End $true }
    }
}
$timer = New-Object Windows.Threading.DispatcherTimer
$timer.Interval = [TimeSpan]::FromMilliseconds(100)
$timer.Add_Tick({ Step-Window })
if ($Load) { return }
$window.Add_ContentRendered({ $timer.Start(); Start-Check })
[void]$window.ShowDialog()
