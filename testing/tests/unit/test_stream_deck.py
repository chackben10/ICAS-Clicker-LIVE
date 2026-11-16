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
            assert config['slots'][21]['command'] == 'tracking'
            assert state['tracking']['enabled'] is False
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


def test_tracking_desired_state_start_cancel_and_auth_contract() -> None:
    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        context.video.set_tracking_activity = MagicMock()
        context.video.reconfigure_tracking = MagicMock()
        context.ptz_automation.arm = MagicMock(return_value=(False, 'Waiting for fresh analysis'))
        try:
            with TestClient(create_app(context)) as client:
                assert client.post('/api/camera/subject-tracking', json={'enabled': 'false'}).status_code == 422
                response = client.post('/api/camera/subject-tracking', json={'enabled': True})
                assert response.status_code == 200
                assert response.json()['requested']
                assert not response.json()['enabled']
                first_task = context.subject_tracking_control._arm_task
                assert client.post('/api/camera/subject-tracking', json={'enabled': True}).status_code == 200
                assert context.subject_tracking_control._arm_task is first_task
                response = client.post('/api/camera/subject-tracking', json={'enabled': False})
                assert response.status_code == 200
                assert not response.json()['requested']
                assert not response.json()['motionAuthority']
                assert context.config.integrations.camera_tracking.automation.mode == 'off'
                assert context.subject_tracking_control._arm_task is None
                assert context.config_repository.load_app_config().integrations.camera_tracking.automation.mode == 'off'
                context.config.api.access_token = 'tracking-test-token'
                assert client.post('/api/camera/subject-tracking', json={'enabled': True}).status_code == 401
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
        for asset in ['plugin.mjs', 'engine.mjs', 'inspector.html', 'icon.png', 'icon@2x.png']:
            assert archive.read(root + asset)
    with ZipFile(BytesIO(profile.read_bytes())) as archive:
        manifests = [json.loads(archive.read(name)) for name in archive.namelist() if name.endswith('manifest.json')]
        page = next(value for value in manifests if 'Controllers' in value)
        keys, dials = page['Controllers']
        assert len(keys['Actions']) == 36
        assert len(dials['Actions']) == 6
        assert keys['Actions']['8,3']['Settings'] == {'slot': 35}
        assert dials['Actions']['5,0']['Settings'] == {'slot': 5}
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
    writes = [value for value in output['calls'] if value['method'] == 'POST']
    assert writes == [{'path': '/preset', 'method': 'POST', 'body': {'preset': 'camera'}}]


def test_tracking_request_can_be_cancelled_from_another_server_loop() -> None:
    import asyncio
    import threading

    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        context.video.set_tracking_activity = MagicMock()
        context.video.reconfigure_tracking = MagicMock()
        context.ptz_automation.arm = MagicMock(return_value=(False, 'Waiting for fresh analysis'))
        ready = threading.Event()
        finish = threading.Event()
        errors = []

        def worker() -> None:
            async def pending_start() -> None:
                await context.subject_tracking_control.set_enabled(True)
                ready.set()
                while not finish.is_set():
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0)
            try:
                asyncio.run(pending_start(), debug=True)
            except Exception as exc:
                errors.append(exc)
                ready.set()

        thread = threading.Thread(target=worker)
        thread.start()
        try:
            assert ready.wait(3)
            assert not errors
            assert context.subject_tracking_control.requested()
            asyncio.run(context.subject_tracking_control.set_enabled(False), debug=True)
            assert not context.subject_tracking_control.requested()
            assert context.subject_tracking_control._arm_task is None
        finally:
            finish.set()
            thread.join(timeout=3)
            context.video.shutdown()
        assert not thread.is_alive()
        assert not errors


def test_failed_tracking_configuration_restores_memory_and_does_not_arm() -> None:
    import asyncio

    with TemporaryDirectory() as temp:
        context = build_context(Path(temp))
        context.video.set_tracking_activity = MagicMock()
        original = context.config.integrations.camera_tracking
        context.config_repository.save_runtime_app_config = MagicMock(side_effect=OSError('disk unavailable'))
        try:
            with pytest.raises(OSError):
                asyncio.run(context.subject_tracking_control.set_enabled(True))
            assert context.config.integrations.camera_tracking is original
            assert not context.subject_tracking_control.requested()
            assert context.subject_tracking_control._arm_task is None
            assert not context.ptz_automation.armed
        finally:
            context.video.shutdown()
