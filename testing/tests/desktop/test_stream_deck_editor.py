import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock

from production_hub.app.bootstrap import build_context
from production_hub.integrations.stream_deck import StreamDeckService
from production_hub.ui.pages.stream_deck_page import StreamDeckPage


def test_export_saves_new_buttons_and_includes_layout_without_running_cues(qtbot, monkeypatch, tmp_path) -> None:
    from PySide6.QtWidgets import QFileDialog
    context = build_context(tmp_path / 'hub')
    try:
        context.endpoint_executor.execute = MagicMock(side_effect=AssertionError('Export ran a cue'))
        page = StreamDeckPage(context)
        qtbot.addWidget(page)
        for slot, endpoint in [(34, 'previous_slide'), (35, 'next_slide')]:
            page.select_slot(slot)
            page.command.setCurrentIndex(page.command.findData('endpoint:' + endpoint))
        destination = tmp_path / 'export'
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: str(destination))
        page.export()
        saved = StreamDeckService(context.paths).snapshot()
        assert saved['slots'][34]['command'] == 'endpoint:previous_slide'
        assert saved['slots'][35]['command'] == 'endpoint:next_slide'
        assert json.loads((destination / 'stream_deck.json').read_text()) == saved
        assert (destination / 'ProductionHub-PlusXL.streamDeckProfile').is_file()
        assert not context.endpoint_executor.execute.called
        # A rejected save must not produce a misleading successful export.
        context.stream_deck.update({'revision': saved['revision'], 'selections': {'macro': 'Sunday'}})
        rejected = tmp_path / 'rejected'
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: str(rejected))
        page.export()
        assert 'Reload' in page.status.text()
        assert not rejected.exists()
        assert json.loads((destination / 'stream_deck.json').read_text()) == saved
        page.reload()
        page.inputs.setPlainText('[]')
        page.export()
        assert not rejected.exists()
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: '')
        page.export()
        assert context.stream_deck.snapshot()['revision'] == saved['revision'] + 1
    finally:
        context.video.shutdown()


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


def test_editor_styles_choices_and_physical_input_monitor(qtbot) -> None:
    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        try:
            page = StreamDeckPage(context)
            qtbot.addWidget(page)
            page.select_slot(0)
            page.label.setText('My Start')
            page.icon.setCurrentText('camera')
            page.accent.setText('#123456')
            page.capture_slot()
            page.style_group.setCurrentIndex(page.style_group.findData('macro'))
            page.style_accent.setText('#abcdef')
            page.style_background.setText('#102030')
            page.capture_style()
            page.apply()
            saved = context.stream_deck.snapshot()
            assert saved['slots'][0]['label'] == 'My Start' and saved['slots'][0]['accent'] == '#123456'
            assert saved['styles']['macro']['background'] == '#102030'
            page.test_mode.setChecked(True)
            context.stream_deck.record_input({'id':'physical-button','controller':'Keypad','slot':0,'type':'keyDown','label':'My Start','page':'home'})
            page.refresh_inputs()
            assert page.receipts.rowCount() == 1
            assert page.receipts.item(0,1).text() == '1A'
            assert 'Keys 1/36' in page.coverage.text()
            assert 'INPUT TEST' in page.coverage.text()
        finally:
            context.video.shutdown()


def test_production_editor_has_setup_help_and_no_developer_monitor(qtbot) -> None:
    from PySide6.QtWidgets import QCheckBox, QLabel
    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        try:
            context.stream_deck = StreamDeckService(context.paths, development_mode=False)
            page = StreamDeckPage(context)
            qtbot.addWidget(page)
            assert page.findChild(QCheckBox, 'streamDeck_testMode') is None
            assert not hasattr(page, 'input_timer')
            help_label = page.findChild(QLabel, 'streamDeck_setupHelp')
            assert 'ProductionHub.streamDeckPlugin' in help_label.text()
            assert 'live actions' in help_label.text()
            assert len(page.keys) == 36 and len(page.dials) == 6
        finally:
            context.video.shutdown()
