#!/usr/bin/env bash
# Exit on error
set -o errexit

echo "==> Checking Node.js for ATS Engine..."
if ! command -v node &> /dev/null; then
    echo "Node.js not found in system PATH. Installing standalone Node.js v22..."
    NODE_DIR="$HOME/.node22"
    mkdir -p "$NODE_DIR"
    curl -fsSL "https://nodejs.org/dist/v22.12.0/node-v22.12.0-linux-x64.tar.xz" | tar -xJ --strip-components=1 -C "$NODE_DIR"
    export PATH="$NODE_DIR/bin:$PATH"
fi

echo "==> Active Node version: $(node -v)"
echo "==> Active npm version: $(npm -v)"

# 1. Install Node.js dependencies
npm install --omit=dev

# 2. Install Python dependencies
pip install --no-cache-dir -r requirements.txt

# 3. Collect static files
python backend/manage.py collectstatic --no-input

# 4. Run database migrations
python backend/manage.py migrate
