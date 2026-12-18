# Saves a Gemini API key (from https://aistudio.google.com/apikey) to inky\.env as GOOGLE_API_KEY,
# without echoing it, then checks it by listing the models it can use.
$ErrorActionPreference = 'Stop'
$envFile = Join-Path $PSScriptRoot '..\.env' | Resolve-Path
$secure = Read-Host 'Paste your Gemini API key (input hidden)' -AsSecureString
$key = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)).Trim()
if (-not $key) { throw 'No key entered.' }

$lines = @(Get-Content $envFile | Where-Object { $_ -notmatch '^\s*GOOGLE_API_KEY=' -and $_ -notmatch '^\s*GOOGLE_GENAI_USE_VERTEXAI=' })
$lines += "GOOGLE_API_KEY=$key"
$lines += 'GOOGLE_GENAI_USE_VERTEXAI=FALSE'
[IO.File]::WriteAllLines($envFile, $lines, (New-Object Text.UTF8Encoding($false)))
Write-Host "Saved GOOGLE_API_KEY to $envFile ($($key.Length) chars)."

try {
    $r = Invoke-RestMethod -Headers @{ 'x-goog-api-key' = $key } 'https://generativelanguage.googleapis.com/v1beta/models?pageSize=200'
    $flash = $r.models | Where-Object { $_.name -match 'flash' -and $_.supportedGenerationMethods -contains 'generateContent' } | ForEach-Object { $_.name -replace '^models/' }
    Write-Host "Key works. Flash models available: $($flash -join ', ')" -ForegroundColor Green
} catch {
    Write-Host "Key saved, but the test call failed: $($_.Exception.Message)" -ForegroundColor Yellow
}
