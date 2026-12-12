# Probe task_info (design 5.3): the task's state name, last run, last result and next run (UTC, or null).
# A task that has never run reports LastTaskResult 267011 (SCHED_S_TASK_HAS_NOT_RUN) and the LastRunTime
# sentinel 1999-11-30 (local); either gives last_run null.
$t = @(Get-ScheduledTask -TaskPath $GavelParams.path -TaskName $GavelParams.task |
    Where-Object { $_.TaskPath -eq $GavelParams.path -and $_.TaskName -eq $GavelParams.task })
if ($t.Count -ne 1) { throw [Management.Automation.ItemNotFoundException]::new('no task with exactly that path and name') }
$i = Get-ScheduledTaskInfo -InputObject $t[0]
function ConvertTo-GavelUtc($d) { if ($null -eq $d) { $null } else { $d.ToUniversalTime().ToString('o') } }
$result = [long]$i.LastTaskResult
$last = $i.LastRunTime
if ($result -eq 267011 -or ($null -ne $last -and $last.Date -eq [DateTime]::new(1999, 11, 30))) { $last = $null }
[ordered]@{
    state = $t[0].State.ToString()
    last_run = ConvertTo-GavelUtc $last
    last_result = $result
    next_run = ConvertTo-GavelUtc $i.NextRunTime
}
