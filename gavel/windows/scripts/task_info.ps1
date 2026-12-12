# Probe task_info (design 5.3): the task's state name, last run, last result and next run (UTC, or null).
$t = @(Get-ScheduledTask -TaskPath $GavelParams.path -TaskName $GavelParams.task |
    Where-Object { $_.TaskPath -eq $GavelParams.path -and $_.TaskName -eq $GavelParams.task })
if ($t.Count -ne 1) { throw [Management.Automation.ItemNotFoundException]::new('no task with exactly that path and name') }
$i = Get-ScheduledTaskInfo -InputObject $t[0]
function ConvertTo-GavelUtc($d) { if ($null -eq $d) { $null } else { $d.ToUniversalTime().ToString('o') } }
[ordered]@{
    state = $t[0].State.ToString()
    last_run = ConvertTo-GavelUtc $i.LastRunTime
    last_result = [long]$i.LastTaskResult
    next_run = ConvertTo-GavelUtc $i.NextRunTime
}
