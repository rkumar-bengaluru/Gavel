# Probe task_exists (design 5.3): whether exactly this task exists at exactly this path, through Schedule.Service
# COM GetFolder(path).GetTask(name) (no wildcards). Only 0x80070002 (file not found) and 0x80070003 (path not
# found) mean false; any other HRESULT, access denied included, fails. Task Scheduler itself answers 0x80070003
# for a folder this user may not read, so false means "no such task that this user can see".
$folder = $GavelParams.path
if ($folder -ne '\') { $folder = $folder.TrimEnd('\') }
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
try {
    $null = $scheduler.GetFolder($folder).GetTask($GavelParams.task)
    $true
} catch {
    $ex = $_.Exception
    if ($ex -is [Management.Automation.MethodInvocationException] -and $null -ne $ex.InnerException) { $ex = $ex.InnerException }
    $code = '{0:X8}' -f $ex.HResult
    if ($code -ne '80070002' -and $code -ne '80070003') { throw }
    $Error.RemoveAt(0)
    $false
}
