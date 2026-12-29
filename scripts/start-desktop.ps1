$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\apps\desktop")
npm run dev
