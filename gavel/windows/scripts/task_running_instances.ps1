# Probe task_running_instances (design 5.3): running instances of the task, from Schedule.Service COM
# GetRunningTasks(1) (hidden tasks included), filtered by the task's full path.
$full = $GavelParams.path + $GavelParams.task
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
@($scheduler.GetRunningTasks(1)) | Where-Object { $_.Path -eq $full } | ForEach-Object {
    [ordered]@{ instance_guid = [string]$_.InstanceGuid; current_action = $_.CurrentAction; engine_pid = [long]$_.EnginePID }
}
