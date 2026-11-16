from __future__ import annotations

import json
import re
import textwrap
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSizePolicy, QSpinBox, QTextEdit, QWidget,
)

from production_hub.integrations.stream_deck import COMMANDS, DIALS, ICONS, default_slots
from production_hub.integrations.stream_deck_package import export_setup
from production_hub.ui.pages.common import scroll_page, title


class StreamDeckPage(QWidget):
    def __init__(self, context) -> None:
        super().__init__()
        self.context = context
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
        self.inputs = QTextEdit()
        self.inputs.setMaximumHeight(75)
        self.inputs.setToolTip('Endpoint inputs as JSON, for example {"preset": "camera"}.')
        for name, widget in [('label', self.label), ('color', self.color), ('icon', self.icon), ('inputs', self.inputs)]:
            widget.setObjectName(f'streamDeck_{name}')
        form.addRow('Action or menu', self.command)
        form.addRow('Short label', self.label)
        form.addRow('Color (#RRGGBB)', self.color)
        form.addRow('Icon', self.icon)
        form.addRow('Endpoint inputs', self.inputs)
        self.command.currentIndexChanged.connect(self.command_changed)
        self.label.textEdited.connect(self.capture_slot)
        self.color.textEdited.connect(self.capture_slot)
        self.icon.currentIndexChanged.connect(self.capture_slot)
        self.inputs.textChanged.connect(self.capture_slot)
        layout.addWidget(editor)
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
        layout.addStretch()
        self.reload()

    def reload(self) -> None:
        self.draft = self.context.stream_deck.snapshot()
        self.load_dials()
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
        self.icon.setCurrentText(slot.get('icon', 'cue'))
        self.inputs.setPlainText(json.dumps(slot.get('inputs', {})))
        self._loading = False
        self.render()

    def command_changed(self) -> None:
        if not self._loading:
            self.label.setText(self.command.currentText())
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
            'color': self.color.text(), 'icon': self.icon.currentText(), 'inputs': inputs,
        }
        self.render()
        return True

    def save_dial_edits(self) -> None:
        if not self._loading:
            self.draft['dials'] = [combo.currentData() for combo in self.dials]

    def render(self) -> None:
        for index, (button, slot) in enumerate(zip(self.keys, self.draft['slots'])):
            button.setText(textwrap.fill(slot.get('label', '') or '—', width=13))
            button.setToolTip(f"Key {index + 1} · {slot['command']}")
            color = slot.get('color', '#243247')
            if not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
                color = '#243247'
            border = '#ffffff' if index == self.selected_slot else '#526176'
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
        self.draft['dials'] = list(DIALS)
        self.load_dials()
        self.select_slot(0)
        self.status.setText('Default layout preview. Apply to save it.')

    def apply(self) -> None:
        if not self.capture_slot():
            return
        try:
            self.draft = self.context.stream_deck.update({
                'revision': self.draft['revision'], 'slots': self.draft['slots'], 'dials': self.draft['dials'],
            })
            self.status.setText('Layout saved. The deck applies it on Home after the current press finishes.')
        except (ValueError, TypeError) as exc:
            self.status.setText(str(exc))

    def export(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, 'Export Stream Deck setup')
        if folder:
            try:
                export_setup(Path(folder), port=self.context.config.api.port)
                self.status.setText(f'Setup exported to {folder}. Open ProductionHub.streamDeckPlugin and accept the + XL profile.')
            except OSError as exc:
                self.status.setText(str(exc))


def build_page(context) -> QWidget:
    return StreamDeckPage(context)
