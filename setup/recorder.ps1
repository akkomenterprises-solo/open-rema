<#
Turns a PC with Windows 10 or 11, 32-bit or 64-bit, that stays plugged in into a recorder of open-rema.

    setup\recorder.cmd              shows the plan and asks what to do
    setup\recorder.cmd -Do Check    shows the plan and changes nothing

Two things change in Windows: the PC no longer sleeps while plugged in, and one scheduled task
fetches every 30 minutes, also when nobody is signed in. Both can be undone from the same menu.
Nothing is installed: a portable Python is downloaded into this folder.

Keep this file as UTF-8 with BOM. Without it Windows PowerShell 5.1 garbles the Greek messages.
#>
param([ValidateSet('Ask', 'Check', 'Install', 'Undo', 'Status')][string]$Do = 'Ask')

# Comes first, and the file avoids newer syntax such as -in, so that Windows 7 can still read this answer.
if ([Environment]::OSVersion.Version.Major -lt 10) {
    Write-Host 'Χρειάζονται Windows 10 ή 11. Αυτό το PC έχει παλιότερα. Δεν άλλαξε τίποτα.' -ForegroundColor Red
    exit 1
}

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # drawing the progress bar slows a download down
# the first versions of Windows 10 do not offer TLS 1.2 on their own
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$root = Split-Path $PSScriptRoot
$taskName = 'open-rema collect'
$python = Join-Path $root 'python\python.exe'
$database = Join-Path $root 'data\rema.sqlite'
$powerBefore = Join-Path $root 'data\power-before.json'
$patience = 4  # minutes to wait for the first fetch

# The 32-bit build runs on 32-bit and on 64-bit Windows. 3.13.17 is the last 3.13 that python.org built for Windows.
# Hashes: python.org/ftp/python/index-windows.json and pypi.org/pypi/tzdata/2026.6/json, read on 25/12/2026.
$downloads = @(
    @{
        Name = 'Python 3.13.17'
        Url = 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embeddable-win32.zip'
        Sha256 = 'e7baeafa21fb09898ab9b21cc95f4e1a1d945b725f3d2586c31767831aeea927'
    }
    @{
        Name = 'tzdata 2026.6'  # when the clocks change in Athens
        Url = 'https://files.pythonhosted.org/packages/0a/66/9a06c2227fedfd4919f0eaaa8b94377d9730882a7e4f95823c9a331ab5e1/tzdata-2026.6-py2.py3-none-any.whl'
        Sha256 = '0a10eec6e13ef16b627fabed9a5f2ba61a62b1c67f327305f4e7e412a70b4aec'
    }
)

function Assert-Folder {
    if (-not (Test-Path (Join-Path $root 'rema\__main__.py'))) {
        throw 'Λείπει ο φάκελος rema. Βγάλε πρώτα ολόκληρο το zip, π.χ. στο C:\open-rema.'
    }
    # a synced or temporary folder can lose or lock the database
    $drive = [IO.DriveInfo][IO.Path]::GetPathRoot($root)
    if ($drive.DriveType -ne 'Fixed' -or $root -match '\\(OneDrive[^\\]*|Temp|Downloads)(\\|$)') {
        throw "Ο φάκελος $root δεν κάνει για μόνιμη θέση. Μετάφερέ τον στον δίσκο, π.χ. στο C:\open-rema, και ξανάνοιξέ το από εκεί."
    }
}

