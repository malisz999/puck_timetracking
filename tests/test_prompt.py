import asyncio

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from puck_timeregister.prompt import complete, make_session

NAMES = ["Code review", "coffee chat", "emails"]


def test_complete_picks_newest_prefix_match_ignoring_case():
    assert complete("co", NAMES) == "Code review"
    assert complete("COF", NAMES) == "coffee chat"
    assert complete("em", NAMES) == "emails"


def test_complete_needs_text_and_a_longer_match():
    assert complete("", NAMES) is None
    assert complete("   ", NAMES) is None
    assert complete("emails", NAMES) is None
    assert complete("x", NAMES) is None


def _type(keys: str, enabled: bool = True) -> str:
    async def run() -> str:
        with create_pipe_input() as pipe:
            session = make_session(lambda: NAMES, lambda: enabled, input=pipe, output=DummyOutput())
            pipe.send_text(keys)
            return await session.prompt_async("> ")

    return asyncio.run(run())


def test_tab_fills_in_the_whole_name():
    assert _type("cof\t\r") == "coffee chat"
    assert _type("code\t\r") == "Code review"  # stored spelling wins


def test_enter_without_tab_keeps_what_was_typed():
    assert _type("cof\r") == "cof"


def test_tab_does_nothing_outside_work_mode():
    assert _type("cof\t\r", enabled=False) == "cof"
