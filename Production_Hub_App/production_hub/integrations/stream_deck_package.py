from __future__ import annotations

import json
import sys
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid5
from zipfile import ZIP_DEFLATED, ZipFile

PLUGIN_ID = 'org.icas.productionhub'
PROFILE_ID = '9242EC5B-B322-4FC0-97F7-2F76882CF388'
PAGE_ID = 'e5a4c0c7-8106-4a54-bd94-854a5cf6f222'


def plugin_source() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS) / 'stream_deck' / f'{PLUGIN_ID}.sdPlugin'
    return Path(__file__).resolve().parents[2] / 'stream_deck' / f'{PLUGIN_ID}.sdPlugin'


def profile_bytes() -> bytes:
    """One fixed Elgato page, with Hub menus rendered into the same slots."""
    version = json.loads((plugin_source() / 'manifest.json').read_text())['Version']
    def action(index: int, controller: str) -> dict:
        return {
            'ActionID': str(uuid5(UUID(PROFILE_ID), f'{controller}-{index}')),
            'Name': 'Production Hub', 'UUID': f'{PLUGIN_ID}.slot',
            'Plugin': {'Name': 'Production Hub', 'UUID': PLUGIN_ID, 'Version': version},
            'Settings': {'slot': index}, 'State': 0,
            'States': [{'Title': '', 'ShowTitle': controller == 'Encoder',
                        'FontSize': 12, 'TitleAlignment': 'middle'}],
        }

    page = {'Name': 'Service', 'Controllers': [
        {'Type': 'Keypad', 'Actions': {f'{i % 9},{i // 9}': action(i, 'Keypad') for i in range(36)}},
        {'Type': 'Encoder', 'Actions': {f'{i},0': action(i, 'Encoder') for i in range(6)}},
    ]}
    manifest = {'Name': 'Production Hub + XL', 'Version': '3.0',
                'Device': {'Model': '20GBX9901'},
                'Pages': {'Current': PAGE_ID, 'Default': PAGE_ID, 'Pages': [PAGE_ID]}}
    buffer = BytesIO()
    with ZipFile(buffer, 'w', ZIP_DEFLATED) as archive:
        root = f'{PROFILE_ID}.sdProfile'
        archive.writestr(f'{root}/manifest.json', json.dumps(manifest, indent=2))
        archive.writestr(f'{root}/Profiles/{PAGE_ID.upper()}/manifest.json', json.dumps(page, indent=2))
    return buffer.getvalue()


def export_setup(destination: Path, *, port: int = 1337, layout: dict | None = None) -> tuple[Path, Path]:
    source = plugin_source()
    if not (source / 'manifest.json').is_file():
        raise FileNotFoundError('The Stream Deck plugin assets are missing from this Hub build')
    destination.mkdir(parents=True, exist_ok=True)
    if layout is not None:
        (destination / 'stream_deck.json').write_text(json.dumps(layout, indent=2), encoding='utf-8')
    profile = profile_bytes()
    profile_path = destination / 'ProductionHub-PlusXL.streamDeckProfile'
    profile_path.write_bytes(profile)
    plugin_path = destination / 'ProductionHub.streamDeckPlugin'
    with ZipFile(plugin_path, 'w', ZIP_DEFLATED) as archive:
        for file in sorted(source.rglob('*')):
            if file.is_file():
                archive.write(file, f'{source.name}/{file.relative_to(source).as_posix()}')
        archive.writestr(f'{source.name}/profiles/production-hub.streamDeckProfile', profile)
        archive.writestr(f'{source.name}/connection.json', json.dumps({'baseUrl': f'http://127.0.0.1:{port}'}))
    return plugin_path, profile_path
