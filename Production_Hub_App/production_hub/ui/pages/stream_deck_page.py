from __future__ import annotations

import json
import re
import textwrap
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSizePolicy, QSpinBox, QTextEdit, QWidget,
    QCheckBox, QTableWidget, QTableWidgetItem, QHeaderView,
)

from production_hub.integrations.stream_deck import COMMANDS, DEFAULT_DIALS, DEFAULT_STYLES, DIALS, ICONS, default_slots
from production_hub.integrations.stream_deck_package import export_setup
from production_hub.ui.pages.common import scroll_page, title


class StreamDeckPage(QWidget):
    def __init__(self, context) -> None:
        super().__init__()
        self.context = context
        self.development_mode = context.stream_deck.development_mode
        self.selected_slot = 0
        self._loading = True
        scroll, _body, layout = scroll_page()
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(scroll)
        layout.addWidget(title('Stream Deck', 'Select a key to edit. Apply saves the layout to the deck. Preview keys never run a cue.'))
        setup = QLabel(
            'Connect the + XL to this Mac by USB. Install Elgato Stream Deck 7.1 or newer, '
            'export setup below, then open the plugin and accept its bundled Production Hub + XL profile. '
            f'The plugin connects locally on port {context.config.api.port}. '
            'If Hub uses a token, enter it once in the plugin’s Connection Settings.'
        )
        setup.setWordWrap(True)
        layout.addWidget(setup)
        self.status = QLabel('Layout preview')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        if self.development_mode:
            monitor = QGroupBox('Live input monitor — received by Production Hub')
            monitor_layout = QFormLayout(monitor)
            self.test_mode = QCheckBox('Input-test mode: receive controls without sending live cues')
            self.test_mode.setObjectName('streamDeck_testMode')
            self.test_mode.setChecked(context.stream_deck.input_snapshot()['testMode'])
            self.test_mode.toggled.connect(context.stream_deck.set_test_mode)
            self.coverage = QLabel('Waiting for the physical Stream Deck')
            self.receipts = QTableWidget(0, 6)
            self.receipts.setObjectName('streamDeck_inputReceipts')
            self.receipts.setHorizontalHeaderLabels(['Time', 'Control', 'Input', 'Page', 'Action', 'Hub receipt / result'])
            self.receipts.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            self.receipts.setMinimumHeight(145)
            self.receipts.setMaximumHeight(190)
            self.receipts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            self.receipts.horizontalHeader().setStretchLastSection(True)
            clear_inputs = QPushButton('Clear input check')
            clear_inputs.setObjectName('streamDeck_clearInputs')
            clear_inputs.clicked.connect(context.stream_deck.clear_inputs)
            monitor_layout.addRow(self.test_mode)
            monitor_layout.addRow(self.coverage)
            monitor_layout.addRow(self.receipts)
            monitor_layout.addRow(clear_inputs)
            layout.addWidget(monitor)
            self._monitor_signature = None
        grid = QGridLayout()
        self.keys = []
        for index in range(36):
            button = QPushButton()
            button.setMinimumSize(65, 76)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setObjectName(f'streamDeck_key_{index}')
            button.clicked.connect(lambda _checked=False, slot=index: self.select_slot(slot))
            grid.addWidget(button, index // 9, index % 9)
            self.keys.append(button)
        layout.addLayout(grid)
        dials_row = QHBoxLayout()
        self.dials = []
        for index in range(6):
            dial = QComboBox()
            dial.setObjectName(f'streamDeck_dial_{index}')
            for command, label in DIALS.items():
                dial.addItem(label, command)
            dial.currentIndexChanged.connect(self.save_dial_edits)
            dials_row.addWidget(dial)
            self.dials.append(dial)
        layout.addLayout(dials_row)
        editor = QGroupBox('Selected key')
        form = QFormLayout(editor)
        self.command = QComboBox()
        self.command.setObjectName('streamDeck_command')
        for command, label in COMMANDS.items():
            self.command.addItem(label, command)
        for endpoint in context.endpoint_registry.all():
            if endpoint.enabled:
                self.command.addItem(f'Hub endpoint · {endpoint.name}', f'endpoint:{endpoint.key}')
        self.label = QLineEdit()
        self.label.setMaxLength(80)
        self.color = QLineEdit()
        self.icon = QComboBox()
        self.icon.addItems(ICONS)
        self.accent = QLineEdit()
        self.accent.setPlaceholderText('Automatic from display colors')
        self.accent.setObjectName('streamDeck_accent')
        self.inputs = QTextEdit()
        self.inputs.setMaximumHeight(75)
        self.inputs.setToolTip('Endpoint inputs as JSON, for example {"preset": "camera"}.')
        for name, widget in [('label', self.label), ('color', self.color), ('icon', self.icon), ('inputs', self.inputs)]:
            widget.setObjectName(f'streamDeck_{name}')
        form.addRow('Action or menu', self.command)
        form.addRow('Short label', self.label)
        form.addRow('Key background (#RRGGBB)', self.color)
        form.addRow('Icon / accent (#RRGGBB or blank)', self.accent)
        form.addRow('Icon', self.icon)
        form.addRow('Endpoint inputs', self.inputs)
        self.command.currentIndexChanged.connect(self.command_changed)
        self.label.textEdited.connect(self.capture_slot)
        self.color.textEdited.connect(self.capture_slot)
        self.accent.textEdited.connect(self.capture_slot)
        self.icon.currentIndexChanged.connect(self.capture_slot)
        self.inputs.textChanged.connect(self.capture_slot)
        layout.addWidget(editor)
        choices_box = QGroupBox('Saved choices used by cue buttons and dials')
        choices_form = QFormLayout(choices_box)
        self.choices = {}
        sources = {
            'service_logo': [(value.name, value.uuid) for value in context.config.integrations.propresenter.service_logos],
            'testimony_logo': [(value.name, value.uuid) for value in context.config.integrations.propresenter.service_logos],
            'macro': [(value.macro_name, value.macro_name) for value in context.config.integrations.propresenter.macros],
            'playlist': [(value, value) for value in context.propresenter.audio.config.playlists],
        }
        for key, items in sources.items():
            combo = QComboBox()
            combo.setObjectName('streamDeck_choice_' + key)
            combo.addItem('Choose automatically / not selected', '')
            for label, value in items: combo.addItem(label, value)
            self.choices[key] = combo
            choices_form.addRow(key.replace('_', ' ').title(), combo)
        layout.addWidget(choices_box)
        styles_box = QGroupBox('Shared colors — picker pages, key accents and dial display')
        styles_form = QFormLayout(styles_box)
        self.style_group = QComboBox()
        self.style_group.setObjectName('streamDeck_styleGroup')
        for key in DEFAULT_STYLES: self.style_group.addItem(key.replace('_', ' ').title(), key)
        self.style_accent = QLineEdit()
        self.style_accent.setObjectName('streamDeck_styleAccent')
        self.style_background = QLineEdit()
        self.style_background.setObjectName('streamDeck_styleBackground')
        self.style_group.currentIndexChanged.connect(self.load_style)
        self.style_accent.textEdited.connect(self.capture_style)
        self.style_background.textEdited.connect(self.capture_style)
        styles_form.addRow('Color family', self.style_group)
        styles_form.addRow('Icon / accent (#RRGGBB)', self.style_accent)
        styles_form.addRow('Menu / dial background (#RRGGBB)', self.style_background)
        layout.addWidget(styles_box)
        controls = QHBoxLayout()
        self.swap_target = QSpinBox()
        self.swap_target.setObjectName('streamDeck_swapTarget')
        self.swap_target.setRange(1, 36)
        controls.addWidget(QLabel('Move to key'))
        controls.addWidget(self.swap_target)
        for label, name, callback in [
            ('Swap', 'swap', self.swap), ('Reload', 'reload', self.reload),
            ('Reset preview', 'reset', self.reset), ('Apply layout', 'apply', self.apply),
            ('Export setup…', 'export', self.export),
        ]:
            button = QPushButton(label)
            button.setObjectName(f'streamDeck_{name}')
            button.clicked.connect(callback)
            controls.addWidget(button)
        layout.addLayout(controls)
        helper_box = QGroupBox('Stream Deck setup — quick help')
        helper = QLabel(
            '1. Connect the Stream Deck + XL by USB to this Mac and install the Elgato Stream Deck app.\n'
            '2. Click Export setup above. Open ProductionHub.streamDeckPlugin in Elgato, then accept the Production Hub + XL profile.\n'
            '3. If the profile is missing, import ProductionHub-PlusXL.streamDeckProfile from Elgato Preferences → Profiles.\n'
            '4. Select the Production Hub + XL profile. Keep Production Hub running on this Mac.\n'
            '5. Edit keys, dial assignments, choices and colors here, then click Apply layout. Changes appear automatically. No export or plugin reinstall is needed.\n'
            'Export setup also saves your edits and includes stream_deck.json as a layout backup. The Elgato profile contains the slot bindings, while Hub stores your button assignments.\n'
            '6. If Hub uses an access token, enter it in the plugin Connection Settings. Export again if the Hub port changes.\n'
            'Logo and macro source names are managed in Input Lists. Status on the deck shows connection problems.\n'
            + ('The live input monitor and input-test mode above are development tools. Turn test mode off to send live cues.' if self.development_mode else 'Cue and Clear buttons perform live actions. Hardware rehearsal and input diagnostics are available when Production Hub runs from source.')
        )
        helper.setObjectName('streamDeck_setupHelp')
        helper.setWordWrap(True)
        helper_layout = QHBoxLayout(helper_box)
        helper_layout.addWidget(helper)
        layout.addWidget(helper_box)
        layout.addStretch()
        self.reload()
        if self.development_mode:
            self.input_timer = QTimer(self)
            self.input_timer.setInterval(400)
            self.input_timer.timeout.connect(self.refresh_inputs)
            self.input_timer.start()
            self.refresh_inputs()

    def refresh_inputs(self) -> None:
        if not self.development_mode: return
        snapshot = self.context.stream_deck.input_snapshot()
        self.test_mode.blockSignals(True)
        self.test_mode.setChecked(snapshot['testMode'])
        self.test_mode.blockSignals(False)
        signature = json.dumps(snapshot, sort_keys=True)
        if signature == self._monitor_signature: return
        self._monitor_signature = signature
        mode = 'INPUT TEST — no live cues' if snapshot['testMode'] else 'LIVE — cue buttons operate connected equipment'
        self.coverage.setText(f"{mode} · Keys {len(snapshot['keys'])}/36 · Dials {len(snapshot['dials'])}/6 · Touch {len(snapshot['touch'])}/6")
        events = list(reversed(snapshot['events']))[:60]
        self.receipts.setRowCount(len(events))
        for row, event in enumerate(events):
            control = (f"{event['slot'] // 9 + 1}{chr(65 + event['slot'] % 9)}" if event['controller'] == 'Keypad' else f"Dial {chr(65 + event['slot'])}")
            values = [event['time'], control, event['type'] + (f" {event['ticks']:+}" if event['type'] == 'dialRotate' else ''), event['page'], event['label'] or 'Unused', event['status'] + ' · ' + event['detail']]
            for column, value in enumerate(values): self.receipts.setItem(row, column, QTableWidgetItem(str(value)))
        self._seen_keys = set(snapshot['keys'])
        if hasattr(self, 'draft'): self.render()

    def load_style(self) -> None:
        if not hasattr(self, 'draft'): return
        colors = self.draft['styles'][self.style_group.currentData()]
        self.style_accent.setText(colors['accent'])
        self.style_background.setText(colors['background'])

    def capture_style(self) -> None:
        if not self._loading:
            self.draft['styles'][self.style_group.currentData()] = {'accent':self.style_accent.text(), 'background':self.style_background.text()}

    def reload(self) -> None:
        self.draft = self.context.stream_deck.snapshot()
        self.load_dials()
        self.load_style()
        for key, combo in self.choices.items():
            value = self.draft['selections'][key]
            if combo.findData(value) < 0: combo.addItem('Unavailable selection: ' + value, value)
            combo.setCurrentIndex(combo.findData(value))
        self.select_slot(self.selected_slot)
        self.status.setText('Saved layout loaded. Preview keys never run a cue.')

    def load_dials(self) -> None:
        self._loading = True
        for combo, value in zip(self.dials, self.draft['dials']):
            combo.setCurrentIndex(combo.findData(value))
        self._loading = False

    def select_slot(self, index: int) -> None:
        self._loading = True
        self.selected_slot = index
        slot = self.draft['slots'][index]
        self.command.setCurrentIndex(self.command.findData(slot['command']))
        self.label.setText(slot.get('label', ''))
        self.color.setText(slot.get('color', '#243247'))
        self.accent.setText(slot.get('accent', ''))
        self.icon.setCurrentText(slot.get('icon', 'cue'))
        self.inputs.setPlainText(json.dumps(slot.get('inputs', {})))
        self._loading = False
        self.render()

    def command_changed(self) -> None:
        if not self._loading:
            default = next((slot for slot in default_slots() if slot['command'] == self.command.currentData()), None)
            self.label.setText(default['label'] if default else self.command.currentText())
            if default: self.icon.setCurrentText(default['icon'])
            self.capture_slot()

    def capture_slot(self) -> bool:
        if self._loading:
            return False
        try:
            inputs = json.loads(self.inputs.toPlainText())
            if not isinstance(inputs, dict):
                raise ValueError('Endpoint inputs must be a JSON object')
        except ValueError as exc:
            self.status.setText(str(exc))
            return False
        self.draft['slots'][self.selected_slot] = {
            'command': self.command.currentData(), 'label': self.label.text(),
            'color': self.color.text(), 'icon': self.icon.currentText(), 'inputs': inputs, **({'accent':self.accent.text()} if self.accent.text() else {}),
        }
        self.render()
        return True

    def save_dial_edits(self) -> None:
        if not self._loading:
            self.draft['dials'] = [combo.currentData() for combo in self.dials]

    def render(self) -> None:
        for index, (button, slot) in enumerate(zip(self.keys, self.draft['slots'])):
            button.setText(textwrap.fill(slot.get('label', '') or '—', width=13))
            button.setToolTip(f"{index // 9 + 1}{chr(65 + index % 9)} · {slot['command']}")
            color = slot.get('color', '#243247')
            if not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
                color = '#243247'
            border = '#7bd8ac' if index in getattr(self, '_seen_keys', set()) else '#ffffff' if index == self.selected_slot else '#526176'
            button.setStyleSheet(f'QPushButton {{ background: {color}; color: white; border: 2px solid {border}; border-radius: 8px; }}')

    def swap(self) -> None:
        if not self.capture_slot():
            return
        destination = self.swap_target.value() - 1
        slots = self.draft['slots']
        slots[self.selected_slot], slots[destination] = slots[destination], slots[self.selected_slot]
        self.select_slot(destination)

    def reset(self) -> None:
        self.draft['slots'] = default_slots()
        self.draft['dials'] = list(DEFAULT_DIALS)
        self.draft['styles'] = json.loads(json.dumps(DEFAULT_STYLES))
        self.load_style()
        self.load_dials()
        self.select_slot(0)
        self.status.setText('Default layout preview. Apply to save it.')

    def apply(self) -> bool:
        if not self.capture_slot():
            return False
        try:
            self.draft = self.context.stream_deck.update({
                'revision': self.draft['revision'], 'slots': self.draft['slots'], 'dials': self.draft['dials'],
                'styles': self.draft['styles'],
                'selections': {key:combo.currentData() for key,combo in self.choices.items()},
            })
            self.status.setText('Layout saved. The deck applies it on Home after the current press finishes.')
            return True
        except (ValueError, TypeError) as exc:
            self.status.setText(str(exc))
            return False

    def export(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, 'Export Stream Deck setup')
        if folder:
            if not self.apply():
                return
            try:
                export_setup(Path(folder), port=self.context.config.api.port, layout=self.draft)
                self.status.setText(f'Layout saved and setup exported to {folder}, including stream_deck.json. This deck updates automatically; reinstall only for initial setup.')
            except OSError as exc:
                self.status.setText(str(exc))


def build_page(context) -> QWidget:
    return StreamDeckPage(context)
