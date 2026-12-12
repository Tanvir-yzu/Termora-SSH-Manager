import importlib.util
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[1]
fake = types.ModuleType("termora_plugin")
fake.PermissionDenied = type("PermissionDenied", (Exception,), {})
fake.ui = types.SimpleNamespace()
sys.modules.setdefault("termora_plugin", fake)

spec = importlib.util.spec_from_file_location("tic_tac_toe_plugin", ROOT / "plugin.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


def test_winner_rows_columns_and_diagonals():
    assert plugin.winner(["X", "X", "X", "", "", "", "", "", ""]) == "X"
    assert plugin.winner(["O", "", "", "O", "", "", "O", "", ""]) == "O"
    assert plugin.winner(["X", "", "", "", "X", "", "", "", "X"]) == "X"


def test_no_winner_and_available_moves():
    board = ["X", "O", "X", "X", "O", "", "", "", "O"]
    assert plugin.winner(board) is None
    assert plugin.available_moves(board) == [5, 6, 7]


def test_computer_takes_immediate_win():
    board = ["O", "O", "", "X", "X", "", "", "", ""]
    assert plugin.best_computer_move(board) == 2
    assert board == ["O", "O", "", "X", "X", "", "", "", ""]


def test_computer_blocks_human_win():
    board = ["X", "X", "", "O", "", "", "", "O", ""]
    assert plugin.best_computer_move(board) == 2


def test_minimax_scores_terminal_states():
    assert plugin.minimax(["O", "O", "O", "X", "X", "", "", "", ""], False) == 1
    assert plugin.minimax(["X", "X", "X", "O", "O", "", "", "", ""], True) == -1
    assert plugin.minimax(["X", "O", "X", "X", "O", "O", "O", "X", "X"], True) == 0
