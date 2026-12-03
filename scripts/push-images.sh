#!/usr/bin/env bash
# Copies catalog JPEGs to the VPS and runs pump-images.sh there.
# SSH uses the private key in VPS_SSH_KEY (default ~/.ssh/id_rsa) and never asks for a password.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"

if [[ ! -f .env ]]; then
  echo "ERROR: .env is missing. Copy .env.example and set VPS_SSH_HOST, VPS_SSH_USER, and VPS_APP_DIR." >&2
  exit 1
fi
set -a
# shellcheck disable=SC1091
source .env
set +a

: "${VPS_SSH_HOST:?Set VPS_SSH_HOST in .env}"
: "${VPS_SSH_USER:?Set VPS_SSH_USER in .env}"
: "${VPS_APP_DIR:?Set VPS_APP_DIR in .env to the checkout on the VPS}"

key="${VPS_SSH_KEY:-${HOME}/.ssh/id_rsa}"
if [[ "${key}" == *.pub && -f "${key%.pub}" ]]; then
  key="${key%.pub}"
fi
if [[ ! -f "${key}" ]]; then
  echo "ERROR: SSH private key not found at ${key}. Set VPS_SSH_KEY to the key that matches the public key on the VPS." >&2
  exit 1
fi

photos="${ROOT}/scripts/images/photos"
if ! compgen -G "${photos}/*.jpg" > /dev/null; then
  echo "ERROR: no JPEGs in scripts/images/photos. Run scripts/pump-images.sh locally first." >&2
  exit 1
fi

ssh_opts=(
  -i "${key}"
  -o IdentitiesOnly=yes
  -o PreferredAuthentications=publickey
  -o BatchMode=yes
)
target="${VPS_SSH_USER}@${VPS_SSH_HOST}"
remote="${VPS_APP_DIR%/}"

echo "Copying photos to ${target} with public-key auth"
ssh "${ssh_opts[@]}" "${target}" "mkdir -p '${remote}/scripts/images' && rm -rf '${remote}/scripts/images/photos'"
scp "${ssh_opts[@]}" -r "${photos}" "${target}:${remote}/scripts/images/photos"
for file in scripts/pump-images.sh scripts/images/normalize.js scripts/images/emit-images.js scripts/images/emit-house-images.js; do
  scp "${ssh_opts[@]}" "${ROOT}/${file}" "${target}:${remote}/${file}"
done
echo "Publishing photos on the VPS"
ssh "${ssh_opts[@]}" "${target}" "cd '${remote}' && bash scripts/pump-images.sh"
