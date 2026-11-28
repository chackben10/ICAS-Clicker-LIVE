from __future__ import annotations

import json
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from production_hub.api.server import create_app
from production_hub.app.bootstrap import build_context
from production_hub.core.config.models import AppPaths
from production_hub.integrations.stream_deck import StreamDeckConfig, StreamDeckService
from production_hub.integrations.stream_deck_package import export_setup, plugin_source


def test_stream_deck_state_and_atomic_configuration_contract() -> None:
    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        try:
            client = TestClient(create_app(context))
            state = client.get('/api/stream-deck/state').json()
            config = state['config']
            # PTZ Auto-Track was removed with subject tracking (2026-11).
            assert config['slots'][21]['command'] == 'blank'
            assert 'tracking' not in state
            # Reading status must not contact ProPresenter or OBS.
            context.propresenter.client.get = MagicMock(side_effect=AssertionError('unexpected network'))
            context.obs.client.call = MagicMock(side_effect=AssertionError('unexpected network'))
            assert client.get('/api/stream-deck/state').status_code == 200
            config['slots'][0]['label'] = 'Sunday Opening'
            response = client.post('/api/stream-deck/config', json={'revision': 0, 'slots': config['slots']})
            assert response.status_code == 200
            assert response.json()['revision'] == 1
            assert client.post('/api/stream-deck/config', json={'revision': 0, 'selections': {'macro': 'Old'}}).status_code == 409
            response = client.post('/api/stream-deck/config', json={'revision': 1, 'selections': {'service_logo': 'uuid'}})
            assert response.status_code == 200
            persisted = StreamDeckService(context.paths).snapshot()
            assert persisted['slots'][0]['label'] == 'Sunday Opening'
            assert persisted['selections']['service_logo'] == 'uuid'
            assert persisted['selections']['testimony_logo'] == ''
            before = persisted
            assert client.post('/api/stream-deck/config', json={'revision': 2, 'slots': []}).status_code == 422
            assert context.stream_deck.snapshot() == before
            context.config.api.access_token = 'deck-test-token'
            assert client.get('/api/stream-deck/state').status_code == 401
            assert client.post('/api/stream-deck/config', json={'revision': 2}).status_code == 401
            assert client.get('/api/stream-deck/state', headers={'X-Production-Hub-Token': 'deck-test-token'}).status_code == 200
        finally:
            context.video.shutdown()


def test_stream_deck_setup_export_contains_all_keys_dials_and_offline_assets(tmp_path: Path) -> None:
    plugin, profile = export_setup(tmp_path, port=1444)
    with ZipFile(plugin) as archive:
        root = 'org.icas.productionhub.sdPlugin/'
        manifest = json.loads(archive.read(root + 'manifest.json'))
        assert manifest['Profiles'][0]['DeviceType'] == 13
        assert json.loads(archive.read(root + 'connection.json'))['baseUrl'] == 'http://127.0.0.1:1444'
        assert archive.read(root + 'profiles/production-hub.streamDeckProfile') == profile.read_bytes()
        strip = json.loads(archive.read(root + 'strip.json'))
        assert {'surface', 'title', 'value', 'valueDetail', 'hint'} == {item['key'] for item in strip['items']}
        for index, item in enumerate(strip['items']):
            x, y, width, height = item['rect']
            assert 0 <= x < x + width <= 200
            assert 0 <= y < y + height <= 100
            for other in strip['items'][index + 1:]:
                ox, oy, ow, oh = other['rect']
                assert item.get('zOrder', 0) != other.get('zOrder', 0) or x + width <= ox or ox + ow <= x or y + height <= oy or oy + oh <= y
        for asset in ['plugin.mjs', 'input.mjs', 'engine.mjs', 'inspector.html', 'icon.png', 'icon@2x.png']:
            assert archive.read(root + asset)
    with ZipFile(BytesIO(profile.read_bytes())) as archive:
        manifests = [json.loads(archive.read(name)) for name in archive.namelist() if name.endswith('manifest.json')]
        umbrella = next(value for value in manifests if 'Pages' in value)
        assert umbrella['Device']['Model'] == '20GBX9901'
        assert umbrella['Version'] == '3.0'
        pages = umbrella['Pages']
        assert pages['Current'] in pages['Pages']
        assert pages['Default'] in pages['Pages']
        for page_id in pages['Pages']:
            assert any(name.endswith(f'/Profiles/{page_id.upper()}/manifest.json') for name in archive.namelist())
        page = next(value for value in manifests if 'Controllers' in value)
        keys, dials = page['Controllers']
        assert len(keys['Actions']) == 36
        assert len(dials['Actions']) == 6
        assert keys['Actions']['8,3']['Settings'] == {'slot': 35}
        assert dials['Actions']['5,0']['Settings'] == {'slot': 5}
        for controller in page['Controllers']:
            for action in controller['Actions'].values():
                assert action['Plugin']['Version'] == manifest['Version']
                assert action['States'][0]['Title'] == ''
                assert action['States'][0]['ShowTitle'] is (controller['Type'] == 'Encoder')
    assert (plugin_source() / 'engine.mjs').is_file()


