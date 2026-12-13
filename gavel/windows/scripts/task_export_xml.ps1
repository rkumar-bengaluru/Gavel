# Probe task_export_xml (design 5.3): the task's definition as Task Scheduler XML.
$t = @(Get-ScheduledTask -TaskPath $GavelParams.path -TaskName $GavelParams.task |
    Where-Object { $_.TaskPath -eq $GavelParams.path -and $_.TaskName -eq $GavelParams.task })
if ($t.Count -ne 1) { throw [Management.Automation.ItemNotFoundException]::new('no task with exactly that path and name') }
[ordered]@{ xml = [string](Export-ScheduledTask -InputObject $t[0]) }
