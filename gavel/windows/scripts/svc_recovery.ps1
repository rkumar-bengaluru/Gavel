# Probe svc_recovery (design 5.3, M4a C5): the service's registry FailureActions blob, a SERVICE_FAILURE_ACTIONS
# (reset period in seconds at 0, action count at 12, then (type, delay_ms) DWORD pairs from 20), and the
# FailureActionsOnNonCrashFailures flag. No blob means no recovery actions.
$s = Get-Service -Name $GavelParams.name
$key = Get-Item -LiteralPath ('HKLM:\SYSTEM\CurrentControlSet\Services\' + $s.get_ServiceName())
$types = 'none', 'restart', 'reboot', 'run_command'
$blob = $key.GetValue('FailureActions')
$reset = 0
$actions = @()
if ($null -ne $blob) {
    if ($blob -isnot [byte[]] -or $blob.Length -lt 20) { throw 'FailureActions is not a SERVICE_FAILURE_ACTIONS blob' }
    $reset = [BitConverter]::ToUInt32($blob, 0)
    $count = [BitConverter]::ToUInt32($blob, 12)
    if ($blob.Length -lt 20 + 8 * $count) { throw "FailureActions is too short for $count actions" }
    $actions = @(for ($i = 0; $i -lt $count; $i++) {
        $type = [BitConverter]::ToUInt32($blob, 20 + 8 * $i)
        if ($type -ge $types.Count) { throw "FailureActions holds unknown action type $type" }
        [ordered]@{ type = $types[$type]; delay_ms = [BitConverter]::ToUInt32($blob, 24 + 8 * $i) }
    })
}
$flag = $key.GetValue('FailureActionsOnNonCrashFailures')
[ordered]@{ actions = $actions; reset_s = $reset; non_crash_failures = ($null -ne $flag -and [int]$flag -ne 0) }
