# Test fixture (M4a Task 2 fix round 1): the first scheduled task, by path then name, that has never run
# (LastTaskResult 267011, SCHED_S_TASK_HAS_NOT_RUN) and whose path and name the probe patterns accept.
Get-ScheduledTask |
    Where-Object { $_.TaskPath -match '^\\([^\\/:*?"<>|\[\]]+\\)*$' -and $_.TaskName -match '^[^\\/:*?"<>|\[\]]{1,238}$' } |
    Sort-Object TaskPath, TaskName |
    Where-Object { (Get-ScheduledTaskInfo -InputObject $_).LastTaskResult -eq 267011 } |
    Select-Object -First 1 |
    ForEach-Object { [ordered]@{ path = $_.TaskPath; task = $_.TaskName } }
