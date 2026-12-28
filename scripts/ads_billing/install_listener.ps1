# Run interactively as the dedicated Windows user only after channel approval.
[CmdletBinding(SupportsShouldProcess)]
param(
  [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9_-]{1,40}$')][string]$Device,
  [Parameter(Mandatory)][string]$Pythonw,
  [Parameter(Mandatory)][string]$Workspace,
  [Parameter(Mandatory)][string]$Root,
  [Parameter(Mandatory)][string]$State
)
$ErrorActionPreference = 'Stop'
$task = 'ADS-Billing-Listener'
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$scriptPath = Join-Path $PSScriptRoot 'listener.py'
foreach ($path in @($scriptPath,$Pythonw,$Workspace,$Root,$State,
  (Join-Path $Workspace '.venv\Scripts\python.exe'),
  (Join-Path $Workspace 'batch_download_all_stores.py'), (Join-Path $State 'data'))) {
  if (!(Test-Path -LiteralPath $path) -or ![IO.Path]::IsPathFullyQualified($path)) { throw 'Missing absolute path' }
}
if ((Split-Path $Pythonw -Leaf) -ne 'pythonw.exe') { throw 'Use Python 3.13 pythonw.exe' }
$python = Join-Path (Split-Path $Pythonw) 'python.exe'
& $python -B -c 'import redis,sys; assert sys.version_info[:2]==(3,13)'
if ($LASTEXITCODE -ne 0) { throw 'Check Python and redis-py' }
if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) { throw 'Task exists' }
foreach ($file in @('delivery.dpapi','device.txt','redis.dpapi')) {
  if (Test-Path -LiteralPath (Join-Path $State $file)) { throw 'Existing device state. Review before installation.' }
}
if (!$PSCmdlet.ShouldProcess($account,'Register ADS listener at interactive logon and start')) { return }
& $python -B $scriptPath --state $State --enroll $Device
if ($LASTEXITCODE -ne 0) { throw 'Device enrollment failed' }
$arguments = '-B "{0}" --state "{1}" --workspace "{2}" --root "{3}"' -f $scriptPath,$State.TrimEnd('\'),$Workspace.TrimEnd('\'),$Root.TrimEnd('\')
$action = New-ScheduledTaskAction -Execute $Pythonw -Argument $arguments -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -Principal $principal | Out-Null
Start-ScheduledTask -TaskName $task
