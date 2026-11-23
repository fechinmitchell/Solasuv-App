#!/bin/bash
# Push this folder to the Pi and restart the app.
set -e
PI="solasuv@solasuv.local"
DEST="solasuv-app"

echo "-> syncing to $PI"
rsync -av --exclude '.git' --exclude 'deploy.sh' ./ "$PI:~/$DEST/"

echo "-> restarting app"
ssh "$PI" "pkill -f 'app.py' || true; sleep 1; cd ~/$DEST && setsid nohup python3 app.py > app.log 2>&1 < /dev/null & sleep 3; echo started"

echo "-> http://solasuv.local:8000"
