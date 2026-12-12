# Test fixture (M4a C14): the enum tables as .NET defines them, keyed by integer value.
$null = Get-Service -Name 'EventLog'
Import-Module ScheduledTasks
function ConvertTo-GavelTable([Type] $t) {
    $table = [ordered]@{}
    foreach ($v in [Enum]::GetValues($t)) { $table[[string][int]$v] = $v.ToString() }
    $table
}
[ordered]@{
    status = ConvertTo-GavelTable ([System.ServiceProcess.ServiceControllerStatus])
    start = ConvertTo-GavelTable ([System.ServiceProcess.ServiceStartMode])
    task = ConvertTo-GavelTable ([Microsoft.PowerShell.Cmdletization.GeneratedTypes.ScheduledTask.StateEnum])
}
