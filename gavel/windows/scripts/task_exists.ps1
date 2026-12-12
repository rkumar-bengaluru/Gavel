# Probe task_exists (design 5.3): whether exactly this task exists at exactly this path. Only the
# ScheduledTasks "not found" fault means false; any other fault fails.
try {
    $found = @(Get-ScheduledTask -TaskPath $GavelParams.path -TaskName $GavelParams.task -ErrorAction Stop)
} catch {
    if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound*') { throw }
    $Error.RemoveAt(0)
    $found = @()
}
@($found | Where-Object { $_.TaskPath -eq $GavelParams.path -and $_.TaskName -eq $GavelParams.task }).Count -eq 1
