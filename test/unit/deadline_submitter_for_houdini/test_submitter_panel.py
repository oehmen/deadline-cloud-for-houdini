# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest


class _DummyQWidget:
    pass


def _load_submitter_panel_module(monkeypatch):
    qt_widgets = sys.modules.get("qtpy.QtWidgets")
    if qt_widgets is not None:
        monkeypatch.setattr(qt_widgets, "QWidget", _DummyQWidget, raising=False)
    panel_file = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "deadline"
        / "houdini_submitter"
        / "panel"
        / "submitter_panel.py"
    )
    spec = importlib.util.spec_from_file_location("_test_submitter_panel", panel_file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeLineEdit:
    def __init__(self, text: str) -> None:
        self._text = text

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:
        self._text = text


class _ExpressionAwareParm:
    """Mimics Houdini's hou.Parm behavior when an expression keyframe is present."""

    def __init__(self, initial_eval: float, expression: str | None = None, locked: bool = False):
        self._value = initial_eval
        self._expression = expression
        self._locked = locked
        self.events: list[str] = []

    def eval(self) -> float:
        return self._value

    def deleteAllKeyframes(self) -> None:
        self.events.append("deleteAllKeyframes")
        if self._locked:
            raise RuntimeError("Parameter is locked")
        self._expression = None

    def set(self, value: float) -> None:
        self.events.append(f"set({value})")
        if self._locked:
            raise RuntimeError("Parameter is locked")
        # Mirrors hou.Parm.set(): silently leaves active expression keyframes intact.
        if self._expression is None:
            self._value = value


def _make_panel_stub(module, parms: dict[str, _ExpressionAwareParm], texts: tuple[str, str, str]):
    panel = object.__new__(module.SubmitterPanel)
    node = Mock()
    node.parm.side_effect = parms.__getitem__
    panel._current_node = Mock(return_value=node)
    panel.frame_start_edit = _FakeLineEdit(texts[0])
    panel.frame_end_edit = _FakeLineEdit(texts[1])
    panel.frame_inc_edit = _FakeLineEdit(texts[2])
    return panel, node


def test_on_frame_value_changed_clears_expression_keyframes_before_set(monkeypatch):
    module = _load_submitter_panel_module(monkeypatch)
    monkeypatch.setattr(module, "_is_hou_node_alive", lambda _node: True)
    f1 = _ExpressionAwareParm(4381.0, expression="$FSTART")
    f2 = _ExpressionAwareParm(6610.0, expression="$FEND")
    f3 = _ExpressionAwareParm(1.0, expression=None)
    panel, _ = _make_panel_stub(module, {"f1": f1, "f2": f2, "f3": f3}, ("5520", "5522", "1"))

    panel._on_frame_value_changed("f1")
    panel._on_frame_value_changed("f2")

    assert f1.events == ["deleteAllKeyframes", "set(5520.0)"]
    assert f2.events == ["deleteAllKeyframes", "set(5522.0)"]
    assert f1.eval() == 5520.0
    assert f2.eval() == 5522.0
    assert panel.frame_start_edit.text() == "5520"
    assert panel.frame_end_edit.text() == "5522"


@pytest.mark.parametrize("bad_text", ["abc", "", "$FSTART"])
def test_on_frame_value_changed_non_numeric_input_preserves_expression(monkeypatch, bad_text):
    module = _load_submitter_panel_module(monkeypatch)
    monkeypatch.setattr(module, "_is_hou_node_alive", lambda _node: True)
    f1 = _ExpressionAwareParm(4381.0, expression="$FSTART")
    panel, _ = _make_panel_stub(module, {"f1": f1}, (bad_text, "6610", "1"))

    panel._on_frame_value_changed("f1")

    assert f1.events == []
    assert f1.eval() == 4381.0
    assert panel.frame_start_edit.text() == "4381"


def test_on_frame_value_changed_resyncs_edit_when_parm_is_locked(monkeypatch):
    module = _load_submitter_panel_module(monkeypatch)
    monkeypatch.setattr(module, "_is_hou_node_alive", lambda _node: True)
    f1 = _ExpressionAwareParm(4381.0, expression="$FSTART", locked=True)
    panel, _ = _make_panel_stub(module, {"f1": f1}, ("5520", "6610", "1"))

    panel._on_frame_value_changed("f1")

    assert f1.eval() == 4381.0
    assert panel.frame_start_edit.text() == "4381"


@pytest.mark.parametrize("unchanged_text", ["4381", "4381.0"])
def test_on_frame_value_changed_unchanged_value_preserves_expression(monkeypatch, unchanged_text):
    module = _load_submitter_panel_module(monkeypatch)
    monkeypatch.setattr(module, "_is_hou_node_alive", lambda _node: True)
    f1 = _ExpressionAwareParm(4381.0, expression="$FSTART")
    panel, _ = _make_panel_stub(module, {"f1": f1}, (unchanged_text, "6610", "1"))

    panel._on_frame_value_changed("f1")

    assert f1.events == []
    assert f1.eval() == 4381.0
    assert panel.frame_start_edit.text() == "4381"
