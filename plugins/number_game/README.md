# Number Guess Game for Termora

A small number-guessing game displayed in Termora's **Plugins** sidebar. The plugin chooses a secret integer and gives higher/lower hints until the player finds it. It tracks the number of guesses and supports starting a fresh round.

## Requirements

- Termora Plugin API version 1
- Python 3.12 runtime supplied by Termora

## Install

1. Create a ZIP containing the contents of this folder: `termora-plugin.json`, `plugin.py`, and `README.md`.
2. In Termora, open **Settings → Plugins → Install from ZIP…** and select the ZIP.
3. Grant `register_sidebar`, save permissions, and enable the plugin.
4. Open **Number Game** under the **Plugins** section in the sidebar.

## Settings

Open **Settings → Plugins → Number Guess Game** and set the maximum number (10–1000). The default is 100. The secret number is selected from 1 through the configured maximum.

## Permissions

- `register_sidebar`: required to display the game panel in Termora's sidebar.

No server, SSH, terminal-output, network, or notification permissions are requested. The game does not access server credentials or execute commands.

## API limitation

The supplied Plugin API does not expose terminal screen output or a way to print text into an existing terminal session. Therefore, this game runs in a Termora sidebar panel rather than inside the terminal emulator.

## Tests

From the directory containing `tests/`, run:

```bash
python -m pip install pytest
python -m pytest -q
```

`tests/fake_termora.py` is a small local test double for this plugin. The supplied specification referred to an exact fake implementation after its Part 5 heading, but that implementation was not present in the provided text, so this test double is not claimed to be an exact copy of Termora's official fake.

## Version history

* **1.0.1**: requests `register_settings` for its settings page. Published in the Termora Plugin Store.
* **1.0.0**: first version.
