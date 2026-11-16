from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock

from production_hub.app.bootstrap import build_context
from production_hub.integrations.stream_deck import StreamDeckService
from production_hub.ui.pages.stream_deck_page import StreamDeckPage


def test_editor_applies_swaps_and_persists_without_live_actions(qtbot) -> None:
    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        try:
            context.endpoint_executor.execute = MagicMock(side_effect=AssertionError('Preview ran a cue'))
            page = StreamDeckPage(context)
            qtbot.addWidget(page)
            assert len(page.keys) == 36
            assert page.command.currentData() == 'stream_beginning'
            page.select_slot(21)
            assert page.command.currentData() == 'tracking'
            page.label.setText('Follow Speaker')
            assert page.capture_slot()
            page.swap_target.setValue(25)
            page.swap()
            page.apply()
            saved = StreamDeckService(context.paths).snapshot()
            assert saved['slots'][24]['label'] == 'Follow Speaker'
            assert saved['slots'][24]['command'] == 'tracking'
            assert saved['slots'][21]['command'] == 'blank'
            assert not context.endpoint_executor.execute.called
            page.reset()
            assert page.draft['slots'][21]['command'] == 'tracking'
            assert context.stream_deck.snapshot()['slots'][24]['command'] == 'tracking'
            page.reload()
            assert page.draft['slots'][24]['command'] == 'tracking'
        finally:
            context.video.shutdown()


def test_editor_invalid_inputs_and_stale_edits_never_overwrite_saved_choices(qtbot) -> None:
    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        try:
            page = StreamDeckPage(context)
            qtbot.addWidget(page)
            page.inputs.setPlainText('[]')
            page.apply()
            assert context.stream_deck.snapshot()['revision'] == 0
            page.inputs.setPlainText('{}')
            context.stream_deck.update({'revision': 0, 'selections': {'macro': 'Sunday'}})
            page.apply()
            assert 'Reload' in page.status.text()
            assert context.stream_deck.snapshot()['selections']['macro'] == 'Sunday'
        finally:
            context.video.shutdown()
