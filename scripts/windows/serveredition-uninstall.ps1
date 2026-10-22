# ============================================================================
# PraxeumBooks - Server Edition uninstall (Windows)
#
# Removes the startup task and firewall rule. Books under
# C:\ProgramData\PraxeumBooks are deliberately left in place - delete
# that folder yourself if you're sure.
# ============================================================================
#Requires -RunAsAdministrator
$ErrorActionPreference = "SilentlyContinue"

schtasks /End /TN "PraxeumBooksServer" | Out-Null
schtasks /Delete /TN "PraxeumBooksServer" /F | Out-Null
netsh advfirewall firewall delete rule name="PraxeumBooks Server Edition" | Out-Null

Write-Host "Server Edition task + firewall rule removed." -ForegroundColor Green
Write-Host "Your books are untouched at $env:ProgramData\PraxeumBooks."
