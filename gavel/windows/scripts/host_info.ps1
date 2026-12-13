# Host facts (M4a Task 3, read at startup through probe_host_info): the shell's version and edition and the OS build.
$v = $PSVersionTable
[ordered]@{ ps_version = $v.PSVersion.ToString(); ps_edition = [string]$v.PSEdition; os_build = [Environment]::OSVersion.Version.Build }
