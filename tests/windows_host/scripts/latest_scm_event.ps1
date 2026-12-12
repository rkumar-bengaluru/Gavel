# Test fixture (M4a Task 2): the newest Service Control Manager event that names a service in its first
# parameter and carries binary data (7000, 7023, 7024, 7031, 7034), with the installed service it names, found
# by display name (independently of the probe's binary decoding), or nothing.
$filter = @{ LogName = 'System'; ProviderName = 'Service Control Manager'; Id = 7000, 7023, 7024, 7031, 7034 }
try {
    $events = @(Get-WinEvent -FilterHashtable $filter -MaxEvents 50 -ErrorAction Stop)
} catch {
    if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound,*') { throw }
    $Error.RemoveAt(0)
    $events = @()
}
$services = @(Get-Service)
$found = $null
foreach ($e in $events) {
    $display = [string]$e.Properties[0].Value
    $match = @($services | Where-Object { $_.get_DisplayName() -eq $display })
    if ($match.Count -eq 1 -and $match[0].get_ServiceName() -match '^[A-Za-z0-9_.\-]{1,256}$') {
        $found = [ordered]@{ service = $match[0].get_ServiceName(); id = $e.Id; time = $e.TimeCreated.ToUniversalTime().ToString('o') }
        break
    }
}
if ($null -ne $found) { $found }
