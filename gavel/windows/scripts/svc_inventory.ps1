# Probe svc_inventory (M6 D13): every service's key name, display name and status name, for the live-inventory repair.
# Enumeration only: Get-Service with no argument lists the services and reads nothing else, so this script takes no
# parameters and changes nothing.
Get-Service | Sort-Object { $_.get_ServiceName() } | ForEach-Object {
    [ordered]@{ name = $_.get_ServiceName(); display_name = [string]$_.get_DisplayName(); status = $_.get_Status().ToString() }
}
