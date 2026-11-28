import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from production_hub.api.server import create_app
from production_hub.app.bootstrap import build_context
from production_hub.core.config.defaults import build_default_config
from production_hub.core.config.models import AppPaths
from production_hub.core.endpoints.models import ActionDefinition
from production_hub.integrations.obs.service import ObsService, PAUSE_SCENE
from production_hub.integrations.stream_deck import StreamDeckService
from production_hub.state.state_repository import RuntimeStateRepository


def rig(tmp_path):
    repo = RuntimeStateRepository(tmp_path / 'state', tmp_path / 'backups')
    config = build_default_config().integrations.obs
    config.known_scenes.append(PAUSE_SCENE)
    service = ObsService(config, repo)
    scene = {'actual': 'ProPresenter Input', 'fail': False}
    writes = []

    async def call(method, *args):
        if method == 'get_current_program_scene':
            return SimpleNamespace(current_program_scene_name=scene['actual'])
        if scene['fail']:
            raise RuntimeError('OBS offline')
        if method == 'set_current_program_scene':
            writes.append(args[0])
            scene['actual'] = args[0]
    service.client.call = AsyncMock(side_effect=call)
    service.client.connect = AsyncMock(return_value=True)
    return service, repo, scene, writes


def test_pause_supports_both_scene_spellings_in_existing_profiles():
    config = build_default_config().integrations.obs
    assert ObsService(config).pause_state()['scene'] == 'Stream Pause'
    config.known_scenes.append('Pause Stream')
    assert ObsService(config).pause_state()['scene'] == 'Pause Stream'


@pytest.mark.asyncio
async def test_pause_remembers_latest_hub_scene_across_restart_and_reconnect(tmp_path):
    service, repo, scene, writes = rig(tmp_path)
    await service.set_scene('PTZ Camera')
    await service.set_stream_pause(True)
    await service.set_scene('Audience Camera')
    await service.set_scene('Testimonies', transition_name='Cut', duration_ms=100)
    assert writes == ['PTZ Camera', PAUSE_SCENE]
    assert scene['actual'] == PAUSE_SCENE
    # A fresh service loads the durable hold and latest intended scene.
    restarted = ObsService(service.config, RuntimeStateRepository(tmp_path / 'state', tmp_path / 'backups'))
    restarted.client = service.client
    scene['actual'] = 'Manually Changed OBS Scene'
    assert await restarted.connect()
    assert scene['actual'] == PAUSE_SCENE
    assert restarted.pause_state()['resumeScene'] == 'Testimonies'
    # Reads and manual changes never replace Hub intent.
    scene['actual'] = 'External Scene'
    await restarted.get_current_scene()
    assert scene['actual'] == PAUSE_SCENE
    await restarted.set_stream_pause(False)
    assert scene['actual'] == 'Testimonies'
    assert not RuntimeStateRepository(tmp_path / 'state', tmp_path / 'backups').load().stream_paused
    count = len(writes)
    await restarted.set_stream_pause(False)
    assert len(writes) == count


@pytest.mark.asyncio
async def test_explicit_transitions_still_apply_when_not_paused(tmp_path):
    service, _, _, writes = rig(tmp_path)
    await service.set_scene('PTZ Camera')
    await service.set_scene('PTZ Camera', transition_name='Cut', duration_ms=50)
    assert writes == ['PTZ Camera', 'PTZ Camera']
    service.client.call.assert_any_await('set_current_scene_transition', 'Cut')
    service.client.call.assert_any_await('set_current_scene_transition_duration', 50)
    await service.set_stream_pause(True)
    before = service.client.call.await_count
    await service.set_scene('Audience Camera', transition_name='Fade', duration_ms=1500)
    assert service.client.call.await_count == before


@pytest.mark.asyncio
async def test_failed_pause_or_resume_retains_hold_and_failed_storage_never_releases(tmp_path):
    service, repo, scene, writes = rig(tmp_path)
    # Pausing before any Hub cue captures the existing program scene as fallback.
    scene['fail'] = True
    with pytest.raises(RuntimeError):
        await service.set_stream_pause(True)
    assert service.pause_state()['enabled']
    assert repo.load().stream_paused
    scene['fail'] = False
    await service.connect()
    await service.set_scene('PTZ Camera')
    scene['fail'] = True
    with pytest.raises(RuntimeError):
        await service.set_stream_pause(False)
    assert service.pause_state()['enabled']
    assert repo.load().stream_paused
    scene['fail'] = False
    with patch.object(repo, 'update', side_effect=OSError('disk unavailable')):
        with pytest.raises(OSError):
            await service.set_stream_pause(False)
    assert scene['actual'] == PAUSE_SCENE
    assert service.pause_state()['enabled']
    await service.set_stream_pause(False)
    before = list(writes)
    with patch.object(repo, 'update', side_effect=OSError('disk unavailable')):
        with pytest.raises(OSError):
            await service.set_stream_pause(True)
    assert not service.pause_state()['enabled']
    assert writes == before


