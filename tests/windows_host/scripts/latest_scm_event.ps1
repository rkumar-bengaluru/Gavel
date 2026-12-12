# Test fixture (M4a Task 2): the newest Service Control Manager 7040 event (start type changed) and the
# service it names (param4), or nothing.
$e = Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Service Control Manager'; Id = 7040 } -MaxEvents 1 -ErrorAction Ignore
foreach ($x in @($e)) {
    [ordered]@{ service = [string]$x.Properties[3].Value; time = $x.TimeCreated.ToUniversalTime().ToString('o') }
}
