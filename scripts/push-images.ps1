# Copies catalog JPEGs to the VPS and runs pump-images.sh there.
# SSH uses the private key in VPS_SSH_KEY (default %USERPROFILE%\.ssh\id_rsa) and never asks for a password.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

if (-not (Test-Path .env)) { throw ".env is missing. Copy .env.example and set VPS_SSH_HOST, VPS_SSH_USER, and VPS_APP_DIR." }
Get-Content .env | ForEach-Object {
  if ($_ -match '^\s*#' -or $_ -notmatch '=') { return }
  $name, $value = $_.Split('=', 2)
  Set-Item -Path "Env:$name" -Value $value
}

if (-not $env:VPS_SSH_HOST) { throw "Set VPS_SSH_HOST in .env" }
if (-not $env:VPS_SSH_USER) { throw "Set VPS_SSH_USER in .env" }
if (-not $env:VPS_APP_DIR) { throw "Set VPS_APP_DIR in .env to the checkout on the VPS" }

$key = $env:VPS_SSH_KEY
if (-not $key) { $key = Join-Path $env:USERPROFILE ".ssh\id_rsa" }
if ($key.EndsWith(".pub")) {
  $private = $key.Substring(0, $key.Length - 4)
  if (Test-Path $private) { $key = $private }
}
if (-not (Test-Path $key)) {
  throw "SSH private key not found at $key. Set VPS_SSH_KEY to the key that matches the public key on the VPS."
}

$photos = Join-Path $root "scripts\images\photos"
$jpg = @(Get-ChildItem (Join-Path $photos "*.jpg") -ErrorAction SilentlyContinue)
if ($jpg.Count -eq 0) { throw "No JPEGs in scripts\images\photos. Run scripts\pump-images.ps1 locally first." }

$sshOpts = @(
  "-i", $key,
  "-o", "IdentitiesOnly=yes",
  "-o", "PreferredAuthentications=publickey",
  "-o", "BatchMode=yes"
)
$target = "$($env:VPS_SSH_USER)@$($env:VPS_SSH_HOST)"
$remote = $env:VPS_APP_DIR.TrimEnd("/", "\")

Write-Host "Copying photos to $target with public-key auth"
& ssh @sshOpts $target "mkdir -p '$remote/scripts/images' && rm -rf '$remote/scripts/images/photos'"
if ($LASTEXITCODE -ne 0) { throw "ssh mkdir failed" }
& scp @sshOpts -r $photos "${target}:${remote}/scripts/images/photos"
if ($LASTEXITCODE -ne 0) { throw "scp photos failed" }
foreach ($file in @(
  "scripts/pump-images.sh",
  "scripts/images/normalize.js",
  "scripts/images/emit-images.js",
  "scripts/images/emit-house-images.js"
)) {
  & scp @sshOpts (Join-Path $root ($file -replace "/", "\")) "${target}:${remote}/${file}"
  if ($LASTEXITCODE -ne 0) { throw "scp $file failed" }
}
Write-Host "Publishing photos on the VPS"
& ssh @sshOpts $target "cd '$remote' && bash scripts/pump-images.sh"
if ($LASTEXITCODE -ne 0) { throw "remote pump-images.sh failed" }
