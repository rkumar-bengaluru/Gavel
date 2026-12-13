# Probe proc_snapshot (design 5.3): processes by pid ("pid:N") or by name ("name:X", with or without .exe),
# from Win32_Process. path, cmdline and owner are null where this user may not read them.
$kind, $value = $GavelParams.target -split ':', 2
if ($kind -eq 'pid' -and [long]$value -gt [uint32]::MaxValue) {
    $procs = @()  # no such process id
} elseif ($kind -eq 'pid') {
    $procs = @(Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $([long]$value)")
} else {
    $procs = @(Get-CimInstance -ClassName Win32_Process | Where-Object {
        $_.Name -eq $value -or $_.Name -eq ($value + '.exe') })  # -eq ignores case: X matches X.EXE, not X.com
}
$procs | Sort-Object ProcessId | ForEach-Object {
    $owner = $null
    $o = Invoke-CimMethod -InputObject $_ -MethodName GetOwner -ErrorAction Ignore
    if ($null -ne $o -and $o.ReturnValue -eq 0 -and $o.User) {
        $owner = if ($o.Domain) { $o.Domain + '\' + $o.User } else { $o.User }
    }
    $start = $null
    if ($null -ne $_.CreationDate) { $start = $_.CreationDate.ToUniversalTime().ToString('o') }
    [ordered]@{
        pid = [long]$_.ProcessId; name = $_.Name; path = $_.ExecutablePath; cmdline = $_.CommandLine
        start_time = $start; parent_pid = [long]$_.ParentProcessId; owner = $owner
    }
}
