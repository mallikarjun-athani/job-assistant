#!/usr/bin/env bash
# Exit on error
set -o errexit

# 1. Install Node.js packages for ATS Engine
npm install

# 2. Install Python packages
pip install -r requirements.txt

# 3. Collect static files
python backend/manage.py collectstatic --no-input

# 4. Run database migrations
python backend/manage.py migrate