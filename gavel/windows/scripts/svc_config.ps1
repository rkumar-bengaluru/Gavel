# Probe svc_config (design 5.3): start mode, delayed auto-start (registry), account, image path, dependencies.
$s = Get-Service -Name $GavelParams.name
$n = $s.get_ServiceName()
$wql = $n.Replace('\', '\\').Replace("'", "\'")
$w = @(Get-CimInstance -ClassName Win32_Service -Filter "Name = '$wql'")
if ($w.Count -ne 1) { throw "Win32_Service holds $($w.Count) entries for service $n" }
$key = Get-Item -LiteralPath "HKLM:\SYSTEM\CurrentControlSet\Services\$n"
$delayed = $key.GetValue('DelayedAutostart')
[ordered]@{
    name = $n
    start_mode = $s.get_StartType().ToString()
    delayed_auto = ($null -ne $delayed -and [int]$delayed -ne 0)
    start_name = $w[0].StartName
    path_name = $w[0].PathName
    depends_on = @($s.get_ServicesDependedOn() | ForEach-Object { $_.get_ServiceName() } | Sort-Object)
}
