# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

from contextlib import nullcontext
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deadline.client.job_bundle.submission import AssetReferences
from deadline.houdini_submitter.python.deadline_cloud_for_houdini import _husk_preview, submitter


@pytest.fixture
def watched_preview(monkeypatch, tmp_path):
    """Track a render ROP and an unrelated node that Solaris can reference."""
    root, rop, other = Mock(), Mock(), Mock()
    root.allSubChildren.return_value = (rop, other)
    rop.sessionId.return_value = 1
    parm = Mock()
    parm.name.return_value = "separate_steps"
    parm.rawValue.return_value = "0"
    parm.keyframes.return_value = ()
    rop.parms.return_value = [parm]

    hip = Mock()
    hip.path.return_value = "/project/scene.hip"
    context_callbacks = []

    def set_context_option(name, _value):
        for callback in tuple(context_callbacks):
            callback(name)

    fake_hou = SimpleNamespace(
        node=Mock(return_value=root),
        OpNode=Mock,
        hipFile=hip,
        addContextOptionChangeCallback=context_callbacks.append,
        removeContextOptionChangeCallback=context_callbacks.remove,
        setContextOption=set_context_option,
        contextOptionChangeCallbacks=lambda: tuple(context_callbacks),
        nodeEventType=Mock(),
        getenv=Mock(return_value="/project"),
        time=Mock(return_value=1.0),
        fps=Mock(return_value=24.0),
        playbar=SimpleNamespace(frameRange=lambda: (1, 100)),
        takes=SimpleNamespace(currentTake=lambda: SimpleNamespace(name=lambda: "main")),
        Error=RuntimeError,
    )
    monkeypatch.setattr(_husk_preview, "hou", fake_hou)

    file = tmp_path / "__render__.usd"
    file.write_bytes(b"render USD")
    exports = {("beauty", "/stage/render", (1, 3, 2)): file.as_posix()}
    stale = Mock()
    preview = _husk_preview.HuskExportPreview(stale)
    preview.watch(rop, exports)
    yield preview, exports, rop, other, parm, file, stale
    preview.clear()


def test_unchanged_preview_is_consumed_once_after_settings_write(watched_preview):
    preview, exports, rop, other, _parm, _file, stale = watched_preview
    events, callback = rop.addEventCallback.call_args.args
    event = _husk_preview.hou.nodeEventType.ParmTupleChanged

    preview.persist_settings(rop, lambda: callback(node=rop, event_type=event))

    assert preview.take_exports(rop) == exports
    assert preview.take_exports(rop) == {}
    other.removeEventCallback.assert_called_once_with(events, callback)
    _husk_preview.hou.hipFile.removeEventCallback.assert_called_once()
    stale.assert_not_called()


@pytest.mark.parametrize("change", ["scene_edit", "settings", "frame", "job", "file", "node"])
def test_preview_rejects_stale_exports(change, watched_preview):
    preview, _exports, rop, other, parm, file, stale = watched_preview
    if change == "scene_edit":
        _, callback = other.addEventCallback.call_args.args
        callback(node=other, event_type=_husk_preview.hou.nodeEventType.ParmTupleChanged)
    elif change == "settings":
        preview.persist_settings(rop, lambda: setattr(parm.rawValue, "return_value", "1"))
    elif change == "frame":
        _husk_preview.hou.time.return_value = 2.0
    elif change == "job":
        _husk_preview.hou.getenv.side_effect = lambda name: (
            "/new_project" if name == "JOB" else "/project"
        )
    elif change == "file":
        file.unlink()
    else:
        rop.sessionId.return_value = 2

    assert preview.take_exports(rop) == {}
    stale.assert_called_once()


def test_global_solaris_context_edit_rejects_preview_and_removes_callback(watched_preview):
    preview, _exports, rop, _other, _parm, _file, stale = watched_preview

    _husk_preview.hou.setContextOption("render_variant", "final")

    assert preview.take_exports(rop) == {}
    stale.assert_called_once()
    assert _husk_preview.hou.contextOptionChangeCallbacks() == ()


