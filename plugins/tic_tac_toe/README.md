# Termora Tic Tac Toe

A small Tic Tac Toe game for Termora, built for **Termora Plugin API v1**.

- Play as **X** against the computer (**O**).
- The computer uses the minimax algorithm and plays optimally.
- The game runs in a sidebar panel using Termora's native UI controls.
- No network access, external packages, or additional permissions are required.

## Requirements

- A Termora build that supports Plugin API v1.
- Permission: `register_sidebar`.

## Install

1. Download `termora_tic_tac_toe.zip`.
2. In Termora, open **Settings → Plugins**.
3. Choose **Install from ZIP** and select the downloaded archive.
4. Review and grant the `register_sidebar` permission.
5. Enable **Tic Tac Toe**.
6. Open **Tic Tac Toe** from the sidebar's Plugins section.

## Play

- Select any empty square to place X. The computer responds with O.
- **New Game** or **Reset** starts a fresh round.

The computer is unbeatable with optimal play, so a draw is the best result a player can guarantee.

## Package layout

```text
termora_tic_tac_toe/
├── termora-plugin.json
├── plugin.py
├── README.md
└── tests/
    ├── test_game_logic.py
    └── test_plugin.py
```

## Run tests

The tests use `pytest` and a local test double that mirrors the `termora_plugin` API v1
signatures. They test game logic and the UI/event wiring; they do not replace a final
install test in the actual Termora application.

```bash
python -m pip install pytest
python -m pytest -q
```
