"""Number Guess Game — a small sidebar guessing game. Permission: register_sidebar."""

import random
import termora_plugin as tp


class NumberGuessGame:
    """Manage one number-guessing game session."""

    def __init__(self, ctx: tp.PluginContext) -> None:
        self.ctx = ctx
        self.panel = ctx.panel("game")
        self.maximum = self._read_maximum()
        self.secret = random.randint(1, self.maximum)
        self.attempts = 0
        self.finished = False

    def _read_maximum(self) -> int:
        try:
            raw = self.ctx.settings.get("max_number", 100)
            maximum = int(float(raw))
        except (TypeError, ValueError):
            maximum = 100
        return max(10, min(maximum, 1000))

    def render(self) -> None:
        self.panel.render(tp.ui.column(
            tp.ui.heading("Number Guess Game"),
            tp.ui.text(f"Guess the secret number from 1 to {self.maximum}."),
            tp.ui.input("guess", label="Your guess", placeholder="Enter a whole number"),
            tp.ui.row(
                tp.ui.button("guess_btn", "Guess", style="primary"),
                tp.ui.button("new_game", "New game", style="ghost"),
            ),
            tp.ui.status("status", text="Ready. Make your first guess!", level="info"),
            tp.ui.text("Attempts: 0", id="score"),
        ))

    def guess(self, values: dict) -> None:
        if self.finished:
            self.panel.update("status", text="This round is over. Start a new game.", level="warning")
            return
        raw = values.get("guess", "")
        if not isinstance(raw, str) or not raw.strip() or not raw.strip().isdigit():
            self.panel.update("status", text="Enter a valid whole number.", level="warning")
            return
        number = int(raw.strip())
        if number < 1 or number > self.maximum:
            self.panel.update("status", text=f"Choose a number from 1 to {self.maximum}.", level="warning")
            return
        self.attempts += 1
        self.panel.update("score", text=f"Attempts: {self.attempts}")
        if number == self.secret:
            self.finished = True
            self.panel.update("status", text=f"Correct! You found {self.secret} in {self.attempts} attempts.", level="success")
        elif number < self.secret:
            self.panel.update("status", text="Too low. Try a higher number.", level="info")
        else:
            self.panel.update("status", text="Too high. Try a lower number.", level="info")

    def new_game(self, values: dict) -> None:
        del values
        self.maximum = self._read_maximum()
        self.secret = random.randint(1, self.maximum)
        self.attempts = 0
        self.finished = False
        self.panel.update("guess", value="")
        self.panel.update("score", text="Attempts: 0")
        self.panel.update("status", text=f"New game started. Guess from 1 to {self.maximum}.", level="success")


def activate(ctx: tp.PluginContext) -> None:
    """Create the game panel and register its two button handlers."""
    try:
        game = NumberGuessGame(ctx)
        game.render()
    except tp.PermissionDenied:
        ctx.log.warning("Grant register_sidebar permission to use Number Guess Game.")
        return

    @game.panel.on("guess_btn")
    def _guess(values: dict) -> None:
        game.guess(values)

    @game.panel.on("new_game")
    def _new_game(values: dict) -> None:
        game.new_game(values)
