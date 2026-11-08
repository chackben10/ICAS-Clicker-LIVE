from __future__ import annotations

import io
import json

import pytest
from PIL import Image
from playwright.sync_api import expect


def payload(uuid='sermon', notes='Sermon notes'):
    return {'presentation': {'id': {'uuid': uuid, 'name': uuid}, 'groups': [{'slides': [{'enabled': True, 'text': '', 'notes': notes}]}]}, 'slide_index': {'presentation_index': {'presentation_id': {'uuid': uuid}, 'index': 0}}}


def image_bytes():
    b = io.BytesIO()
    Image.new('RGB', (220, 124), 'blue').save(b, format='PNG')
    return b.getvalue()


@pytest.mark.browser
def test_clicker_keeps_notes_when_snapshot_identity_disagrees(page, safe_web_base_url):
    state = payload()
    page.route('**/active-presentation', lambda route: route.fulfill(json=state))
    page.route('**/thumbnail?*', lambda route: route.fulfill(body=image_bytes(), content_type='image/png'))
    page.goto(safe_web_base_url+'/index.html')
    expect(page.locator('#presentationName')).to_have_text('sermon')
    state = payload('wrong-song', 'Wrong notes')
    state['slide_index']['presentation_index']['presentation_id']['uuid'] = 'sermon'
    page.evaluate('fetchStatus()')
    expect(page.locator('#presentationName')).to_have_text('sermon')
    assert 'Wrong notes' not in page.locator('body').inner_text()


@pytest.mark.browser
def test_clicker_retries_initial_thumbnail_failure_and_invalid_image(page, safe_web_base_url):
    attempts = []
    def thumbnail(route):
        attempts.append(1)
        if len(attempts) == 1:
            route.fulfill(status=503, body='retry')
        elif len(attempts) == 2:
            route.fulfill(body=b'not a PNG'*30, content_type='image/png')
        else:
            route.fulfill(body=image_bytes(), content_type='image/png')
    page.route('**/active-presentation', lambda route: route.fulfill(json=payload()))
    page.route('**/thumbnail?*', thumbnail)
    page.goto(safe_web_base_url+'/index.html')
    page.wait_for_function("document.querySelector('.slide-thumb')?.naturalWidth === 220", timeout=12000)
    assert len(attempts) >= 3


@pytest.mark.browser
def test_slow_status_requests_do_not_starve_rendering_or_overlap(page, safe_web_base_url):
    page.route('**/active-presentation', lambda route: route.fulfill(json=payload()))
    page.route('**/thumbnail?*', lambda route: route.fulfill(body=image_bytes(), content_type='image/png'))
    page.goto(safe_web_base_url+'/index.html')
    expect(page.locator('#presentationName')).to_have_text('sermon')
    result = page.evaluate("""async () => {
        const original = fetchJson;
        let active = 0, peak = 0, count = 0;
        fetchJson = async (...args) => {
            if (!args[0].endsWith('/active-presentation')) return original(...args);
            active++; count++; peak = Math.max(peak, active);
            await new Promise(resolve => setTimeout(resolve, 1300));
            const data = await original(...args);
            active--;
            return data;
        };
        await Promise.all([fetchStatus(), fetchStatus(), fetchStatus()]);
        fetchJson = original;
        return {peak, count};
    }""")
    assert result == {'peak': 1, 'count': 1}
    expect(page.locator('#presentationName')).to_have_text('sermon')


@pytest.mark.browser
def test_live_playlist_without_slide_number_is_not_labelled_inactive(page, safe_web_base_url):
    state = payload()
    state['slide_index'] = {'presentation_index': None}
    state['presentation_mode'] = 'live'
    page.route('**/active-presentation', lambda route: route.fulfill(json=state))
    page.route('**/thumbnail?*', lambda route: route.fulfill(body=image_bytes(), content_type='image/png'))
    page.goto(safe_web_base_url+'/index.html')
    expect(page.locator('#presentationName')).to_have_text('sermon')
    expect(page.locator('#statusText')).to_have_text('Live · Slide position unavailable')


@pytest.mark.browser
def test_estimated_position_is_highlighted_and_labelled(page, safe_web_base_url):
    slides = [{'enabled': True, 'text': '', 'notes': f'Note {n}'} for n in range(6)]
    state = {'presentation': {'id': {'uuid': 'sermon', 'name': 'sermon'}, 'groups': [{'slides': slides}]},
             'slide_index': {'presentation_index': {'presentation_id': {'uuid': 'sermon'}, 'index': 4, 'estimated': True}},
             'presentation_mode': 'live', 'position_estimated': True}
    page.route('**/active-presentation', lambda route: route.fulfill(json=state))
    page.route('**/thumbnail?*', lambda route: route.fulfill(body=image_bytes(), content_type='image/png'))
    page.goto(safe_web_base_url+'/index.html')
    expect(page.locator('#statusText')).to_have_text('Slide 5* of 6')
    expect(page.locator('.slide-item.current.estimated')).to_have_count(1)
    state['slide_index']['presentation_index'].pop('estimated')
    state['position_estimated'] = False
    page.evaluate('fetchStatus()')
    expect(page.locator('#statusText')).to_have_text('Slide 5 of 6')
    expect(page.locator('.slide-item.current.estimated')).to_have_count(0)


