"""Tic Tac Toe sidebar plugin for Termora Plugin API v1.

The game uses a compact, host-native button grid so it works without custom Qt
widgets. X is the player; O is the computer. The computer uses minimax.
"""

import termora_plugin as tp

HUMAN = "X"
COMPUTER = "O"
EMPTY = ""
BLANK = " "  # empty square; default-style buttons keep their border so the grid stays visible
START_TEXT = "Your turn — you are X."


def winner(board):
    """Return X or O when there is a winner, otherwise None."""
    lines = (
        (0, 1, 2), (3, 4, 5), (6, 7, 8),
        (0, 3, 6), (1, 4, 7), (2, 5, 8),
        (0, 4, 8), (2, 4, 6),
    )
    for a, b, c in lines:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    return None


def available_moves(board):
    return [i for i, value in enumerate(board) if value == EMPTY]


def minimax(board, is_maximizing):
    """Return the optimal score from the computer's perspective."""
    result = winner(board)
    if result == COMPUTER:
        return 1
    if result == HUMAN:
        return -1
    moves = available_moves(board)
    if not moves:
        return 0

    if is_maximizing:
        best = -2
        for move in moves:
            board[move] = COMPUTER
            best = max(best, minimax(board, False))
            board[move] = EMPTY
        return best

    best = 2
    for move in moves:
        board[move] = HUMAN
        best = min(best, minimax(board, True))
        board[move] = EMPTY
    return best


def best_computer_move(board):
    """Choose an optimal computer move; return None if no move is possible."""
    best_score = -2
    best_move = None
    for move in available_moves(board):
        board[move] = COMPUTER
        score = minimax(board, False)
        board[move] = EMPTY
        if score > best_score:
            best_score = score
            best_move = move
    return best_move


class TicTacToe:
    def __init__(self, ctx):
        self.ctx = ctx
        self.panel = ctx.panel("main")
        self.board = [EMPTY] * 9
        self.game_over = False
        self.status_text = START_TEXT
        self._bind_events()
        self._render()

    def _cell(self, index):
        return tp.ui.button("cell_%d" % index, label=BLANK)

    def _render(self):
        ui = tp.ui
        spec = ui.column(
            ui.text("You are X  ·  Computer is O  ·  Best possible result: a draw", style="muted"),
            ui.status("game_status", text=self.status_text),
            ui.row(self._cell(0), self._cell(1), self._cell(2)),
            ui.row(self._cell(3), self._cell(4), self._cell(5)),
            ui.row(self._cell(6), self._cell(7), self._cell(8)),
            ui.row(
                ui.button("new_game", label="New Game", style="primary"),
                ui.button("reset", label="Reset"),
            ),
        )
        self.panel.render(spec)

    def _bind_events(self):
        for index in range(9):
            self._bind_cell(index)
        self._bind_actions()

    def _bind_cell(self, index):
        @self.panel.on("cell_%d" % index, event="click")
        def handle_click(*_args, **_kwargs):
            self.play(index)

    def _bind_actions(self):
        @self.panel.on("new_game", event="click")
        def handle_new_game(*_args, **_kwargs):
            self.new_game()

        @self.panel.on("reset", event="click")
        def handle_reset(*_args, **_kwargs):
            self.new_game()

    def play(self, index):
        if self.game_over or self.board[index] != EMPTY:
            return

        self.board[index] = HUMAN
        result = winner(self.board)
        if result or not available_moves(self.board):
            self._refresh_board()
            self._finish(result)
            return

        move = best_computer_move(self.board)
        if move is not None:
            self.board[move] = COMPUTER
        self._refresh_board()

        result = winner(self.board)
        if result or not available_moves(self.board):
            self._finish(result)
        else:
            self.status_text = "Your turn — choose an empty square."
            self.panel.update("game_status", text=self.status_text)

    def _finish(self, result):
        self.game_over = True
        if result == HUMAN:
            self.status_text, level = "You win! Great game.", "success"
        elif result == COMPUTER:
            self.status_text, level = "Computer wins. Try again!", "error"
        else:
            self.status_text, level = "It's a draw!", "info"
        self.panel.update("game_status", text=self.status_text, level=level)

    def _refresh_board(self):
        for index, mark in enumerate(self.board):
            self.panel.update("cell_%d" % index, label=mark if mark else BLANK)

    def new_game(self):
        self.board = [EMPTY] * 9
        self.game_over = False
        self.status_text = START_TEXT
        self._refresh_board()
        self.panel.update("game_status", text=self.status_text, level="info")


def activate(ctx):
    """Termora entry point. Keep activation fast and register only the panel."""
    try:
        TicTacToe(ctx)
    except tp.PermissionDenied:
        ctx.log.warning("Tic Tac Toe requires the register_sidebar permission.")
