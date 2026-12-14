# Host facts (M4a Task 3, read at startup through probe_host_info): the shell's version and edition and the OS build,
# and (M4b-1 D25) whether this token is elevated: a read-only .NET call, WindowsPrincipal.IsInRole('Administrators').
$v = $PSVersionTable
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
[ordered]@{ ps_version = $v.PSVersion.ToString(); ps_edition = [string]$v.PSEdition; os_build = [Environment]::OSVersion.Version.Build
            elevated = [bool]$principal.IsInRole('Administrators') }