def test_scene_requests_from_separate_event_loops_never_escape_pause(tmp_path):
    service, _, scene, writes = rig(tmp_path)
    real_call = service.client.call
    entering_pause = threading.Event()
    release_pause = threading.Event()

    async def slow_call(method, *args):
        if method == 'set_current_program_scene' and args[0] == PAUSE_SCENE:
            entering_pause.set()
            assert await asyncio.to_thread(release_pause.wait, 2)
        return await real_call(method, *args)
    service.client.call = slow_call
    def request(index):
        asyncio.run(service.set_scene(f'Hub Cue {index}', transition_name='Cut'))
    with ThreadPoolExecutor(max_workers=4) as pool:
        starting = pool.submit(lambda: asyncio.run(service.set_stream_pause(True)))
        assert entering_pause.wait(2)
        waiting = pool.submit(request, 99)
        release_pause.set()
        starting.result(timeout=3)
        waiting.result(timeout=3)
        list(pool.map(request, range(8)))
    assert writes == [PAUSE_SCENE]
    latest = service.pause_state()['resumeScene']
    asyncio.run(service.set_stream_pause(False))
    assert writes == [PAUSE_SCENE, latest]


def test_pause_api_holds_all_hub_presets_custom_transitions_and_auto_show(tmp_path):
    context = build_context(tmp_path)
    service, _, scene, writes = rig(tmp_path / 'obs')
    context.obs = service
    # All ProPresenter methods are isolated. No test cue reaches production.
    for method in ('trigger_presentation_label', 'trigger_service_logo', 'clear_announcements', 'clear_slide'):
        setattr(context.propresenter, method, AsyncMock())
    client = TestClient(create_app(context))
    try:
        for bad in ({}, {'enabled': 'false'}, {'enabled': 1}):
            assert client.post('/pause-stream', json=bad).status_code == 422
        assert not client.get('/pause-stream').json()['enabled']
        assert not writes
        assert client.post('/pause-stream', json={'enabled': True}).status_code == 200
        for preset in ('camera', 'show_slides', 'service_logo', 'testimonies', 'stream_beginning', 'ending_stream'):
            response = client.post('/preset?clearslide=true', json={'preset': preset, 'service_logo_uuid': 'fixture-logo', 'clear_delay_seconds': 0})
            assert response.status_code == 200, response.text
            assert scene['actual'] == PAUSE_SCENE
        context.propresenter.trigger_presentation_label.assert_any_await('PTZ Camera')
        context.propresenter.trigger_service_logo.assert_awaited()
        context.propresenter.clear_announcements.assert_awaited()
        context.propresenter.clear_slide.assert_awaited()
        assert writes == [PAUSE_SCENE]
        # The explicit route and configurable action used by Auto-Show both
        # respect the hold, including requests with a custom transition.
        assert client.get('/scene/set', params={'name': 'Audience Camera', 'transition': 'Cut', 'duration': 100}).status_code == 200
        context.endpoint_registry.remove('scene_set')
        assert client.get('/scene/set', params={'name': 'PTZ Camera', 'transition': 'Cut', 'duration': 100}).status_code == 200
        assert writes == [PAUSE_SCENE]
        action = ActionDefinition('obs.set_scene', {'scene': 'ProPresenter Input', 'transition_policy': True})
        asyncio.run(context.endpoint_executor.router._handlers['obs.set_scene'](action, {}))
        assert writes == [PAUSE_SCENE]
        state = client.get('/api/stream-deck/state').json()
        assert state['pauseStream'] is True
        assert client.get('/pause-stream').json()['resumeScene'] == 'ProPresenter Input'
        # Resuming changes only OBS; it never replays the ProPresenter cue.
        counts = context.propresenter.trigger_presentation_label.await_count
        assert client.post('/pause-stream', json={'enabled': False}).status_code == 200
        assert scene['actual'] == 'ProPresenter Input'
        assert context.propresenter.trigger_presentation_label.await_count == counts
        context.config.api.access_token = 'pause-test-token'
        assert client.post('/pause-stream', json={'enabled': True}).status_code == 401
        assert client.post('/pause-stream', json={'enabled': True}, headers={'X-Production-Hub-Token': 'pause-test-token'}).status_code == 200
    finally:
        context.video.shutdown()


def test_existing_deck_gets_pause_below_status_without_overwriting_custom_keys(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    service = StreamDeckService(paths)
    data = service.snapshot()
    data['slots'][17] = dict(data['slots'][6])  # legacy empty position
    service.update(data)
    migrated = StreamDeckService(paths).snapshot()
    assert migrated['slots'][8]['command'] == 'status'
    assert migrated['slots'][17]['command'] == 'pause_stream'
    assert StreamDeckService(paths).snapshot() == migrated
    migrated['slots'][17] = dict(migrated['slots'][1], label='My custom camera')
    StreamDeckService(paths).update(migrated)
    assert StreamDeckService(paths).snapshot()['slots'][17]['label'] == 'My custom camera'
