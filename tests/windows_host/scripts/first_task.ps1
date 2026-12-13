# Test fixture (M4a Task 2): the first scheduled task, by path then name, that the probe patterns accept.
Get-ScheduledTask | Where-Object { $_.TaskPath -match '^\\([^\\/:*?"<>|\[\]]+\\)*$' -and $_.TaskName -match '^[^\\/:*?"<>|\[\]]{1,238}$' } |
    Sort-Object TaskPath, TaskName | Select-Object -First 1 | ForEach-Object { [ordered]@{ path = $_.TaskPath; task = $_.TaskName } }
