"""The virtual stage: its camera, optics, calibration and scene model.

Hardware-free. Tests that need the congregants' cut-outs (git-ignored, on the
production Mac only) skip elsewhere.
"""
from __future__ import annotations

import asyncio
import json
import math

import numpy as np
import pytest

from testing.tools.virtual_stage.aw_camera import VirtualAwCamera
from testing.tools.virtual_stage.optics import AUDIENCE, PTZ, CameraTruth, View
from testing.tools.virtual_stage.paths import PEOPLE_DIR


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_aw_camera_answers_in_the_real_reply_formats():
    camera = VirtualAwCamera((43713, 33946, 2238), clock=Clock())
    assert camera.handle("#APC") == "aPCAAC1849A"
    assert camera.handle("#GZ") == "gz8BE"
    assert camera.handle("#PTS7050") == "pTS7050"
    assert camera.handle("#Z30") == "zS30"
    assert camera.handle("#O") == "p1"


def test_aw_camera_speeds_latch_act_after_the_command_delay_and_turn_right():
    clock = Clock()
    camera = VirtualAwCamera((43713, 33946, 2238), CameraTruth(), clock=clock)
    camera.handle("#PTS7050")          # above 50: pan coordinate falls, view turns right
    clock.now += 0.1                   # before the 0.15 s command delay
    camera.step()
    assert camera.pose()[0] == pytest.approx(43713, abs=0.5)
    clock.now += 1.0
    camera.step()
    moved = 43713 - camera.pose()[0]
    assert moved > 100                 # still moving: speeds latch until the next command
    clock.now += 1.0
    camera.step()
    assert 43713 - camera.pose()[0] > 2 * moved * 0.9
    camera.handle("#PTS5050")
    clock.now += 1.0
    camera.step()
    stopped = camera.pose()[0]
    clock.now += 1.0
    camera.step()
    assert camera.pose()[0] == pytest.approx(stopped, abs=0.5)


def test_production_panasonic_service_drives_the_virtual_camera_over_http():
    from production_hub.core.config.models import PanasonicConfig
    from production_hub.integrations.panasonic_awp.service import PanasonicAwpService
    from testing.tools.virtual_stage.aw_camera import AwHttpServer

    camera = VirtualAwCamera((43713, 33946, 3000))
    server = AwHttpServer(camera, port=0)
    server.start()
    try:
        port = server.server.server_address[1]
        service = PanasonicAwpService(PanasonicConfig(camera_ip=f"127.0.0.1:{port}"))
        assert asyncio.run(service.query_pan_tilt_position()) == (43713, 33946)
        assert asyncio.run(service.query_zoom_position()) == 3000
        assert asyncio.run(service.pan_tilt(60, 50))
        assert camera.commands[-1]["cmd"] == "#PTS6050"
    finally:
        server.stop()


def test_projection_and_rays_agree_and_a_pose_centres_its_point():
    view = View((0.3, 2.5, 10.7), yaw=4.0, pitch=9.0, hfov=30.0)
    for u, v in ((0.5, 0.5), (0.1, 0.8), (0.9, 0.2)):
        point = np.asarray(view.position) + view.ray(u, v) * 7.0
        assert view.project(point)[0][:2] == pytest.approx([u, v], abs=1e-6)
    target = (1.2, 1.4, -1.8)
    pan, tilt, zoom = PTZ.pose_for_point(target, 3000)
    assert PTZ.view(pan, tilt, zoom).project(target)[0][:2] == pytest.approx([0.5, 0.5], abs=0.003)


def test_the_tilt_frame_is_the_true_16_by_9_one():
    view = PTZ.view(43660, 33148, 2238)
    ratio = math.tan(math.radians(view.vfov) / 2) / math.tan(math.radians(view.hfov) / 2)
    assert ratio == pytest.approx(9 / 16)


