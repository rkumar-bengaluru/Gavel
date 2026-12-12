# Probe proc_alive (design 5.3): whether process pid is running and started at start_time (the PID-reuse
# guard). Both times come from Win32_Process CreationDate, the clock proc_snapshot reports, compared in ticks.
function ConvertTo-GavelUtcTicks($v) {
    # PowerShell 7's ConvertFrom-Json turns ISO 8601 strings into DateTime; 5.1 leaves them strings. A time
    # with no offset is UTC either way.
    if ($v -is [DateTime]) {
        if ($v.Kind -eq [DateTimeKind]::Unspecified) { return [DateTime]::SpecifyKind($v, [DateTimeKind]::Utc).Ticks }
        return $v.ToUniversalTime().Ticks
    }
    $inv = [Globalization.CultureInfo]::InvariantCulture
    [DateTimeOffset]::Parse([string]$v, $inv, [Globalization.DateTimeStyles]::AssumeUniversal).UtcTicks
}
$want = ConvertTo-GavelUtcTicks $GavelParams.start_time
$id = [long]$GavelParams.pid
$p = @()
if ($id -le [uint32]::MaxValue) { $p = @(Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $id") }
$p.Count -eq 1 -and $null -ne $p[0].CreationDate -and $p[0].CreationDate.ToUniversalTime().Ticks -eq $want
