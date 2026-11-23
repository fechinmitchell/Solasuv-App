#!/bin/bash
PI="solasuv@solasuv.local"
DEST="solasuv-app"

echo "-> syncing"
rsync -a --exclude '.git' --exclude 'deploy.sh' ./ "$PI:~/$DEST/" || { echo "SYNC FAILED"; exit 1; }

echo "-> restarting service"
ssh "$PI" "sudo systemctl restart solasuv"
sleep 5

if ssh "$PI" "ss -tln | grep -q ':8000'"; then
  echo "-> up: http://solasuv.local:8000"
else
  echo "-> FAILED:"
  ssh "$PI" "sudo journalctl -u solasuv -n 30 --no-pager"
fi