# a1

Local command-line control for a Bambu Lab A1 on Linux x86-64.

## Install or update

Edit the files here, then run `./install.sh`. This copies the launcher to
`~/.local/bin/a1`, Python modules and profiles to `~/.local/share/a1/`, and
Bash completion to `~/.local/share/bash-completion/completions/a1`.
Source changes take effect after reinstalling. For an already-open shell,
reload changed completions with `source ~/.local/share/bash-completion/completions/a1`.

Requires Bash, Python 3 with venv and pip, curl, and GNU coreutils.
The installer reuses the local virtual environment and extracted OrcaSlicer,
downloading the verified OrcaSlicer 2.5.5 AppImage if missing. The JSON
profiles are flattened from OrcaSlicer's v2.5.5 BBL profiles.

Printer-specific files stay in `~/.config/a1/` and are never installed from
source. For a new machine, securely transfer the verified `printer.pem` for
your printer into that directory before running `a1 setup`. Setup saves the
LAN code in `access-code` (mode 600). Set `A1_HOST` if the IP changes.

## Usage

`a1 list` shows files at the root of the printer SD card and in `/model`.
Use `a1 rename old.gcode.3mf Outer` to rename a root-level upload to `Outer.gcode.3mf`.
New uploads use the STL name and add `_2`, `_3`, etc. for duplicates.
`a1 start Outer.gcode.3mf --slot 2` starts a trusted root-level upload
without slicing or uploading again. Check that the saved settings match your printer.
`a1 rm first.gcode.3mf second.gcode.3mf` prompts before permanently
removing the specified uploads. It requires an idle printer and does
not accept paths into the bundled `model/` directory.

Run `a1 --help` for commands. `a1 slice model.stl` works offline.
Use `a1 slots` to check the AMS Lite, then `a1 print model.stl --slot 2`
to print with physical slot 2. Omitting `--slot` selects the external spool.
`a1 slots` shows each hex code in black or white on a filament-colored
background on truecolor and 256-color terminals. Use
`NO_COLOR=1 a1 slots` for plain text. Piped and redirected output is always plain.
Check the plate and confirm the profile before printing: STL in millimeters,
0.4 mm nozzle, generic PLA, textured PEI, 0.20 mm layers, no supports.
