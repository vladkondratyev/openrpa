<#
  Массовая установка GebRPA Task Mining на рабочие места Windows (GPO, SCCM, вручную от администратора).

  .\install-taskmining.ps1 -Server https://rpa.company.ru -Token <RPA_DISCOVERY_TOKEN> -Pyz .\gebrpa-taskmining-1.1.0.pyz `
                           [-Salt <соль ИБ>] [-Actions] [-IncludeApps "excel*,1cv8*,chrome*"] [-TitleMode strict]
  .\install-taskmining.ps1 -Uninstall

  Что делает:
   1. копирует агент в %ProgramFiles%\GebRPA\TaskMining (проверьте SHA-256 из релиза до установки);
   2. пишет политику организации %ProgramData%\GebRPA-TaskMining\policy.json — пользователи её не ослабят;
   3. создаёт задание планировщика «GebRPA Task Mining»: при входе любого пользователя, с окном агента
      (pythonw, без консоли). Пользовательская папка с журналом — %LOCALAPPDATA%\GebRPA-TaskMining.

  Нужен Python 3.8+ (python.org или встраиваемый). Перед установкой — письменное согласие сотрудников
  или иное основание по 152-ФЗ и ТК РФ: при управляемой установке агент не спрашивает согласие сам.
#>
param(
  [string]$Server, [string]$Token, [string]$Pyz, [string]$Salt = "", [switch]$Actions,
  [string]$IncludeApps = "", [ValidateSet("strict","masked","app_only")][string]$TitleMode = "strict",
  [string]$WorkHours = "08:00-20:00", [switch]$Uninstall
)
$ErrorActionPreference = "Stop"
$Dir = Join-Path $env:ProgramFiles "GebRPA\TaskMining"
$PolicyDir = Join-Path $env:ProgramData "GebRPA-TaskMining"
$Task = "GebRPA Task Mining"

if ($Uninstall) {
  Unregister-ScheduledTask -TaskName $Task -Confirm:$false -ErrorAction SilentlyContinue
  Remove-Item -Recurse -Force $Dir, $PolicyDir -ErrorAction SilentlyContinue
  Write-Host "Удалено. Локальные журналы пользователей: %LOCALAPPDATA%\GebRPA-TaskMining"
  exit 0
}
if (-not $Server -or -not $Token -or -not $Pyz) { throw "Нужны -Server, -Token и -Pyz" }
$py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $py) { throw "Не найден pythonw.exe (Python 3.8+)" }

New-Item -ItemType Directory -Force $Dir, $PolicyDir | Out-Null
Copy-Item $Pyz (Join-Path $Dir "gebrpa-taskmining.pyz") -Force
$policy = [ordered]@{
  server = $Server.TrimEnd("/"); token = $Token; actions = [bool]$Actions; upload_every = 300; keep_local_days = 7
  policy = [ordered]@{ title_mode = $TitleMode; work_hours = $WorkHours
                       include_apps = @($IncludeApps.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
}
if ($Salt) { $policy.salt = $Salt }
$policyFile = Join-Path $PolicyDir "policy.json"
$policy | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $policyFile
# токен в политике: читать могут пользователи и система, менять — только администраторы
icacls $policyFile /inheritance:r /grant:r "Administrators:F" "SYSTEM:F" "Users:R" | Out-Null

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$(Join-Path $Dir 'gebrpa-taskmining.pyz')`" run --window"
$trigger = New-ScheduledTaskTrigger -AtLogOn
$principal = New-ScheduledTaskPrincipal -GroupId "S-1-5-32-545" -RunLevel Limited   # BUILTIN\Users, без прав администратора
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $Task -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "Готово: $Dir, политика $policyFile, задание «$Task» при входе пользователя."
