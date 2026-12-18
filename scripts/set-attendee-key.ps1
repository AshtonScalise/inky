# Prompts for the Attendee API key, saves it to inky/.env, and checks it against the local API.
$root = Split-Path $PSScriptRoot -Parent
$envFile = Join-Path $root '.env'

$secure = Read-Host 'Paste your Attendee API key' -AsSecureString
$key = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)).Trim()
if (-not $key) { Write-Host 'No key entered.'; exit 1 }

$lines = @()
if (Test-Path $envFile) { $lines = Get-Content $envFile | Where-Object { $_ -notlike 'ATTENDEE_API_KEY=*' } }
if (-not ($lines -like 'ATTENDEE_URL=*')) { $lines += 'ATTENDEE_URL=http://localhost:8000' }
$lines += "ATTENDEE_API_KEY=$key"
[IO.File]::WriteAllText($envFile, (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
Write-Host "Saved to $envFile"

try {
  $r = Invoke-WebRequest http://localhost:8000/api/v1/bots -Headers @{ Authorization = "Token $key" } -UseBasicParsing -ErrorAction Stop
  Write-Host "API check: $($r.StatusCode) OK - Phase 0 done."
} catch {
  Write-Host "API check failed: $($_.Exception.Message)"
}
