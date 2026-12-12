# Probe svc_dependents (design 5.3): the services that depend on this one, with their status names.
# get_DependentServices() throws when the caller may not enumerate dependents; the property would say "none".
$s = Get-Service -Name $GavelParams.name
$s.get_DependentServices() | Sort-Object { $_.get_ServiceName() } | ForEach-Object {
    [ordered]@{ name = $_.get_ServiceName(); status = $_.get_Status().ToString() }
}
