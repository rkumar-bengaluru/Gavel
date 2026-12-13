$exe = (Get-Process -Id $PID).Path
$child = Start-Process -FilePath $exe -ArgumentList '-NoProfile', '-NonInteractive', '-Command', 'Start-Sleep 60' -NoNewWindow -PassThru
[IO.File]::WriteAllText($GavelParams.pid_file, [string]$child.Id)
Start-Sleep 60
