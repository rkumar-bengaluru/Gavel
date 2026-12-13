# Probe svc_events_since (design 5.3): Service Control Manager events in the System log since t0, with the given
# ids, each with its binary data (event XML hex). Python matches the key name decoded from that data, never the
# localised display name or insertion strings. A t0 before the log's oldest record cannot be answered: fails.
$s = Get-Service -Name $GavelParams.name
$inv = [Globalization.CultureInfo]::InvariantCulture
$t0 = [DateTimeOffset]::Parse($GavelParams.t0, $inv, [Globalization.DateTimeStyles]::AssumeUniversal).UtcDateTime
$oldest = Get-WinEvent -LogName System -MaxEvents 1 -Oldest
if ($oldest.TimeCreated.ToUniversalTime() -gt $t0) { throw 'the System log starts after t0: events since t0 may be lost' }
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
$list = @($events | Where-Object { $_.TimeCreated.ToUniversalTime() -ge $t0 } | Sort-Object RecordId | ForEach-Object {
    $data = ([xml]$_.ToXml()).Event.EventData.Binary
    if ($data -isnot [string]) { $data = $null }  # missing: Python fails the probe
    [ordered]@{ id = $_.Id; time = $_.TimeCreated.ToUniversalTime().ToString('o'); data = $data }
})
[ordered]@{ service = $s.get_ServiceName(); events = $list }