def test_stream_deck_plugin_operator_workflows() -> None:
    node = shutil.which('node')
    assert node, 'Node.js 24 is required to verify the Stream Deck plugin'
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([node, '--test', 'testing/tests/stream_deck/engine.test.mjs'], cwd=root, capture_output=True, text=True, timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('change', [
    {'slots': []}, {'dials': ['unknown'] * 6}, {'selections': {'wrong': 'value'}},
])
def test_stream_deck_rejects_incomplete_layouts(change: dict) -> None:
    data = StreamDeckConfig().to_dict()
    data.update(change)
    with pytest.raises(ValueError):
        StreamDeckConfig.from_dict(data)


def test_shipped_plugin_handles_elgato_registration_key_and_strip_events() -> None:
    node = shutil.which('node')
    assert node
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([
        node, '--import', str(root / 'testing/tests/stream_deck/sdk-preload.mjs'),
        str(plugin_source() / 'plugin.mjs'), '-port', '12345', '-pluginUUID', 'fixture',
        '-registerEvent', 'registerPlugin',
    ], cwd=root, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output['registered'] and output['renderedKey'] and output['renderedStrip']
    assert output['keyTitleCleared'] and output['dialTitleNamed']
    writes = [value for value in output['calls'] if value['method'] == 'POST' and value['path'] not in {'/api/stream-deck/input', '/api/stream-deck/input-result'}]
    assert writes == [{'path': '/preset', 'method': 'POST', 'body': {'preset': 'camera'}}]


def test_requested_operator_layout_and_blank_dials() -> None:
    config = StreamDeckConfig()
    expected = {
        0: ('stream_beginning', 'Stream Beginning'), 1: ('camera', 'Camera'),
        2: ('show_slides', 'Show Slides'), 3: ('service_logo', 'Service Logo'),
        4: ('testimonies', 'Testimonies'), 5: ('ending_stream', 'Ending Stream'),
        7: ('nsc_setup', 'NSC Setup'), 8: ('status', 'Status'),
        10: ('camera_clear', 'Camera'), 11: ('clear_slide', 'Clear Slide'),
        12: ('logo_clear', 'Service Logo'), 18: ('auto_show', 'Auto-Show'),
        17: ('pause_stream', 'Pause Stream'),
        19: ('clicker', 'Clicker Can Present'), 20: ('focus', 'Focus Time'),
        22: ('pads', 'Pads'),
        23: ('macro', 'Run Macro'), 31: ('clear_pads', 'Clear Music'),
    }
    for index, slot in enumerate(config.slots):
        assert (slot['command'], slot['label']) == expected.get(index, ('blank', ''))
    assert config.dials == ['service_logo', 'testimony_logo', 'macro', 'focus', 'blank', 'blank']
    assert StreamDeckConfig.from_dict(config.to_dict()).to_dict() == config.to_dict()


def test_input_monitor_receipts_test_mode_auth_and_editable_styles() -> None:
    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        try:
            client = TestClient(create_app(context))
            assert client.post('/api/stream-deck/test-mode', json={'enabled': True}).json() == {'testMode': True}
            payload = {'id':'physical-1', 'type':'keyDown', 'controller':'Keypad', 'slot':0, 'page':'home', 'label':'Stream Beginning', 'command':'stream_beginning'}
            ack = client.post('/api/stream-deck/input', json=payload).json()
            assert ack['received'] and ack['testMode'] and not ack['duplicate']
            assert StreamDeckService(context.paths).input_snapshot()['testMode'] is True
            assert client.post('/api/stream-deck/input', json=payload).json()['duplicate']
            assert client.post('/api/stream-deck/input-result', json={'id':'physical-1','status':'Test only','detail':'No cue sent'}).status_code == 200
            snapshot = client.get('/api/stream-deck/inputs').json()
            assert len(snapshot['events']) == 1 and snapshot['keys'] == [0]
            assert snapshot['events'][0]['status'] == 'Test only'
            for kind in ['dialRotate','dialDown','touchTap']:
                assert client.post('/api/stream-deck/input', json={'id':kind, 'type':kind, 'controller':'Encoder','slot':5,'ticks':1}).status_code == 200
            assert context.stream_deck.input_snapshot()['dials'] == [5]
            assert context.stream_deck.input_snapshot()['touch'] == [5]
            assert client.post('/api/stream-deck/input', json={**payload,'id':'bad','slot':36}).status_code == 422
            config = context.stream_deck.snapshot()
            config['slots'][0].update(label='Custom Start', icon='camera', accent='#123456')
            config['styles']['macro'] = {'accent':'#abcdef','background':'#102030'}
            assert client.post('/api/stream-deck/config',json=config).status_code == 200
            saved = StreamDeckService(context.paths).snapshot()
            assert saved['slots'][0]['icon'] == 'camera' and saved['slots'][0]['accent'] == '#123456'
            assert saved['styles']['macro']['background'] == '#102030'
            context.config.api.access_token = 'input-test-token'
            for path in ['/api/stream-deck/input','/api/stream-deck/input-result','/api/stream-deck/test-mode']:
                assert client.post(path,json=payload).status_code == 401
            assert client.get('/api/stream-deck/inputs').status_code == 401
        finally:
            context.video.shutdown()


def test_production_hub_keeps_dev_test_mode_and_receipts_out_of_release(tmp_path: Path) -> None:
    paths = AppPaths(tmp_path)
    dev = StreamDeckService(paths, development_mode=True)
    dev.set_test_mode(True)
    production = StreamDeckService(paths, development_mode=False)
    assert production.input_snapshot()['testMode'] is False
    result = production.record_input({'id':'release-key','controller':'Keypad','slot':0,'type':'keyDown'})
    assert result['received'] and not result['testMode'] and not result['monitoring']
    assert production.input_snapshot()['events'] == []
    assert StreamDeckService(paths, development_mode=True).input_snapshot()['testMode'] is True
    with pytest.raises(ValueError): production.set_test_mode(True)
