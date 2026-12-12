# Probe svc_events_since (design 5.3): Service Control Manager events in the System log since t0, with the
# given ids, whose first parameter is the service's display name. Oldest first; state is 7036's second one.
$s = Get-Service -Name $GavelParams.name
$display = $s.get_DisplayName()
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
$t0 = [DateTime]::new((ConvertTo-GavelUtcTicks $GavelParams.t0), [DateTimeKind]::Utc)
$ids = @($GavelParams.ids -split ',' | ForEach-Object { [int]$_ })
# FilterHashtable reads StartTime as local time whatever its Kind, so it gets the local time; the exact UTC
# comparison below then drops anything the millisecond XPath bound let through.
$filter = @{ LogName = 'System'; ProviderName = 'Service Control Manager'; Id = $ids; StartTime = $t0.ToLocalTime() }
try {
    $events = @(Get-WinEvent -FilterHashtable $filter -ErrorAction Stop)
} catch {
    if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound,*') { throw }
    $Error.RemoveAt(0)  # "no events" is an answer, not a fault; anything else still fails
    $events = @()
}
$events | Where-Object {
    $_.TimeCreated.ToUniversalTime() -ge $t0 -and [string]$_.Properties[0].Value -eq $display
} | Sort-Object RecordId | ForEach-Object {
    $state = $null
    if ($_.Id -eq 7036) { $state = [string]$_.Properties[1].Value }
    [ordered]@{ id = $_.Id; time = $_.TimeCreated.ToUniversalTime().ToString('o'); state = $state }
}
