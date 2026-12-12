# Probe svc_state (design 5.3): the service's canonical name and its status name.
# .NET getters are called as methods: property access would swallow their exceptions and yield $null.
$s = Get-Service -Name $GavelParams.name
[ordered]@{ name = $s.get_ServiceName(); status = $s.get_Status().ToString() }
