# Probe proc_alive (design 5.3): whether process pid is running and started at start_time (the PID-reuse
# guard). Both times come from Win32_Process CreationDate, the clock proc_snapshot reports, compared in ticks.
# A start_time with no offset is UTC.
$inv = [Globalization.CultureInfo]::InvariantCulture
$want = [DateTimeOffset]::Parse($GavelParams.start_time, $inv, [Globalization.DateTimeStyles]::AssumeUniversal).UtcTicks
$id = [long]$GavelParams.pid
$p = @()
if ($id -le [uint32]::MaxValue) { $p = @(Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $id") }
$p.Count -eq 1 -and $null -ne $p[0].CreationDate -and $p[0].CreationDate.ToUniversalTime().Ticks -eq $want
