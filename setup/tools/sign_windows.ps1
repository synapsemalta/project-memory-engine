# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
# Sign Project Memory's own Windows executables (6.7.0 Windows build 2).
#
# Two modes, recorded in the report:
# - provided: a code-signing certificate supplied as a base64 PFX in PM_SIGNING_PFX_B64 with its
#   password in PM_SIGNING_PFX_PASSWORD (pipeline secrets). Use this for a stable test
#   certificate now, or the real certificate later (the build does not change).
# - self_signed_ephemeral: no certificate supplied, so a self-signed one is made for this build
#   only and removed afterwards. It proves the signing step; Windows does not trust it.
# A self-signed signature does not satisfy Smart App Control or SmartScreen on other PCs:
# those need a certificate from a CA in Microsoft's Trusted Root Program.
param(
    [Parameter(Mandatory=$true)][string]$FileList,
    [Parameter(Mandatory=$true)][string]$Report,
    [Parameter(Mandatory=$true)][string]$PublicCertificate
)
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -and $env:OS -ne 'Windows_NT') { throw 'Windows signing runs on Windows only.' }
$Files = @(Get-Content -LiteralPath $FileList -Encoding utf8 | Where-Object { $_.Trim() })
if ($Files.Count -eq 0) { throw 'Nothing to sign.' }
$mode = 'self_signed_ephemeral'
$cert = $null
$imported = $false
try {
    if ($env:PM_SIGNING_PFX_B64) {
        if (-not $env:PM_SIGNING_PFX_PASSWORD) { throw 'PM_SIGNING_PFX_PASSWORD is required with PM_SIGNING_PFX_B64.' }
        $pfx = Join-Path ([System.IO.Path]::GetTempPath()) ('pm-signing-' + [guid]::NewGuid().ToString('N') + '.pfx')
        try {
            [System.IO.File]::WriteAllBytes($pfx, [Convert]::FromBase64String($env:PM_SIGNING_PFX_B64))
            $secure = ConvertTo-SecureString $env:PM_SIGNING_PFX_PASSWORD -AsPlainText -Force
            $cert = Import-PfxCertificate -FilePath $pfx -CertStoreLocation Cert:\CurrentUser\My -Password $secure |
                Where-Object { $_.HasPrivateKey } | Select-Object -First 1
        } finally {
            Remove-Item -LiteralPath $pfx -Force -ErrorAction SilentlyContinue
        }
        if (-not $cert) { throw 'The supplied certificate has no private key.' }
        $mode = 'provided'
        $imported = $true
    } else {
        $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=Project Memory Setup (self-signed test build)' `
            -CertStoreLocation Cert:\CurrentUser\My -KeyExportPolicy NonExportable -NotAfter (Get-Date).AddDays(30)
    }
    # Read the key usage from the certificate itself (EnhancedKeyUsageList is a PowerShell
    # extension that is not on every certificate object in Windows PowerShell 5.1).
    $codeSigning = $cert.Extensions |
        Where-Object { $_ -is [System.Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension] } |
        ForEach-Object { $_.EnhancedKeyUsages } | Where-Object { $_.Value -eq '1.3.6.1.5.5.7.3.3' }
    if (-not $codeSigning) { throw 'The certificate is not a code-signing certificate.' }
    $signed = New-Object System.Collections.ArrayList
    foreach ($file in $Files) {
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw ('Missing file to sign: ' + $file) }
        $arguments = @{ FilePath = $file; Certificate = $cert; HashAlgorithm = 'SHA256' }
        if ($env:PM_SIGNING_TIMESTAMP_URL) { $arguments['TimestampServer'] = $env:PM_SIGNING_TIMESTAMP_URL }
        $null = Set-AuthenticodeSignature @arguments
        $check = Get-AuthenticodeSignature -LiteralPath $file
        # Valid for a trusted certificate; UnknownError is the expected chain status of a
        # self-signed one. Either way the signer must be exactly this certificate.
        if (-not $check.SignerCertificate -or $check.SignerCertificate.Thumbprint -ne $cert.Thumbprint -or
            ($check.Status -ne 'Valid' -and $check.Status -ne 'UnknownError')) {
            throw ('Signature check failed for ' + $file + ': ' + $check.Status + ' ' + $check.StatusMessage)
        }
        $null = $signed.Add([ordered]@{ file = [System.IO.Path]::GetFileName($file); status = [string]$check.Status;
                               sha256 = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant() })
    }
    [System.IO.File]::WriteAllBytes($PublicCertificate, $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Cert))
    [ordered]@{ mode = $mode; subject = $cert.Subject; thumbprint = $cert.Thumbprint;
                not_after = $cert.NotAfter.ToString('o');
                trusted_by_windows = ($mode -eq 'provided' -and @($signed | Where-Object { $_['status'] -ne 'Valid' }).Length -eq 0);
                timestamped = [bool]$env:PM_SIGNING_TIMESTAMP_URL; files = @($signed.ToArray()) } |
        ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $Report -Encoding utf8
} finally {
    if ($cert -and ($mode -eq 'self_signed_ephemeral' -or $imported)) {
        Remove-Item -LiteralPath ('Cert:\CurrentUser\My\' + $cert.Thumbprint) -Force -ErrorAction SilentlyContinue
    }
}
