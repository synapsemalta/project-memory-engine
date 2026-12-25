# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
#
# Installs Project Memory Setup on Windows 10 or 11 (64-bit). In PowerShell:
#
#     irm https://github.com/synapsemalta/project-memory-engine/releases/latest/download/install.ps1 | iex
#
# It fetches the installer of the release, compares its fingerprint (SHA-256) with the one below and opens it. The installer
# works for your account alone and asks for no administrator. What Setup then does, you decide in its window.
# The fetched file is deleted again at the end.

& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'    # Windows PowerShell's progress bar makes a download many times slower
    $version = '8.3.1'
    $sha256 = '8612a8a544ac03ad891283ebe3833e2ca5ddb879fc4fa9785b5c4dbaf4ac3365'
    $page = 'https://github.com/synapsemalta/project-memory-engine'
    $name = "Project-Memory-$version-Windows-Setup.exe"

    if ([Environment]::OSVersion.Platform -ne 'Win32NT') {
        Write-Host "This line is for Windows. For Mac and Linux there is another one: $page#get-it"
        return
    }
    if (-not [Environment]::Is64BitOperatingSystem) {
        Write-Host 'Project Memory needs a 64-bit Windows. This one is 32-bit.'
        return
    }

    $folder = Join-Path ([IO.Path]::GetTempPath()) ('project-memory-' + [Guid]::NewGuid())
    $file = Join-Path $folder $name
    try {
        $null = New-Item -ItemType Directory -Path $folder
        Write-Host "Fetching $name (about 100 MB). This takes a moment ..."
        try {
            Invoke-WebRequest -Uri "$page/releases/download/v$version/$name" -OutFile $file -UseBasicParsing
        } catch {
            Write-Host "The download did not work, so nothing was installed: $($_.Exception.Message)"
            Write-Host "Please try again later, or take the file from $page/releases yourself."
            return
        }
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $sha256) {
            Write-Host 'The file that arrived is not the released one (its fingerprint does not match), so nothing was installed.'
            Write-Host "Please try again. If it happens again, tell us: $page/issues"
            return
        }
        Write-Host 'It is the released file. The installer opens now: go through it, and leave the last box ticked to open Setup.'
        try {
            $installer = Start-Process -FilePath $file -PassThru
        } catch {
            Write-Host "Windows did not let the installer start: $($_.Exception.Message)"
            Write-Host 'Some Windows 11 PCs have Smart App Control on. It blocks new programs without a paid signature, like this one.'
            return
        }
        $null = $installer.Handle               # without this, Windows PowerShell forgets how the installer ended
        $installer.WaitForExit()
        if ($installer.ExitCode -ne 0) {
            Write-Host 'The installer was closed before it had finished. To try again, use the same line.'
            return
        }
        Write-Host ''
        Write-Host 'Project Memory Setup is installed (you find it in the Start menu). Tick your AI apps in its window, add a project'
        Write-Host 'folder and press Install / update. Then open a new chat in that folder and tell it something worth keeping.'
    } finally {
        Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue
    }
}
