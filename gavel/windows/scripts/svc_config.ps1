# Probe svc_config (design 5.3): start mode, delayed auto-start, account, image path and dependencies. Account
# and image path come from the service's registry key (ObjectName; ImagePath unexpanded): Win32_Service gives a
# standard user nulls for some services (LSM, McmSvc, ...) whose key is readable.
$s = Get-Service -Name $GavelParams.name
$n = $s.get_ServiceName()
$key = Get-Item -LiteralPath "HKLM:\SYSTEM\CurrentControlSet\Services\$n"
$raw = [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
$image = $key.GetValue('ImagePath', $null, $raw)
if ($image -isnot [string] -or $image -eq '') { throw "service $n has no ImagePath" }
$account = $key.GetValue('ObjectName')  # absent for some per-user service instances: null
if ($null -ne $account -and $account -isnot [string]) { throw "service $n has a non-string ObjectName" }
$delayed = $key.GetValue('DelayedAutostart')
[ordered]@{
    name = $n
    start_mode = $s.get_StartType().ToString()
    delayed_auto = ($null -ne $delayed -and [int]$delayed -ne 0)
    start_name = $account
    path_name = $image
    depends_on = @($s.get_ServicesDependedOn() | ForEach-Object { $_.get_ServiceName() } | Sort-Object)
}
