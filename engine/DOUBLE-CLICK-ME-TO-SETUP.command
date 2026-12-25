#!/bin/zsh
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
set -e
cd "${0:A:h}"
python3 -B VERIFY-PACKAGE.py --review --platform mac-linux
print "Review only. No live installation was performed."