function Get-PowerFacts {
    # SYSTEM_POWER_CAPABILITIES. powercfg /a knows it too, but answers in the language of the PC.
    if (-not ('Rema.Power' -as [type])) {
        Add-Type -Namespace Rema -Name Power -MemberDefinition '[DllImport("powrprof.dll")] public static extern uint CallNtPowerInformation(int level, IntPtr input, int inputSize, byte[] output, int outputSize);'
    }
    $raw = New-Object byte[] 76
    if ([Rema.Power]::CallNtPowerInformation(4, [IntPtr]::Zero, 0, $raw, $raw.Length) -ne 0) {
        throw 'Τα Windows δεν είπαν πώς κοιμάται αυτό το PC.'
    }
    Add-Type -AssemblyName System.Windows.Forms
    [pscustomobject]@{
        Lid       = [bool]$raw[2]
        AlwaysOn  = [bool]$raw[20]  # Modern Standby: a dark screen already means sleep
        PluggedIn = [Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus -ne 'Offline'
    }
}

function Get-PowerSettings($facts) {
    # Everything that can put the PC to sleep while plugged in. We want each of them at 0, "never".
    $all = @(
        @{ Text = 'ύπνος'; Group = 'SUB_SLEEP'; Setting = 'STANDBYIDLE' }
        @{ Text = 'αδρανοποίηση'; Group = 'SUB_SLEEP'; Setting = 'HIBERNATEIDLE' }
        if ($facts.AlwaysOn) {
            @{ Text = 'σβήσιμο οθόνης'; Group = 'SUB_VIDEO'; Setting = 'VIDEOIDLE' }
            # a locked PC, or one that restarted and waits for a sign-in, goes dark in under a minute
            @{ Text = 'σβήσιμο κλειδωμένης οθόνης'; Group = 'SUB_VIDEO'; Setting = 'VIDEOCONLOCK' }
        }
        if ($facts.Lid) { @{ Text = 'ύπνος με κλειστό καπάκι'; Group = 'SUB_BUTTONS'; Setting = 'LIDACTION' } }
    )
    foreach ($s in $all) {
        # The last two hex numbers are "plugged in" and "on battery", in every language of Windows.
        $hex = [regex]::Matches((powercfg /qh SCHEME_CURRENT $s.Group $s.Setting | Out-String), '0x[0-9a-fA-F]{8}')
        if ($hex.Count -ge 2) {
            [pscustomobject]@{
                Text = $s.Text; Group = $s.Group; Setting = $s.Setting
                Value = [Convert]::ToInt64($hex[$hex.Count - 2].Value, 16)
            }
        }
    }
}

function Set-PowerValue($setting, [long]$value) {
    powercfg /setacvalueindex SCHEME_CURRENT $setting.Group $setting.Setting $value
    if ($LASTEXITCODE -ne 0) { throw "Τα Windows δεν δέχτηκαν τη ρύθμιση «$($setting.Text)»." }
}

function Test-Python {
    if (-not (Test-Path $python)) { return $false }
    & $python -c 'import ssl, sqlite3, rema.store, rema.model'  # rema.model asks tzdata about Athens
    $LASTEXITCODE -eq 0
}

function Install-Python {
    if (Test-Python) { return }
    $dir = Split-Path $python
    if (Test-Path $dir) { Remove-Item $dir -Recurse -Force }  # left half-done by an earlier try
    New-Item -ItemType Directory $dir | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    foreach ($file in $downloads) {
        Write-Host "Κατεβάζω: $($file.Name)"
        $zip = Join-Path $dir 'download.zip'
        Invoke-WebRequest $file.Url -OutFile $zip -UseBasicParsing
        if ((Get-FileHash $zip).Hash -ne $file.Sha256) { throw "Το αρχείο $($file.Name) δεν κατέβηκε σωστά. Ξαναδοκίμασε." }
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $dir)
        Remove-Item $zip
    }
    # A portable Python looks only where its ._pth file says: in its own folder, and next to it for rema.
    $paths = Get-ChildItem $dir -Filter 'python*._pth'
    Set-Content $paths.FullName "$($paths.BaseName).zip", '.', '..' -Encoding ascii
    if (-not (Test-Python)) { throw 'Η Python κατέβηκε, αλλά δεν τρέχει σε αυτό το PC.' }
}

function New-RecorderTask {
    $action = New-ScheduledTaskAction -Execute (Join-Path $root 'python\pythonw.exe') -Argument '-m rema collect' -WorkingDirectory $root
    # :15 and :45, because the laptop asks the same sources at :00 and :30
    $clock = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(15) -RepetitionInterval (New-TimeSpan -Minutes 30)
    $boot = New-ScheduledTaskTrigger -AtStartup
    $boot.Delay = 'PT1M'  # give the network a moment
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
    # S4U runs with nobody signed in, for example after an update restarts the PC, and stores no password
    $who = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType S4U -RunLevel Limited
    New-ScheduledTask -Action $action -Trigger $clock, $boot -Settings $settings -Principal $who `
        -Description 'open-rema: μία λήψη από MeteoAlarm και Open-Meteo κάθε 30 λεπτά'
}

function Show-Plan($facts, $power) {
    $sleep = foreach ($s in $power) {
        $now = if ($s.Value -eq 0) { 'ήδη ποτέ' }
        elseif ($s.Setting -eq 'LIDACTION') { 'ναι → όχι' }
        elseif ($s.Value -lt 60) { "$($s.Value)″ → ποτέ" }
        else { "$([math]::Round($s.Value / 60))′ → ποτέ" }
        "$($s.Text) $now"
    }
    Write-Host "open-rema: καταγραφέας σε PC που μένει ανοιχτό`nΦάκελος: $root`n"
    Write-Host 'Το στήσιμο κάνει αυτά:'
    Write-Host "  1. $(if (Test-Python) { 'Η Python είναι ήδη μέσα στον φάκελο.' } else { 'Κατεβάζει την Python μέσα στον φάκελο, 10 MB από το python.org και το pypi.org. Δεν εγκαθιστά τίποτα.' })"
    Write-Host "  2. Στην πρίζα το PC δεν κοιμάται: $($sleep -join ', ')."
    Write-Host "  3. Εργασία των Windows «$taskName»: μία λήψη στις :15 και στις :45, και χωρίς να έχει συνδεθεί κανείς."
    if (-not $facts.PluggedIn) { Write-Host "`nΤώρα είναι στη μπαταρία. Βάλ' το στην πρίζα, αλλιώς θα κοιμηθεί." -ForegroundColor Yellow }
}