def test_take_exports_survives_callbacks_houdini_no_longer_has(watched_preview):
    """Houdini raises when a callback is not registered. That must not abort the bundle build."""
    preview, exports, rop, other, _parm, _file, stale = watched_preview
    hou = _husk_preview.hou
    hou.removeContextOptionChangeCallback = Mock(side_effect=hou.Error("not registered"))
    hou.hipFile.removeEventCallback.side_effect = hou.Error("not registered")

    assert preview.take_exports(rop) == exports

    hou.removeContextOptionChangeCallback.assert_called_once()
    other.removeEventCallback.assert_called_once()
    stale.assert_not_called()


def test_watch_without_a_callback_api_keeps_no_preview_and_no_callbacks(watched_preview):
    """An older Houdini may lack an API. The scan must still finish, without reuse."""
    preview, exports, rop, other, _parm, _file, stale = watched_preview
    del _husk_preview.hou.addContextOptionChangeCallback

    preview.watch(rop, exports)

    assert preview.take_exports(rop) == {}
    stale.assert_not_called()
    # Once when watch() cleared the earlier preview, once when it gave up.
    assert other.removeEventCallback.call_count == 2
    assert _husk_preview.hou.hipFile.removeEventCallback.call_count == 2


def test_scan_uses_exported_inputs_and_reports_usd_and_ocio_warnings(monkeypatch, tmp_path):
    step = {"name": "beauty", "rop": "/stage/render", "start": 2, "end": 8, "step": 3}
    rop = Mock()
    usd = tmp_path / "__render__.usd"
    texture = tmp_path / "texture.exr"
    ocio = tmp_path / "config.ocio"
    lut_dir = tmp_path / "luts"
    lut_dir.mkdir()
    (tmp_path / "sub").mkdir()
    for path in (usd, texture, ocio):
        path.touch()
    # The export reports a path that is not in normal form, as Houdini does with forward slashes
    # on Windows. The USD dependency scan returns the root layer in normal form.
    exported = (tmp_path / "sub" / ".." / "__render__.usd").as_posix()
    step_plan = Mock(return_value=[step])
    export = Mock(return_value=(exported, {}))
    dependencies = Mock(
        return_value=({str(texture), os.path.normpath(exported)}, set(), ["missing.usd"])
    )
    ocio_config = SimpleNamespace(getSearchPaths=lambda: ["luts", "missing-luts"])
    fake_ocio = SimpleNamespace(Config=SimpleNamespace(CreateFromFile=lambda _path: ocio_config))
    monkeypatch.setitem(sys.modules, "PyOpenColorIO", fake_ocio)
    monkeypatch.setattr(submitter, "_get_steps", step_plan)
    monkeypatch.setattr(submitter, "_export_husk_step", export)
    monkeypatch.setattr(submitter, "_get_usd_asset_references", dependencies)
    monkeypatch.setattr(
        submitter, "_get_scene_asset_references", Mock(return_value=AssetReferences())
    )
    monkeypatch.setattr(submitter, "session_ocio_config", lambda: str(ocio))
    monkeypatch.setattr(
        submitter.hou, "undos", SimpleNamespace(disabler=nullcontext), raising=False
    )

    refs, warnings, exports = submitter._scan_husk_dependencies(rop, True)

    step_plan.assert_called_once_with(rop, True)
    export.assert_called_once_with(step)
    dependencies.assert_called_once_with({exported}, include_outputs=False)
    # The root USD is listed once, in normal form.
    assert refs.input_filenames == {os.path.normpath(exported), str(texture), str(ocio)}
    assert refs.input_directories == {str(lut_dir)}
    assert "missing.usd" in warnings[0]
    assert "missing-luts" in warnings[1]
    # The reuse key keeps the path exactly as exported.
    assert exports == {("beauty", "/stage/render", (2, 8, 3)): exported}
