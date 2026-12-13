# Test fixture (M4b-1 Task 6): the ProcessPriorityClass table as .NET defines it, keyed by integer value.
$table = [ordered]@{}
foreach ($v in [Enum]::GetValues([System.Diagnostics.ProcessPriorityClass])) { $table[[string][int]$v] = $v.ToString() }
[ordered]@{ priority = $table }