def test_generated_calibration_loads_through_the_app_and_maps_the_stage(tmp_path):
    from testing.tools.virtual_stage.calibration import copy_placeholder_images, load_geometry, write_calibration
    from production_hub.tracking.ptz_geometry import PtzMotorPose

    full = write_calibration(tmp_path)
    copy_placeholder_images(full)
    geometry = load_geometry(tmp_path)
    assert len(geometry.anchors) == 11
    # The PTZ frame centre at the reference pose lands where the Audience camera sees that stage point.
    view = PTZ.view(43713, 33946, 2238)
    hit = np.asarray(view.position) + view.ray(0.5, 0.5) * 12.0
    expected = AUDIENCE.view().project(hit)[0][:2]
    corners = geometry.reference_polygon_for_pose(PtzMotorPose(43713, 33946, 2238))
    centre = np.mean(np.asarray(corners), axis=0)
    assert centre == pytest.approx(expected, abs=0.05)


def test_recreated_people_are_placed_where_their_feet_are():
    from testing.tools.virtual_stage.recreate import BOX_BOTTOM_TO_FEET, BOX_TOP_TO_HEAD, place
    from testing.tools.virtual_stage.venue import DECK

    view = AUDIENCE.view()
    for x, z, floor in ((1.8, -2.2, DECK), (-0.5, 1.9, 0.0)):
        feet = view.project([x, floor, z])[0]
        head = view.project([x, floor + 1.7, z])[0]
        top, bottom = head[1] - BOX_TOP_TO_HEAD, feet[1] - BOX_BOTTOM_TO_FEET
        box = (feet[0] - 0.02, top, 0.04, bottom - top)
        placed = place(box, 1.7, seated_ok=False)
        assert placed is not None
        assert math.dist(placed[:2], (x, z)) < 0.2


needs_cast = pytest.mark.skipif(not (PEOPLE_DIR / "index.json").is_file(),
                                reason="cut-outs live only on the production Mac")


@needs_cast
def test_a_recorded_path_hides_walks_and_seats_people():
    from testing.tools.virtual_stage.world import Scene

    scene = Scene({"duration": 10, "people": [{"id": "a", "actor": "gray_jacket", "path": [
        [0, 0.0, -1.5, "stand"], [2, 1.0, -1.5, "walk"], [4, 1.0, -1.5, "stand"],
        [5, 1.0, -1.5, "hidden"], [7, 1.0, -1.5, "hidden"], [8, -2.0, 3.74, "seated"], [10, -2.0, 3.74, "seated"]]}]})
    assert scene.at(1.0)[0].mode == "walk"
    assert scene.at(6.0)[0].visible is False
    seated = scene.at(9.0)[0]
    assert seated.mode == "seated" and seated.crop < 1.0


@needs_cast
def test_the_pulpit_hides_a_speakers_hips_from_the_audience_camera():
    from testing.tools.virtual_stage.cast import load_cast
    from testing.tools.virtual_stage.world import Scene, truth

    scene = Scene({"duration": 1, "people": [{"id": "s", "actor": "gray_jacket", "at": [0.0, -1.95], "script": []}]})
    seen = truth(scene.at(0)[0], AUDIENCE.view(), load_cast())
    assert seen["head"][2] is True
    assert seen["hips"][2] is False
    assert seen["visible_fraction"] < 0.8


def test_recreation_labels_name_known_people_and_targets():
    from testing.tools.virtual_stage.paths import SCENES_DIR

    labels = json.loads((SCENES_DIR / "live_20261025_labels.json").read_text())
    for test in ("P", "Q", "R"):
        entry = labels[test]
        assert entry["target"] in {"gray_jacket", "shawl"}
        assert {value.split("/")[0] for value in entry["segments"].values()} <= {"gray_jacket", "shawl"}


def test_fast_mode_analyses_carry_the_frame_capture_time_as_live():
    from production_hub.video.models import VideoSourceKey
    from testing.tools.virtual_stage.fast import UNSEEN_LATENCY, analysis_snapshot

    snapshot = analysis_snapshot(VideoSourceKey.PTZ, (), 500.0, 0.25, UNSEEN_LATENCY)
    # The app knows the frame is 0.15 s old; the first 0.10 s (camera, NDI) it cannot see.
    assert snapshot.last_analysis_monotonic == 500.0
    assert snapshot.frame_captured_monotonic == pytest.approx(500.0 - (0.25 - UNSEEN_LATENCY))
    assert analysis_snapshot(VideoSourceKey.PTZ, (), 500.0, 0.05, 0.10).frame_captured_monotonic == 500.0
