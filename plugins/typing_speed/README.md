# Typing Speed Challenge — Termora Plugin

A retro terminal-style typing test for Termora. It displays a passage, measures elapsed time, and calculates words per minute (WPM) and character accuracy.

## Features

- Three passage levels: easy, medium, hard.
- Random passage selection.
- WPM based on correctly typed words divided by elapsed minutes.
- Character accuracy based on matching characters divided by the longer text length.
- Results panel with elapsed time, matching characters, and correct words.
- Reset and replay.
- No network access, SSH access, server access, or external dependencies.

## Compatibility

- Termora Plugin API v1
- Python 3.12
- Windows and Linux
- Uses only the Termora plugin API and allowed Python standard-library modules.

## Install

1. Zip the *contents* of the `termora_typing_speed` folder so `termora-plugin.json` is at the ZIP root.
2. In Termora, open **Settings → Plugins → Install from ZIP…**.
3. Select the ZIP.
4. Grant `register_sidebar`, save permissions, then enable the plugin.
5. Open **Typing Challenge** in the sidebar's Plugins section.

## Play

1. Choose a difficulty.
2. Click **START CHALLENGE**.
3. Type the displayed passage into the Your text field.
4. Press Enter in the field or click **SUBMIT RESULT**.
5. Review WPM, accuracy, and elapsed time. Click START for another passage.

The timer starts when the passage is loaded. The timer is evaluated when you submit; there is no continuously updating clock.

## Permissions

- `register_sidebar`: required to display the game panel in the Termora sidebar.

No other permission is requested. The plugin does not read server details, terminal output, credentials, keys, or files.

## Scoring

- **WPM** = correctly matching whole words / elapsed minutes.
- **Accuracy** = matching characters at the same positions / max(target length, typed length) × 100.
- Elapsed time is measured using a monotonic clock.

This is a lightweight practice tool, not a standardized typing certification test.

## Development and tests

The original supplied API description references a fake Termora implementation, but the uploaded text did not include that fake's source code. `tests/fake_termora.py` is therefore a self-contained test double written for this plugin's API usage; it is not represented as Termora's official fake.

Run from the directory containing `tests/`:

```bash
python -m pip install pytest
python -m pytest -q
```

## Create the ZIP

Windows PowerShell, from the directory containing `termora_typing_speed`:

```powershell
Compress-Archive -Path termora_typing_speed\* -DestinationPath termora_typing_speed.zip -Force
```

Linux:

```bash
cd termora_typing_speed
zip -r ../termora_typing_speed.zip .
```
