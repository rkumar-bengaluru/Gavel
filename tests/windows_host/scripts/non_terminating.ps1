# A module-style function that does not honour the caller's ErrorActionPreference: a non-terminating error.
& { $ErrorActionPreference = 'Continue'; Write-Error 'gavel non-terminating' -ErrorId 'GavelNonTerminating'; 'value' } 2>$null
