# Setup visual assets

`project-memory-logo.svg` is the Project Memory logo, a vector drawing made after a concept picture from an image generator.

`project-memory-icon.icns` (Mac) and `project-memory-icon.ico` (Windows) are the Control panel icon's images: the same logo, drawn on a white rounded tile with Qt's SVG renderer at 16 to 1024 pixels. The .icns was packed by macOS's `iconutil`; the .ico holds seven PNG frames (16 to 256 pixels). Setup copies them into the icon it puts on the desktop.
`project-memory-icon.png` (Linux) is the .ico's 256-pixel frame, byte for byte; the Linux desktop entry names it.

`codex-hooks.svg` is a plain hook, drawn for this app. It marks the places that speak about Codex's hooks and is not Codex's own icon.

`codex-approve-for-me.png` and `claude-automatically-approve.png` are drawings of a menu, made for the guide (their source is an HTML page). They show the names of the choices, not how the apps look.

All of these pictures were made for Project Memory and come under its licence. The names and the logo are not part of the licence (docs/TERMS-OF-USE.md).
