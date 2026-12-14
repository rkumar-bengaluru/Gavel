# Test fixture (M4b-1 Task 6, F25): the first scheduled task, by path then name, that the probe patterns accept and
# whose NextRunTime is empty or the 1999-11-30 sentinel (a disabled task, or one with no trigger due).
Get-ScheduledTask |
    Where-Object { $_.TaskPath -match '^\\([^\\/:*?"<>|\[\]]+\\)*$' -and $_.TaskName -match '^[^\\/:*?"<>|\[\]]{1,238}$' } |
    Sort-Object TaskPath, TaskName |
    Where-Object { $n = (Get-ScheduledTaskInfo -InputObject $_).NextRunTime; $null -eq $n -or $n.Year -lt 2000 } |
    Select-Object -First 1 |
    ForEach-Object { [ordered]@{ path = $_.TaskPath; task = $_.TaskName } }
