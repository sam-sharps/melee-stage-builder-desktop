[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Executable,
    [switch]$StopActive
)
# Keep the same process handles from path inspection through shutdown.
$targetPath=[IO.Path]::GetFullPath($Executable)
$processName=[IO.Path]::GetFileNameWithoutExtension($targetPath)
$ErrorActionPreference='Stop'
$targets=New-Object Collections.ArrayList
$ids=@(); $closed=@(); $forced=@()
try {
    foreach($p in @(Get-Process -Name $processName -ErrorAction SilentlyContinue)) {
        $keep=$false
        try {
            # Pin the process before inspecting identity or sending any action.
            $null=$p.Handle
            if($p.HasExited){continue}
            if([string]::Equals($p.MainModule.FileName, $targetPath,
                               [StringComparison]::OrdinalIgnoreCase)) {
                $null=$targets.Add($p); $ids+=@($p.Id); $keep=$true
            }
        } catch {
            if(-not $p.HasExited){throw}
        } finally {
            if(-not $keep){$p.Dispose()}
        }
    }
    if($StopActive) {
        foreach($p in $targets) {
            try {
                if(-not $p.HasExited){[void]$p.CloseMainWindow()}
            } catch {
                if(-not $p.HasExited){throw}
            }
        }
        $deadline=[DateTime]::UtcNow.AddSeconds(8)
        foreach($p in $targets) {
            $remaining=[Math]::Max(0, [int]($deadline-[DateTime]::UtcNow).TotalMilliseconds)
            if(-not $p.HasExited -and -not $p.WaitForExit($remaining)) {
                try {
                    $p.Kill(); $forced+=@($p.Id)
                } catch {
                    if(-not $p.HasExited){throw}
                }
            }
        }
        $deadline=[DateTime]::UtcNow.AddSeconds(5)
        foreach($p in $targets) {
            $remaining=[Math]::Max(0, [int]($deadline-[DateTime]::UtcNow).TotalMilliseconds)
            if(-not $p.HasExited -and -not $p.WaitForExit($remaining)) {
                throw 'Dolphin did not exit; the build has not started.'
            }
            $closed+=@($p.Id)
        }
    }
    @{pids=@($ids);closed_pids=@($closed);forced_pids=@($forced)} | ConvertTo-Json -Compress
} finally {
    foreach($p in $targets){$p.Dispose()}
}
