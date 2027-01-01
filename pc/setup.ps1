# 1_연결하기.cmd 가 실행한다. 복사해 둔 GitHub 열쇠를 이 PC에만 암호화해 저장하고, 매일 수집 작업을 등록한다.
param([switch]$TaskOnly, [switch]$DryRun)
$ErrorActionPreference = 'Stop'
$home2 = Join-Path $env:USERPROFILE '.mungyeong-grant'
$script = Join-Path $PSScriptRoot 'pc_collect.py'
$taskName = '문경큰사람마을 공고 수집'

function Stop-WithMessage($text) { Write-Host "`n$text" -ForegroundColor Yellow; exit 1 }

if (-not $TaskOnly) {
    $token = ([string](Get-Clipboard -Raw)).Trim()
    if ($token -notmatch '^github_pat_\w{40,}$') {
        Stop-WithMessage "복사된 GitHub 열쇠가 없습니다.`nGitHub 화면에서 열쇠 옆의 복사 단추를 누른 뒤, 이 파일을 다시 두 번 눌러 주세요."
    }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    try {
        $null = Invoke-RestMethod 'https://api.github.com/repos/sexyjis1980-creator/mungyeong-grant-dashboard' -Headers @{ Authorization = "Bearer $token" }
    } catch { Stop-WithMessage "GitHub가 이 열쇠를 받아 주지 않았습니다. 인터넷 연결을 확인하거나 열쇠를 다시 만들어 주세요." }
    $null = New-Item -ItemType Directory -Force $home2
    ConvertTo-SecureString $token -AsPlainText -Force | ConvertFrom-SecureString | Set-Content -Encoding ascii (Join-Path $home2 'token.txt')
    Set-Clipboard -Value ' '
    Remove-Variable token
    Write-Host "`n열쇠를 이 PC에 암호화해 저장했습니다."
}

$pythonw = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'
if (-not (Test-Path $pythonw)) { Stop-WithMessage "Python을 찾지 못했습니다: $pythonw" }
$arguments = "-B `"$script`""
if ($DryRun) { $arguments += ' --dry-run'; $taskName += ' 시험' }
$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory (Split-Path $PSScriptRoot)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive
$options = @{ TaskName = $taskName; Action = $action; Settings = $settings; Principal = $principal; Force = $true }
if (-not $DryRun) { $options.Trigger = New-ScheduledTaskTrigger -Daily -At '08:50' }
$null = Register-ScheduledTask @options
Start-ScheduledTask -TaskName $taskName
Write-Host "매일 오전 8시 50분 수집을 등록했습니다. (PC가 꺼져 있었으면 켠 뒤에 실행됩니다)"
Write-Host "첫 수집을 시작했습니다. 이 창은 닫으셔도 됩니다."