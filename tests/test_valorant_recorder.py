"""Unit tests for Valorant-only OBS auto-recording scene setup and lifecycle."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import jarvis_recorder


class FakeOBSClient:
    def __init__(self, scenes=None, current_scene="Desktop", items=None, recording=False):
        self.scenes = list(scenes or [current_scene])
        self.current_scene = current_scene
        self.items = dict(items or {})
        self.recording = recording
        self.created_inputs = []
        self.updated_inputs = []
        self.calls = []

    def get_version(self):
        return SimpleNamespace(obs_version="31.0.0")

    def get_current_program_scene(self):
        return SimpleNamespace(current_program_scene_name=self.current_scene)

    def get_scene_list(self):
        return SimpleNamespace(scenes=[{"sceneName": s} for s in self.scenes])

    def create_scene(self, name):
        self.scenes.append(name)
        self.items.setdefault(name, [])
        self.calls.append(("create_scene", name))

    def get_scene_item_list(self, scene_name):
        return SimpleNamespace(scene_items=[{"sourceName": n} for n in self.items.get(scene_name, [])])

    def create_input(self, sceneName, inputName, inputKind, inputSettings, sceneItemEnabled=True):
        self.created_inputs.append((sceneName, inputName, inputKind, inputSettings, sceneItemEnabled))
        self.items.setdefault(sceneName, []).append(inputName)
        self.calls.append(("create_input", inputKind))

    def set_input_settings(self, name, settings, overlay=True):
        self.updated_inputs.append((name, settings, overlay))
        self.calls.append(("set_input_settings", name))

    def set_current_program_scene(self, name):
        self.current_scene = name
        self.calls.append(("set_scene", name))

    def get_record_status(self):
        return SimpleNamespace(output_active=self.recording)

    def start_record(self):
        self.recording = True
        self.calls.append(("start_record", self.current_scene))

    def stop_record(self):
        self.recording = False
        self.calls.append(("stop_record", self.current_scene))
        return SimpleNamespace(output_path="C:/Videos/valorant_match.mkv")


def test_ensure_valorant_only_scene_uses_game_capture_not_monitor():
    cl = FakeOBSClient(current_scene="Display Scene")
    info = jarvis_recorder.ensure_valorant_only_scene(cl, scene_name="Jarvis Valorant Only")

    assert info["ok"] is True
    assert info["previous_scene"] == "Display Scene"
    assert cl.current_scene == "Jarvis Valorant Only"
    assert len(cl.created_inputs) == 1
    scene_name, src_name, kind, settings, enabled = cl.created_inputs[0]
    assert scene_name == "Jarvis Valorant Only"
    assert kind == "game_capture"
    assert "VALORANT-Win64-Shipping.exe" in settings["window"]
    assert settings["capture_mode"] == "window"
    assert settings["anti_cheat_hook"] is True
    assert enabled is True

    # Calling again updates settings instead of creating duplicate inputs
    jarvis_recorder.ensure_valorant_only_scene(cl, scene_name="Jarvis Valorant Only")
    assert len(cl.created_inputs) == 1
    assert len(cl.updated_inputs) == 1


def test_start_and_stop_valorant_only_recording_restores_scene():
    cl = FakeOBSClient(current_scene="Desktop")
    with (
        patch.object(jarvis_recorder, "_obs_client", return_value=cl),
        patch.object(jarvis_recorder, "_ensure_obs_running", return_value=True),
    ):
        started = jarvis_recorder.start_recording(valorant_only=True)
        assert started["ok"] is True
        assert started["recording"] is True
        assert started["valorant_only"] is True
        assert cl.current_scene == jarvis_recorder.DEFAULT_VALORANT_SCENE
        # Ensure scene switch happened BEFORE start_record
        set_idx = next(i for i, c in enumerate(cl.calls) if c == ("set_scene", jarvis_recorder.DEFAULT_VALORANT_SCENE))
        rec_idx = next(i for i, c in enumerate(cl.calls) if c[0] == "start_record")
        assert set_idx < rec_idx

        stopped = jarvis_recorder.stop_recording(restore_scene=True)
        assert stopped["ok"] is True
        assert stopped["output_path"] == "C:/Videos/valorant_match.mkv"
        assert cl.current_scene == "Desktop"
        assert jarvis_recorder._STATE["valorant_only_active"] is False
