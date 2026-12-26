#Requires -Version 5.1
[CmdletBinding()]
param([ValidateSet("Install","Status","Run","Disable","Enable","Uninstall")]
      [string]$Action = "Status")

$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$taskName = "YINCE-Paper-Forward"
$arguments = "-B -m yince forward update"
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$existing = Get-ScheduledTask -TaskPath "\" -TaskName $taskName -ErrorAction SilentlyContinue

if ($existing) {
    $first = $existing.Actions[0]
    if ($existing.Actions.Count -ne 1 -or $first.Execute -ne $pythonw -or
        $first.WorkingDirectory -ne $root -or $first.Arguments -ne $arguments) {
        throw "A task with the same name belongs to another application or workspace."
    }
} elseif ($Action -ne "Install") {
    if ($Action -eq "Status") { Write-Output "Not installed"; return }
    throw "Task not found"
}

switch ($Action) {
    "Install" {
        if ([TimeZoneInfo]::Local.Id -ne "China Standard Time") {
            throw "The schedule expects a UTC+08:00 China Standard Time host."
        }
        if (-not (Test-Path -LiteralPath $pythonw)) { throw "Missing project virtual environment" }
        Push-Location -LiteralPath $root
        try {
            & $python -B -m yince forward verify
            if ($LASTEXITCODE -ne 0) { throw "A verified initialized ledger is required" }
        } finally { Pop-Location }
        if (-not $existing) {
            $job = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $root
            $times = @(
                New-ScheduledTaskTrigger -Daily -At "06:30"
                New-ScheduledTaskTrigger -Daily -At "16:30"
            )
            $user = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited
            $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
                -ExecutionTimeLimit (New-TimeSpan -Minutes 12) -AllowStartIfOnBatteries `
                -DontStopIfGoingOnBatteries -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 20)
            Register-ScheduledTask -TaskName $taskName -TaskPath "\" -Action $job -Trigger $times `
                -Principal $user -Settings $settings `
                -Description "YINCE local paper research. Records completed sessions only. No broker." | Out-Null
        }
    }
    "Disable" { Disable-ScheduledTask -InputObject $existing | Out-Null }
    "Enable" { Enable-ScheduledTask -InputObject $existing | Out-Null }
    "Run" { Start-ScheduledTask -InputObject $existing }
    "Uninstall" {
        Unregister-ScheduledTask -InputObject $existing -Confirm:$false
        Write-Output "Removed only the matching task. Paper records retained."
        return
    }
}
$task = Get-ScheduledTask -TaskName $taskName -TaskPath "\"
$info = Get-ScheduledTaskInfo -InputObject $task
[PSCustomObject]@{
    TaskName=$task.TaskName
    State=$task.State
    Triggers=$task.Triggers.StartBoundary -join ", "
    NextRun=$info.NextRunTime
    LastRun=$info.LastRunTime
    LastResult=$info.LastTaskResult
    HostTimezone=[TimeZoneInfo]::Local.Id
    WorkingDirectory=$root
}
