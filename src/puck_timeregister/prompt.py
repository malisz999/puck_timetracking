"""Terminal input: a prompt that suggests recent activity names as you type (Tab accepts)."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggest, Suggestion
from prompt_toolkit.key_binding import KeyBindings


def complete(text: str, names: Iterable[str]) -> str | None:
    """The most recent name that starts with `text` (ignoring case) and is longer than it."""
    if not text.strip():
        return None
    low = text.lower()
    for name in names:
        if len(name) > len(text) and name.lower().startswith(low):
            return name
    return None


class _RecentSuggest(AutoSuggest):
    def __init__(self, names: Callable[[], list[str]], enabled: Callable[[], bool]) -> None:
        self.names = names
        self.enabled = enabled

    def get_suggestion(self, buffer, document):
        if not self.enabled():
            return None
        name = complete(document.text, self.names())
        return Suggestion(name[len(document.text) :]) if name else None


def make_session(names: Callable[[], list[str]], enabled: Callable[[], bool], **kwargs) -> PromptSession:
    """A prompt that shows the rest of a matching recent name in grey; Tab fills it in."""
    bindings = KeyBindings()

    @bindings.add("tab")
    def _accept(event) -> None:
        buffer = event.current_buffer
        name = complete(buffer.text, names()) if enabled() else None
        if name:
            buffer.text = name  # the stored spelling, even if typed in another case
            buffer.cursor_position = len(name)

    return PromptSession(auto_suggest=_RecentSuggest(names, enabled), key_bindings=bindings, **kwargs)


class TerminalInput:
    """Keeps a prompt open and hands each entered line to the app."""

    def __init__(
        self,
        session: PromptSession,
        message: Callable[[], str],
        on_line: Callable[[str], None],
        on_quit: Callable[[], None],
    ) -> None:
        self.session = session
        self.message = message
        self.on_line = on_line
        self.on_quit = on_quit

    async def run(self) -> None:
        while True:
            try:
                line = await self.session.prompt_async(self.message)
            except (KeyboardInterrupt, EOFError):  # Ctrl+C / Ctrl+D
                self.on_quit()
                return
            self.on_line(line)

    def refresh(self, clear: bool = False) -> None:
        """Redraw the prompt (its text follows the mode); `clear` drops half-typed input."""
        app = self.session.app
        if app.is_running:
            if clear:
                app.current_buffer.reset()
            app.invalidate()
