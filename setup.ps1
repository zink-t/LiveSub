# Puts LiveSub into a folder of the viewer's choice, installs what it needs there, and tells Chrome how to start it.
# Nothing goes into the system Python. Administrator rights are only asked for to open a folder that Windows protects, such as one
# in Program Files; everything else runs without them. installer\window.ps1 is the window in front of it.
#   setup.ps1 [-Target D:\LiveSub]   install; without a target LiveSub stays in the folder it is in
#   setup.ps1 -Update                fetch the newest parsers for web sites
#   setup.ps1 -Check                 only tell what is there
param(
    [switch]$Update, [switch]$Check,
    [switch]$Report,  # tell the progress in lines for the window: "::kind text"
    [string]$Target = '',
    [long]$Owner = 0,  # the window that Windows' question about rights belongs to: it stays behind the others without one
    [string]$Japanese = 'Windows.Globalization.JapanesePhoneticAnalyzer',  # what tells how kanji are read
    [string]$Hosts = 'HKCU:\Software\Google\Chrome\NativeMessagingHosts',
    [string]$EdgeHosts = '',
    # The Python for computers that have none: the Python Software Foundation's own package, which runs from any folder.
    # Three places have the same file; the last two are in China. Only exactly this file is used, wherever it comes from.
    [string]$From = 'https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg https://nuget.azure.cn/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg https://repo.huaweicloud.com/artifactory/api/nuget/v3/nuget-remote/python/3.12.10/python.3.12.10.nupkg',
    [string]$Sum = 'BBDA4DCF688A94211B62D50968A91B38F305D0B8D1ECD90269F74A86F8A0A4FCEBB7CA162A0753A47691EB3DF0C964009BD3D8194C6FD19AFAE8D5FD01E1CC0F'
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$utf8 = New-Object System.Text.UTF8Encoding $false
$name = 'com.livesub.host'
# A custom -Hosts path isolates tests and custom installs from the browser keys.
if (-not $PSBoundParameters.ContainsKey('Hosts') -and -not $EdgeHosts) {
    $EdgeHosts = 'HKCU:\Software\Microsoft\Edge\NativeMessagingHosts'
}
$registries = @($Hosts)
if ($EdgeHosts -and $EdgeHosts -ne $Hosts) { $registries += $EdgeHosts }
$source = $PSScriptRoot
$old_ = Join-Path $env:USERPROFILE '.livesub'  # where versions before 3.1 kept everything
$program = 'extension', 'livesub', 'installer', 'knowledge', 'install.bat', 'setup.ps1', 'requirements*.txt', 'README.md', '技术文档.md', '测试结果-*.md'

function Say([string]$Kind, [string]$Text) {
    if ($Report) { [Console]::Out.WriteLine("::$Kind $($Text -replace '\r?\n', ' / ')") } elseif ($Kind -in 'step', 'note') { Write-Host $Text }
}

function Test-Python([string[]]$Command) {
    # Prints the interpreter's path if its version is supported (64-bit 3.10 to 3.13).
    # Only a file that exists counts: without the version asked for, the launcher `py` prints a list of those it has.
    # Warnings of a working Python must not end the search, and in UTF-8 a path with Chinese characters arrives whole.
    $ErrorActionPreference = 'Continue'
    $code = 'import sys; print(sys.executable if (3,10) <= sys.version_info[:2] <= (3,13) and sys.maxsize > 2**32 else str())'
    $exe = $Command[0]
    $rest = @($Command | Select-Object -Skip 1) + @('-X', 'utf8', '-c', $code)
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { return '' }
    try { $path = [string](& $exe @rest 2>$null | Select-Object -Last 1) } catch { return '' }
    if ($path -and (Test-Path -LiteralPath $path -PathType Leaf)) { return $path }
    return ''
}

function Find-Python {
    foreach ($c in @('py', '-3.12'), @('py', '-3.13'), @('py', '-3.11'), @('py', '-3.10'), @('python'), @('python3')) {
        $found = Test-Python $c
        if ($found) { return $found }
    }
    # Its own installer does not put it on the path unless asked to, and one that was installed just now is not on ours.
    foreach ($v in '312', '313', '311', '310') {
        foreach ($place in "$env:LOCALAPPDATA\Programs\Python\Python$v\python.exe", "$env:ProgramFiles\Python$v\python.exe") {
            if ((Test-Path -LiteralPath $place) -and (Test-Python $place)) { return $place }
        }
    }
    return ''
}

function Find-Browser([string]$Exe, [string]$Vendor) {
    foreach ($k in 'HKCU:', 'HKLM:') {
        $p = (Get-ItemProperty "$k\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\$Exe" -ErrorAction SilentlyContinue).'(default)'
        if ($p -and (Test-Path -LiteralPath $p.Trim('"'))) { return $p.Trim('"') }
    }
    foreach ($base in $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA) {
        $p = "$base\$Vendor\Application\$Exe"
        if (Test-Path -LiteralPath $p) { return $p }
    }
    return ''
}

function Test-Japanese {
    # Whether this Windows knows how Japanese is read. LiveSub asks the same function.
    try {
        $reader = [type]"$Japanese,Windows.Globalization,ContentType=WindowsRuntime"  # called in one go with the next line it is not found
        return @($reader::GetWords([string][char]0x65E5)).Count -gt 0
    } catch { return $false }
}

function Get-Installed {
    foreach ($registry in $registries) {
      try {
        $file = (Get-Item -LiteralPath "$registry\$name" -ErrorAction Stop).GetValue('')
        $bat = ([IO.File]::ReadAllText($file) | ConvertFrom-Json).path
        if (Test-Path -LiteralPath $bat) { return Split-Path (Split-Path $bat) }
      } catch { }
    }
    return ''
}

function Get-Data([string]$Folder) {
    # Settings, models and the Python environment stay beside the program; those of an earlier version stay where they are.
    $own = Join-Path $Folder 'data'
    if (-not (Test-Path -LiteralPath $own)) {
        foreach ($x in 'venv', 'models', 'config.json') { if (Test-Path -LiteralPath (Join-Path $old_ $x)) { return $old_ } }
    }
    return $own
}

function Test-Target([string]$Folder) {
    # What is wrong with this folder, in words for the viewer.
    if ($Folder -notmatch '^[A-Za-z]:\\[^<>"|?*:/]+$') { return '请选择本地磁盘上的文件夹（如 D:\LiveSub）' }
    if ($Folder -match '[%;]') { return '路径不能包含 % 或 ; 字符' }
    if ($Folder.Length -gt 90) { return '路径过长，请选择较浅目录（如 D:\LiveSub）' }
    if ("$Folder\" -like "$env:SystemRoot\*") { return '不能安装在 Windows 系统目录中' }
    if ((Test-Path -LiteralPath $Folder) -and -not (Test-Path -LiteralPath "$Folder\livesub\host.bat") -and -not (Test-Path -LiteralPath "$Folder\data\venv") -and @(Get-ChildItem -LiteralPath $Folder -Force | Select-Object -First 1).Count) {
        return '目标目录非空，请选择空目录'
    }
    return ''
}

function Test-Folder {
    # Whether LiveSub can be put there: '' if so, 'rights' if Windows does not let this user, else what is wrong.
    try {
        New-Item -ItemType Directory -Force $Target, $data | Out-Null
        [IO.File]::WriteAllText("$data\test", ''); [IO.File]::Delete("$data\test")
        return ''
    } catch {
        for ($e = $_.Exception; $e; $e = $e.InnerException) { if ($e -is [UnauthorizedAccessException]) { return 'rights' } }
        return $_.Exception.Message
    }
}

function Open-Folder {
    # Windows asks the viewer, then makes this one folder and lets them write in it. Nothing else runs with those rights.
    # The user is named by number: whoever consents may be somebody else.
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $system = "$env:SystemRoot\System32"
    $i = New-Object Diagnostics.ProcessStartInfo "$system\cmd.exe", "/d /c `"mkdir `"$Target`" & `"$system\icacls.exe`" `"$Target`" /grant `"*${user}:(OI)(CI)M`"`""
    $i.UseShellExecute = $true; $i.WindowStyle = 'Hidden'
    $i.Verb = 'runas'
    if ($Owner) { $i.ErrorDialog = $true; $i.ErrorDialogParentHandle = [IntPtr]$Owner }
    try { [Diagnostics.Process]::Start($i).WaitForExit(); return $true } catch { return $false }
}

function Get-Hash_([string]$File, [switch]$Long) {
    $algorithm = if ($Long) { [Security.Cryptography.SHA512]::Create() } else { [Security.Cryptography.SHA256]::Create() }
    try {
        $stream = [IO.File]::OpenRead($File)
        try { return [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-', '') }
        finally { $stream.Dispose() }
    } finally { $algorithm.Dispose() }
}

function Move-Old([string]$From, [string]$To) {
    # Until version 3.9.5 two folders had Chinese names.
    if (-not (Test-Path -LiteralPath $From)) { return }
    New-Item -ItemType Directory -Force $To | Out-Null
    Get-ChildItem -LiteralPath $From -File -Force | Where-Object { -not (Test-Path -LiteralPath "$To\$($_.Name)") } | ForEach-Object { [IO.File]::Move($_.FullName, "$To\$($_.Name)") }
    if (-not @(Get-ChildItem -LiteralPath $From -Force).Count) { [IO.Directory]::Delete($From) }
}

function Copy-Program([string]$To, [string]$Before, [string]$Data) {
    # Topics that the viewer changed are kept; the new version is put beside them as "….json.new".
    $known = @{}
    $list = Join-Path $Data 'shipped.json'
    if (Test-Path -LiteralPath $list) { ([IO.File]::ReadAllText($list) | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $known[($_.Name -replace '^知识库\\', 'knowledge\')] = $_.Value } }
    Move-Old "$To\知识库" "$To\knowledge"
    $shipped = [ordered]@{}
    foreach ($item in Get-Item -Path ($program | ForEach-Object { Join-Path ([Management.Automation.WildcardPattern]::Escape($source)) $_ }) -Force) {
        foreach ($f in $(if ($item.PSIsContainer) { Get-ChildItem -LiteralPath $item.FullName -Recurse -File -Force } else { $item })) {
            $rel = $f.FullName.Substring($source.TrimEnd('\').Length + 1)
            if ($rel -match '(^|\\)__pycache__\\') { continue }
            $dest = Join-Path $To $rel
            New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
            if ($rel -like 'knowledge\*') {
                $new = $shipped[$rel] = Get-Hash_ $f.FullName
                $present = @($dest; if ($Before) { Join-Path $Before $rel; Join-Path $Before ($rel -replace '^knowledge', '知识库') }) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
                if ($present -and (Get-Hash_ $present) -notin $new, $known[$rel]) {
                    if ($present -ne $dest) { [IO.File]::Copy($present, $dest, $true) }
                    if ($known[$rel] -ne $new) { [IO.File]::Copy($f.FullName, "$dest.new", $true) }
                    continue
                }
            }
            [IO.File]::Copy($f.FullName, $dest, $true)
        }
    }
    foreach ($had in 'knowledge', '知识库') {  # topics that the viewer added
        if (-not $Before -or $Before -eq $To -or -not (Test-Path -LiteralPath "$Before\$had")) { continue }
        Get-ChildItem -LiteralPath "$Before\$had" -Filter *.json -File | Where-Object { -not (Test-Path -LiteralPath "$To\knowledge\$($_.Name)") } | ForEach-Object { [IO.File]::Copy($_.FullName, "$To\knowledge\$($_.Name)") }
    }
    [IO.File]::WriteAllText($list, ($shipped | ConvertTo-Json), $utf8)
}

function Get-Bar {
    # Since version 24.1 pip can write the progress of downloads in lines.
    $ErrorActionPreference = 'Continue'
    $version = [string](& $py -m pip --version 2>$null)
    return $version -match '^pip (\d+)\.(\d+)' -and ([int]$Matches[1] -gt 24 -or ($Matches[1] -eq '24' -and $Matches[2] -ne '0'))
}

function Get-Sites {
    # Where pip should look, the fastest first: from mainland China the usual site is slow, or not there at all. Nothing if the user has told pip where to look.
    $ErrorActionPreference = 'Continue'
    $sites = @(& $py -I (Join-Path $source 'livesub\mirrors.py') 2>$null | Where-Object { $_ -match '^https://\S+$' })
    if ($sites) { Say log "sites: $sites" }
    return $sites
}

function Invoke-Pip {
    # One site after the other. What was downloaded completely stays in pip's cache.
    if ($null -eq $script:sites) { $script:sites = @(Get-Sites) }
    if (-not $script:sites) { Invoke-Pip1 @args; return }
    try {
        for ($i = 0; $i -lt $script:sites.Count; $i++) {
            $env:PIP_INDEX_URL = $script:sites[$i]
            try { Invoke-Pip1 @args; return } catch {
                Say log "${env:PIP_INDEX_URL}: $($_.Exception.Message)"
                if ($i -eq $script:sites.Count - 1) { throw }
            }
        }
    } finally { Remove-Item Env:PIP_INDEX_URL -ErrorAction SilentlyContinue }
}

function Invoke-Pip1 {
    $ErrorActionPreference = 'Continue'
    $try = $args -contains '-Try'  # it does no harm if it fails
    $args = @($args | Where-Object { $_ -ne '-Try' })
    if (-not $Report) { & $py -m pip --disable-pip-version-check @args } else {
        $bar = if (Get-Bar) { 'raw' } else { 'off' }
        $last = [DateTime]::MinValue; $why = @()
        & $py -m pip --disable-pip-version-check @args --progress-bar $bar 2>&1 | ForEach-Object {
            $line = "$_".Trim()
            if ($try) { }
            elseif ($line -match '^Progress (\d+) of (\d+)$') {
                if ($Matches[1] -eq $Matches[2] -or ([DateTime]::Now - $last).TotalMilliseconds -gt 200) { $last = [DateTime]::Now; Say bytes "$($Matches[1]) $($Matches[2])" }
            } elseif ($line -match '^Downloading (\S+?)-\d\S*\.(whl|tar\.gz|zip)( \((.+)\))?$') { Say file "$($Matches[1] -replace '.*/') $($Matches[4])" }
            elseif ($line -like 'Installing collected packages*') { Say unpack '' }
            elseif ($line -like 'ERROR:*') { $why += $line.Substring(6).Trim() }
            if ($line -and $line -notlike 'Progress *') { Say log $line }
        }
    }
    if ($LASTEXITCODE -ne 0 -and -not $try) { throw "组件下载失败，请检查网络后重试（已下载部分会保留）。$(if ($why) { "`n$($why[-1])" })" }
}

function Stop-Backend {
    # Files of a program that is running cannot be replaced. The extension starts it again.
    try {
        $id = ([IO.File]::ReadAllText("$data\server.json") | ConvertFrom-Json).pid
        if ((Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$id)").CommandLine -match '-m livesub\s*$') { Stop-Process -Id $id -Force; Start-Sleep 1 }
    } catch { }
}

function Get-File([string]$Url, [string]$File) {
    # Tells how far it has got in the same way as for pip. Windows' own proxy settings are used.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $ask = [Net.HttpWebRequest]::Create($Url)
    $ask.Timeout = 15000; $ask.ReadWriteTimeout = 20000
    $answer = $ask.GetResponse()
    $out = [IO.File]::Create($File)
    try {
        $in = $answer.GetResponseStream(); $all = $answer.ContentLength
        $some = New-Object byte[] 65536; $now = 0; $last = [DateTime]::MinValue
        while (($n = $in.Read($some, 0, $some.Length)) -gt 0) {
            $out.Write($some, 0, $n); $now += $n
            if (([DateTime]::Now - $last).TotalMilliseconds -gt 200 -and $now -lt $all) { $last = [DateTime]::Now; Say bytes "$now $all" }
        }
    } finally { $out.Close(); $answer.Close() }
}

function Install-Python {
    # Into LiveSub's own folder: nothing else on the computer is changed, and it goes when the folder is deleted.
    $own = Join-Path $data 'python'
    $exe = Join-Path $own 'python.exe'
    if (Test-Python $exe) { return $exe }
    $tmp = Join-Path $data 'tmp'
    New-Item -ItemType Directory -Force $tmp | Out-Null
    $zip = Join-Path $tmp 'python.zip'
    Say step '未检测到 Python，正在下载…'
    Say file 'Python'
    $why = ''
    foreach ($url in $From -split ' ') {
        try {
            Get-File $url $zip
            $why = if ((Get-Hash_ $zip -Long) -eq $Sum) { '' } else { '下载文件校验失败。' }
        } catch { $e = $_.Exception; while ($e.InnerException) { $e = $e.InnerException }; $why = $e.Message }
        if (-not $why) { break }
        Say log "${url}: $why"
    }
    if ($why) { throw "Python 下载失败，请检查网络后重试。`n$why" }
    Say step '正在解压 Python…'
    Remove-Item -LiteralPath $own -Recurse -Force -ErrorAction SilentlyContinue
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $files = [IO.Compression.ZipFile]::OpenRead($zip)
    try {  # python.exe comes last: where it is, everything is
        foreach ($f in $files.Entries | Where-Object { $_.Name -and $_.FullName -like 'tools/*' } | Sort-Object { $_.FullName -eq 'tools/python.exe' }) {
            $to = Join-Path $own $f.FullName.Substring(6)
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to))
            [IO.Compression.ZipFileExtensions]::ExtractToFile($f, $to, $true)
        }
    } finally { $files.Dispose() }
    Remove-Item -LiteralPath $zip -Force
    if (-not (Test-Python $exe)) { throw 'Python 无法运行，LiveSub 需要 64 位 Windows 10/11。' }
    return $exe
}

try {
    $gpu = ''
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {  # not with Select-Object -First: that ends the program early, which then counts as failed
        try { $gpu = [string]@(& nvidia-smi --query-gpu=name --format=csv,noheader)[0] } catch { }
        if ($LASTEXITCODE -ne 0) { $gpu = '' }
    }
    $before = Get-Installed

    if ($Check) {
        $python = Find-Python
        if (-not $python -and $before) { $python = Test-Python "$(Get-Data $before)\python\python.exe" }
        Say check ([ordered]@{
            python = $python; version = $(if ($python) { [string](& $python -X utf8 -c 'import sys; print(sys.version.split()[0])') })
            gpu = $gpu; japanese = Test-Japanese
            chrome = Find-Browser 'chrome.exe' 'Google\Chrome'
            edge = Find-Browser 'msedge.exe' 'Microsoft\Edge'
            preferEdge = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice' -ErrorAction SilentlyContinue).ProgId -like 'MSEdge*'
            before = $before; own = [bool]($before -and (Test-Path -LiteralPath "$before\data")); data = $(if ((Get-Data 'C:\none') -eq $old_) { $old_ } else { '' })
        } | ConvertTo-Json -Compress)
        exit 0
    }

    if (-not $Target) { $Target = $source }
    $Target = $Target.Trim().Trim('"').TrimEnd('\')
    if ($Target -ne $source) {
        $wrong = Test-Target $Target
        if ($wrong) { throw $wrong }
    }
    $data = Get-Data $Target
    $venv = Join-Path $data 'venv'
    $py = Join-Path $venv 'Scripts\python.exe'
    $ready = Join-Path $data 'ready'
    $wrong = Test-Folder
    if ($wrong -eq 'rights') {
        Say step '目录受系统保护，请在 UAC 弹窗中确认授权…'
        $other = "$($Target.Substring(0, 3))LiveSub"
        if (-not (Open-Folder)) { throw ('未获得写入权限。{0}请重试并允许授权，或更换路径（如 {1}）' -f "`n", $other) }
        $wrong = Test-Folder
        if ($wrong -eq 'rights') { throw "目录仍无写入权限，请更换路径（如 $other）" }
    }
    if ($wrong) { throw "无法写入 ${Target}：$wrong" }

    if ($Target -ne $source) {
        Say step "正在复制文件至 $Target…"
        Copy-Program $Target $before $data
    }
    Move-Old "$data\歌词" "$data\lyrics"

    # Lyrics that came along; those that are there already stay.
    if (Test-Path -LiteralPath "$source\lyrics") {
        New-Item -ItemType Directory -Force "$data\lyrics" | Out-Null
        Get-ChildItem -LiteralPath "$source\lyrics" -Filter *.json -File | Where-Object { -not (Test-Path -LiteralPath "$data\lyrics\$($_.Name)") } | ForEach-Object { [IO.File]::Copy($_.FullName, "$data\lyrics\$($_.Name)") }
    }
    Say python ''
    if ((Test-Path -LiteralPath $py) -and -not (Test-Python $py)) {  # the Python it was made with is gone
        Stop-Backend
        Remove-Item -LiteralPath $venv, $ready -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (-not (Test-Path -LiteralPath $py)) {
        $found = Find-Python
        if (-not $found) { $found = Install-Python }
        Say step "正在使用 $found 创建虚拟环境…"
        & $found -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw '创建 Python 虚拟环境失败。' }
    }

    # The recognition needs two libraries of Microsoft's that many programs bring along, but Windows itself does not.
    $bare = -not (Test-Path -LiteralPath "$env:SystemRoot\System32\msvcp140_1.dll") -or (Test-Path -LiteralPath "$venv\msvcp140_1.dll")
    $mute = -not (Test-Japanese) -or (Test-Path -LiteralPath "$venv\Lib\site-packages\janome")
    $lists = @('requirements.txt') + $(if ($gpu) { 'requirements-gpu.txt' }) + $(if ($bare) { 'requirements-msvc.txt' }) + $(if ($mute) { 'requirements-kana.txt' })
    $want = ($lists | ForEach-Object { Get-Hash_ (Join-Path $source $_) }) -join ' '
    $have = if (Test-Path -LiteralPath $ready) { [IO.File]::ReadAllText($ready).Trim() } else { 'nothing' }
    if ($have -eq '' -and -not $mute) { $have = $want }  # by a version that did not write down what it installed; the needs are the same
    if ($Update -or $have -ne $want) {
        Stop-Backend
        # Unpacking needs as much room again: on the drive that was chosen, not on C:.
        $tmp = Join-Path $data 'tmp'
        New-Item -ItemType Directory -Force $tmp | Out-Null
        $env:TMP = $env:TEMP = $tmp
        if (-not $env:PIP_CACHE_DIR -and -not (Test-Path -LiteralPath "$env:LOCALAPPDATA\pip\cache")) { $env:PIP_CACHE_DIR = Join-Path $tmp 'pip' }
        if ($have -ne $want) {
            if ($Report -and -not (Get-Bar)) { Invoke-Pip install --upgrade pip -Try }  # it could not tell how a download is getting on
            if ($gpu) { Say step '正在安装核心依赖与 NVIDIA GPU 加速组件（约 1.5 GB）…' } else { Say step "正在安装核心依赖（约 $(if ($mute) { 180 } else { 160 }) MB）…" }
            Say total ($(if ($gpu) { 1490000000 } else { 160000000 }) + $(if ($mute) { 20000000 } else { 0 }))
            Invoke-Pip install @($lists | ForEach-Object { '-r'; Join-Path $source $_ })
            [IO.File]::WriteAllText($ready, $want)
        }
        if ($Update) {
            Say step '正在更新网站解析组件…'
            Invoke-Pip install --upgrade streamlink yt-dlp
        }
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }

    # Chrome looks here to find the program that the extension may start.
    Say register ''
    $id = (Get-Content -LiteralPath (Join-Path $source 'livesub\extension_id.txt') -Raw).Trim()
    $manifest = Join-Path $data 'host.json'
    $text = [ordered]@{
        name = $name; description = 'LiveSub'; type = 'stdio'
        path = Join-Path $Target 'livesub\host.bat'
        allowed_origins = @("chrome-extension://$id/")
    } | ConvertTo-Json
    [IO.File]::WriteAllText($manifest, $text, $utf8)
    foreach ($registry in $registries) {
        New-Item -Path "$registry\$name" -Force | Out-Null
        Set-Item -Path "$registry\$name" -Value $manifest
    }

    Say done "$Target|$data"
    if (-not $Report) { Write-Host ''; Write-Host '安装完成。' -ForegroundColor Green }
} catch {
    Say error $_.Exception.Message
    if (-not $Report) { Write-Host ''; Write-Host $_.Exception.Message -ForegroundColor Red }
    exit 1
}
