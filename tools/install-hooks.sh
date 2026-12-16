#!/bin/sh
# Install this repo's git hooks (git never pushes .git/hooks, so each clone
# needs this once). Idempotent: overwrites .git/hooks/pre-push with tools/pre-push.
set -eu
top="$(git rev-parse --show-toplevel)"
cp "$top/tools/pre-push" "$top/.git/hooks/pre-push"
chmod +x "$top/.git/hooks/pre-push"
echo "installed .git/hooks/pre-push"
