#!/bin/sh
# Copy the server code and the public card rules into the function bundle.
set -eu
rm -rf stmtforge cards /tmp/stmtforge-cards
cp -R ../../src/stmtforge ./stmtforge
rm -rf ./stmtforge/dashboard
git clone --quiet --depth 1 https://github.com/madhav921/stmtforge-cards-db /tmp/stmtforge-cards
cp -R /tmp/stmtforge-cards/rules/cards ./cards
echo "bundled $(ls cards | wc -l) card rule files"