function Test-Sources {
    # Windows fetches a missing root certificate only when its own client asks. Python cannot.
    foreach ($url in 'https://feeds.meteoalarm.org/', 'https://ensemble-api.open-meteo.com/v1/ensemble?latitude=38&longitude=23&hourly=precipitation&models=icon_eu_eps&forecast_days=1') {
        $answer = Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 30
        $off = [math]::Abs(([DateTimeOffset]::UtcNow - [DateTimeOffset]::Parse($answer.Headers['Date'])).TotalSeconds)
        if ($off -gt 120) {
            throw "Το ρολόι του PC διαφέρει $([math]::Round($off / 60)) λεπτά από το διαδίκτυο. Διόρθωσέ το πρώτα, γιατί κάθε λήψη γράφει την ώρα της."
        }
    }
}

function Show-Status {
    if (-not (Test-Path $python)) { Write-Host 'Δεν έχει στηθεί ακόμη.'; return }
    Push-Location $root
    try { & $python -m rema status --gap 45 } finally { Pop-Location }  # 45 shows even one missing fetch
}

function Install-Recorder($facts, $power) {
    Install-Python
    Test-Sources
    New-Item -ItemType Directory -Force (Split-Path $powerBefore) | Out-Null
    if (-not (Test-Path $powerBefore)) { ConvertTo-Json @($power) | Set-Content $powerBefore -Encoding utf8 }
    foreach ($s in $power) { Set-PowerValue $s 0 }
    powercfg /setactive SCHEME_CURRENT

    Write-Host "`nΔοκιμάζω την εργασία..."
    $asked = Get-Date
    Register-ScheduledTask -TaskName $taskName -InputObject (New-RecorderTask) -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    # The proof is the recorder's own file. The first PC reported result 0, yet its "last run" time never matched.
    do {
        Start-Sleep -Seconds 2
        $wrote = (Test-Path $database) -and (Get-Item $database).LastWriteTime -ge $asked
        $busy = (Get-ScheduledTask -TaskName $taskName).State -eq 'Running'
    } until (($wrote -and -not $busy) -or (Get-Date) -gt $asked.AddMinutes($patience))
    $code = (Get-ScheduledTaskInfo -TaskName $taskName).LastTaskResult
    Show-Status
    if (-not $wrote -or $code -ne 0) {
        throw "Η δοκιμαστική λήψη δεν πέτυχε. Κωδικός των Windows: $code. Η εργασία έμεινε στη θέση της και ξαναδοκιμάζει κάθε 30 λεπτά. Σε μισή ώρα άνοιξε πάλι το recorder.cmd και πάτα 2."
    }

    Write-Host "`nΈτοιμο. Γράφει κάθε 30 λεπτά. Άφησέ το στην πρίζα και στο δίκτυο." -ForegroundColor Green
    if ($facts.AlwaysOn) {
        Write-Host "Η οθόνη μένει αναμμένη, γιατί σε αυτό το PC σβηστή οθόνη σημαίνει ύπνος. Χαμήλωσε τη φωτεινότητα$(if ($facts.Lid) { ' και άφησε το καπάκι ανοιχτό' })."
    }
}

function Undo-Recorder {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        Write-Host "Έφυγε η εργασία «$taskName»."
    }
    if (Test-Path $powerBefore) {
        foreach ($s in (Get-Content $powerBefore -Raw -Encoding utf8 | ConvertFrom-Json)) { Set-PowerValue $s $s.Value }
        powercfg /setactive SCHEME_CURRENT
        Remove-Item $powerBefore
        Write-Host 'Οι ρυθμίσεις ύπνου γύρισαν όπως ήταν.'
    }
    Write-Host "Ό,τι κατέβηκε και ό,τι γράφτηκε μένει στον φάκελο $root."
}

function Start-Elevated([string]$what) {
    try {
        Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Do $what"
    } catch { Write-Host 'Δεν δόθηκε άδεια διαχειριστή. Δεν άλλαξε τίποτα.' }
}

if ($MyInvocation.InvocationName -eq '.') { return }  # loaded for a test: nothing runs

$elevated = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
try {
    Assert-Folder
    if ($Do -eq 'Status') { Show-Status; return }
    $facts = Get-PowerFacts
    $power = @(Get-PowerSettings $facts)
    if ('Ask', 'Check' -contains $Do) { Show-Plan $facts $power }
    if ($Do -eq 'Ask') {
        Write-Host "`n  1  Στήσε το`n  2  Δείξε αν γράφει`n  3  Γύρνα τα Windows όπως ήταν`n  Enter  Τίποτα"
        switch (Read-Host "`nΤι θέλεις") {
            '1' { Start-Elevated Install }
            '2' { Show-Status }
            '3' { Start-Elevated Undo }
        }
    }
    if ('Install', 'Undo' -contains $Do) {
        if (-not $elevated) { throw 'Χρειάζεται άδεια διαχειριστή. Άνοιξε το setup\recorder.cmd και διάλεξε από εκεί.' }
        if ($Do -eq 'Install') { Install-Recorder $facts $power } else { Undo-Recorder }
    }
} catch {
    Write-Host "`nΣΤΑΜΑΤΗΣΕ: $($_.Exception.Message)" -ForegroundColor Red
    $failed = $true
}
if ('Install', 'Undo' -contains $Do) { Read-Host "`nΠάτα Enter για να κλείσει" | Out-Null }
if ($failed) { exit 1 }
