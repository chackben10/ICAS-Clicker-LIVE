from copy import deepcopy
from unittest.mock import AsyncMock
import asyncio

import pytest

from production_hub.core.config.models import ProPresenterConfig
from production_hub.integrations.propresenter.service import ProPresenterService
from testing.tests.unit.test_clicker_presentation_reliability import png, position


def song():
    counts = [1, 1, 1, 2, 1, 1]
    groups = [{'uuid': str(i), 'name': name,
               'slides': [{'enabled': i != 0, 'notes': f'{name} note {n}'} for n in range(counts[i])]} for i, name in enumerate(['Blank', 'Verse 1', 'Verse 2', 'Chorus', 'Verse 3', 'Bridge'])]
    return {'presentation': {'id': {'uuid': 'song', 'name': 'Gratitude'}, 'groups': groups,
                            'current_arrangement': 'kids', 'arrangements': [
                                {'id': {'uuid': 'song', 'name': 'Master'}, 'groups': ['0','1','2','3','4','5']},
                                {'id': {'uuid': 'kids', 'name': 'Kids Song'}, 'groups': ['0','1','2','3','4','3','5','5','5','3']}],
                            'total_cues': 7}}


def test_selected_arrangement_preserves_repeats_notes_and_disabled_cues():
    service = ProPresenterService(ProPresenterConfig())
    source = song()
    original = deepcopy(source)
    result = service._arranged_presentation(source)
    p = result['presentation']
    assert p['total_cues'] == 13
    assert [g['name'] for g in p['groups']] == ['Blank','Verse 1','Verse 2','Chorus','Verse 3','Chorus','Bridge','Bridge','Bridge','Chorus']
    assert p['groups'][5]['slides'] == original['presentation']['groups'][3]['slides']
    assert not p['groups'][0]['slides'][0]['enabled']
    assert source == original
    assert service._arranged_presentation(result) == result
    assert service._position_fits(position('song', 12), result)
    assert service._step_enabled(result, 11, 1) == 12


@pytest.mark.asyncio
async def test_live_and_library_reads_both_apply_selected_arrangement():
    service = ProPresenterService(ProPresenterConfig())
    service.client.get_json = AsyncMock(return_value=song())
    assert (await service.active_presentation())['presentation']['total_cues'] == 13
    assert (await service.presentation_by_uuid('song'))['presentation']['total_cues'] == 13


def test_master_and_older_responses_still_work_and_invalid_arrangements_fail_closed():
    service = ProPresenterService(ProPresenterConfig())
    source = song()
    source['presentation']['current_arrangement'] = 'song'
    assert service._arranged_presentation(source)['presentation']['total_cues'] == 7
    source['presentation']['current_arrangement'] = 'missing'
    with pytest.raises(ValueError): service._arranged_presentation(source)
    del source['presentation']['current_arrangement']
    assert service._arranged_presentation(source) == source


@pytest.mark.asyncio
async def test_arrangement_switch_invalidates_thumbnail_cache_and_inflight_images():
    service = ProPresenterService(ProPresenterConfig())
    source = song()
    service._arranged_presentation(source)
    started, release = asyncio.Event(), asyncio.Event()
    async def fetch(*args, **kwargs):
        started.set()
        await release.wait()
        return png()
    service.client.get_bytes = fetch
    task = asyncio.create_task(service.thumbnails.fetch('song', 3))
    await started.wait()
    service._note_position(position('song', 11), pushed=True)
    source['presentation']['current_arrangement'] = 'song'
    service._arranged_presentation(source)
    assert service._known_position is None
    release.set()
    await task
    assert service.thumbnails.get('song', 3) is None
    await service.thumbnails.fetch('song', 3)
    assert service.thumbnails.get('song', 3) is not None
    source['presentation']['current_arrangement'] = 'kids'
    service._arranged_presentation(source)
    assert service.thumbnails.get('song', 3) is None
