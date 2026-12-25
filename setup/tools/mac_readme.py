# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2: the note testers read before opening the Mac app.

The Mac build is not signed with a Developer ID or notarized yet, so macOS blocks the first open of
a downloaded copy ("Apple could not verify..."). Setup cannot lift that itself: macOS stops it
before any of its code runs. So the download carries this note in the same folder as the app, and
the zip always unpacks to one folder with a fixed name, which makes the Terminal line below work as
written for anyone who unzips in Downloads. Plain words, no em dashes (the style for tester copy).
"""
NAME = 'READ ME FIRST - Mac.txt'
FOLDER = 'Project Memory Setup'
COMMAND = 'xattr -dr com.apple.quarantine ~/Downloads/"Project Memory Setup"'
DRAG_COMMAND = 'xattr -dr com.apple.quarantine '


def text(version, key):
    chip = ('This copy is for Macs with Apple silicon (M1 or newer). On an older Intel Mac it will not open.'
            if key == 'mac-arm64' else
            'This copy is built for Intel Macs.')
    title = f'READ ME FIRST: opening Project Memory Setup {version} on a Mac'
    return title + '\n' + '=' * len(title) + f'''

Your Mac will block Project Memory Setup the first time you open it, with a message like
"Apple could not verify..." or "can't be opened". That happens because it is not signed
with a paid Apple certificate. One line in Terminal tells your Mac you trust it, and you only
need to do it once for this download.

{chip}


Do this before you open Setup
-----------------------------

1. Unzip the download in your Downloads folder (double-click the .zip file). You get a folder
   called "{FOLDER}" with the app and this note inside.

2. Open Terminal: press Command + Space, type Terminal and press Return.

3. Copy this whole line, quotes included, paste it into Terminal and press Return:

   {COMMAND}

   Nothing appears when it works, and that's fine. If your Mac asks whether Terminal may use
   your Downloads folder, choose Allow.

4. Open the "{FOLDER}" folder and double-click "Project Memory Setup".


If Terminal says "No such file or directory"
--------------------------------------------

The folder is not in Downloads, or it got a different name (like "{FOLDER} 2").
Do this instead:

1. In Terminal, type this line with a space at the end, but do not press Return yet:

   {DRAG_COMMAND}

2. Drag the "Project Memory Setup" app from Finder onto the Terminal window. Its location
   appears after the line.

3. Press Return, then open the app again.


Still blocked?
--------------

Open System Settings, then Privacy & Security. Scroll down to Security, choose "Open Anyway"
next to Project Memory Setup, then open the app again and confirm.
'''
