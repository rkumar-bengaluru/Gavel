# Gavel harness action task_restore_xml (M4b-1 D12): register a scheduled task again from the XML exported by the
# snapshot. Every parameter is read from the decoded JSON ($GavelParams) and passed as a parameter value, never
# interpolated into a command. Never forced: if a task already exists at that path and name, Register-ScheduledTask
# fails and nothing is overwritten. Stored credentials are not restored: the task registers under the current
# principal (the documented caveat).
$GavelXml = $GavelParams.xml
$GavelPath = $GavelParams.path
$GavelName = $GavelParams.name
if ($GavelXml -isnot [string] -or $GavelPath -isnot [string] -or $GavelName -isnot [string]) {
  throw 'task_restore_xml: xml, path and name must be strings'
}
$null = Register-ScheduledTask -Xml $GavelXml -TaskPath $GavelPath -TaskName $GavelName
[ordered]@{ registered = $true; path = $GavelPath; name = $GavelName }