@pytest.mark.browser
def test_status_refresh_keeps_images_and_their_refresh_deadline(page, safe_web_base_url):
    page.route('**/active-presentation', lambda route: route.fulfill(json=payload()))
    page.route('**/thumbnail?*', lambda route: route.fulfill(body=image_bytes(), content_type='image/png'))
    page.goto(safe_web_base_url+'/index.html')
    page.wait_for_function("document.querySelector('.slide-thumb')?.naturalWidth === 220")
    result = page.evaluate("""async () => {
        const image = document.querySelector('.slide-thumb');
        const timer = thumbPollTimers['sermon_0'];
        for (let i = 0; i < 3; i++) await fetchStatus();
        return {sameImage: image === document.querySelector('.slide-thumb'),
                sameDeadline: timer === thumbPollTimers['sermon_0']};
    }""")
    assert result == {'sameImage': True, 'sameDeadline': True}


@pytest.mark.browser
def test_long_thumbnail_retry_survives_status_refreshes(page, safe_web_base_url):
    attempts = []
    def thumbnail(route):
        attempts.append(1)
        route.fulfill(body=(b'x' * 200 if len(attempts) < 4 else image_bytes()), content_type='image/png')
    page.route('**/active-presentation', lambda route: route.fulfill(json=payload()))
    page.route('**/thumbnail?*', thumbnail)
    page.goto(safe_web_base_url+'/index.html')
    page.wait_for_function("document.querySelector('.slide-thumb')?.naturalWidth === 220", timeout=15000)
    assert len(attempts) >= 4


@pytest.mark.browser
def test_concurrent_thumbnail_users_share_one_decoded_image(page, safe_web_base_url):
    page.route('**/active-presentation', lambda route: route.fulfill(json=payload()))
    page.route('**/thumbnail?*', lambda route: route.fulfill(body=image_bytes(), content_type='image/png'))
    page.goto(safe_web_base_url+'/index.html')
    page.wait_for_function("document.querySelector('.slide-thumb')?.naturalWidth === 220")
    assert page.evaluate("""async () => {
        const results = await Promise.all(Array.from({length: 5}, () =>
            loadThumbnail('sermon', 0, {force: true})));
        const image = new Image();
        image.src = results[0].url;
        await image.decode();
        return results.every(result => result.url === results[0].url) && image.naturalWidth === 220;
    }""")


@pytest.mark.browser
def test_arrangement_switch_refreshes_images_for_the_same_song(page, safe_web_base_url):
    state = payload()
    state['presentation']['arrangement_version'] = 'master'
    requests = []
    def thumbnail(route):
        requests.append(route.request.url)
        route.fulfill(body=image_bytes(), content_type='image/png')
    page.route('**/active-presentation', lambda route: route.fulfill(json=state))
    page.route('**/thumbnail?*', thumbnail)
    page.goto(safe_web_base_url+'/index.html')
    page.wait_for_function("document.querySelector('.slide-thumb')?.naturalWidth === 220")
    count = len(requests)
    state['presentation']['arrangement_version'] = 'kids'
    page.evaluate('fetchStatus()')
    page.wait_for_function("document.querySelector('.slide-thumb')?.naturalWidth === 220")
    assert len(requests) > count


@pytest.mark.browser
def test_arranged_song_keeps_repeated_cues_and_uses_arrangement_index(page, safe_web_base_url):
    from production_hub.integrations.propresenter.service import ProPresenterService
    from production_hub.core.config.models import ProPresenterConfig
    from testing.tests.unit.test_presentation_arrangements import song
    state = ProPresenterService(ProPresenterConfig())._arranged_presentation(song())
    state['slide_index'] = {'presentation_index': {'presentation_id': {'uuid': 'song'}, 'index': 11}}
    page.route('**/active-presentation', lambda route: route.fulfill(json=state))
    page.route('**/thumbnail?*', lambda route: route.fulfill(body=image_bytes(), content_type='image/png'))
    with page.expect_request('**/thumbnail?uuid=song&index=12'):
        page.goto(safe_web_base_url+'/index.html')
    expect(page.locator('.slide-item')).to_have_count(12)  # disabled blank retained in indexing
    expect(page.locator('#statusText')).to_have_text('Slide 12 of 13')
    with page.expect_request('**/focus?index=12'):
        page.get_by_test_id('slide-item-12').click()
