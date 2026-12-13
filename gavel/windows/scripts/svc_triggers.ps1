# Probe svc_triggers (design 5.3, M4a C5): the service's registry TriggerInfo\<n> subkeys (Type, Action, GUID),
# in subkey order. A missing TriggerInfo key means no triggers; an unreadable one fails.
$s = Get-Service -Name $GavelParams.name
$key = Get-Item -LiteralPath ('HKLM:\SYSTEM\CurrentControlSet\Services\' + $s.get_ServiceName())
$types = @{ 1 = 'device_interface_arrival'; 2 = 'ip_address_availability'; 3 = 'domain_join';
    4 = 'firewall_port_event'; 5 = 'group_policy'; 6 = 'network_endpoint'; 7 = 'custom_system_state_change';
    20 = 'custom'; 30 = 'aggregate' }
$actions = @{ 1 = 'start'; 2 = 'stop' }
$info = $key.OpenSubKey('TriggerInfo')
if ($null -ne $info) {
    $info.GetSubKeyNames() | Sort-Object { [int]$_ } | ForEach-Object {
        $t = $info.OpenSubKey($_)
        $type = [int]$t.GetValue('Type')
        $action = [int]$t.GetValue('Action')
        $guid = $t.GetValue('GUID')
        if (-not $actions.ContainsKey($action)) { throw "trigger $_ has unknown action $action" }
        if ($guid -isnot [byte[]] -or $guid.Length -ne 16) { throw "trigger $_ has no 16-byte GUID" }
        $name = if ($types.ContainsKey($type)) { $types[$type] } else { "type_$type" }
        [ordered]@{ type = $name; action = $actions[$action]; subtype = [Guid]::new($guid).ToString() }
    }
}
