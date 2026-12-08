# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

from __future__ import annotations

from unittest.mock import MagicMock, Mock, patch

import pytest
from .mock_hou import hou_module as hou

from deadline.houdini_adaptor.HoudiniClient.houdini_handler import HoudiniHandler


@pytest.fixture(autouse=True)
def reset_hou_mocks():
    for each in [d for d in dir(hou) if not d.startswith("__")]:
        attr = getattr(hou, each)
        if hasattr(attr, "reset_mock"):
            attr.reset_mock()
        else:
            del attr


class TestHoudiniHandler:
    def test_init(self) -> None:
        """ """
        # WHEN
        handler = HoudiniHandler()

        assert list(handler.action_dict.keys()) == [
            "scene_file",
            "render_node",
            "ignore_input_nodes",
            "wedge_node",
            "wedgenum",
            "start_render",
        ]
        assert handler.render_kwargs["ignore_input_nodes"]
        assert not handler.node

    def test_start_render_fail_no_node_set(self) -> None:
        handler = HoudiniHandler()
        handler.render_kwargs["frame"] = 1

        hou.node.type().nameWithCategory.return_value = "Driver/other"
        hou.renderMethod.RopByRop = None

        with pytest.raises(TypeError):
            handler.start_render({})

    def test_start_render(self) -> None:
        handler = HoudiniHandler()
        handler.render_kwargs["frame"] = 1
        handler.node = hou.node
        hou.node.type().nameWithCategory.return_value = "Driver/other"
        hou.renderMethod.RopByRop = None
        handler.start_render({"frame_range": {"start": 1, "end": 5, "step": 2}})
        hou.node.render.assert_called_once_with(
            verbose=True, frame_range=(1, 5, 2), ignore_inputs=True, method=None
        )

    def test_set_ignore_input_nodes(self) -> None:
        handler = HoudiniHandler()
        assert handler.render_kwargs["ignore_input_nodes"]
        data = {"ignore_input_nodes": False}
        handler.set_ignore_input_nodes(data)
        assert not handler.render_kwargs["ignore_input_nodes"]

    def test_set_render_node(self) -> None:
        handler = HoudiniHandler()
        hou.node.type().nameWithCategory.return_value = "test"
        data = {"render_node": "test"}
        assert not handler.node
        hou.node.return_value = "test"
        handler.set_render_node(data)
        assert handler.node
        assert handler.node == "test"

    def test_set_scene_file_not_found(self, capfd) -> None:
        handler = HoudiniHandler()
        data = {"scene_file": "/not/a/real/scene.hip"}
        with pytest.raises(FileNotFoundError):
            # test file not found
            handler.set_scene_file(data)

    @patch("deadline.houdini_adaptor.HoudiniClient.houdini_handler.HoudiniHandler._path_map_envs")
    def test_set_scene_file_loads(self, patch_pathmap, capfd) -> None:
        handler = HoudiniHandler()
        data = {"scene_file": "/not/a/real/scene.hip"}
        with patch(
            "deadline.houdini_adaptor.HoudiniClient.houdini_handler.os.path.isfile",
        ) as mock_isfile:
            mock_isfile.return_value = True
            # test file loads
            handler.set_scene_file(data)
            hou.hipFile.load.assert_called_once()

    @patch("deadline.houdini_adaptor.HoudiniClient.houdini_handler.HoudiniHandler._path_map_envs")
    def test_set_scene_file_raise_exception(self, patch_pathmap, capfd) -> None:
        handler = HoudiniHandler()
        data = {"scene_file": "/not/a/real/scene.hip"}
        with patch(
            "deadline.houdini_adaptor.HoudiniClient.houdini_handler.os.path.isfile"
        ) as mock_isfile:
            mock_isfile.return_value = True
            hou.LoadWarning = Exception  # type: ignore
            hou.hipFile.load.side_effect = Exception("test")
            # test exception fired
            handler.set_scene_file(data)
            out, _ = capfd.readouterr()
            assert out[-5:] == "test\n"

    # test case for code coverage this tests
    # code that will be removed to the common node library
    @pytest.mark.parametrize("driver_node", ["Driver/other", "NotDriver", "Driver"])
    def test_set_node_settings_driver_unrecognized_no_change(self, capfd, driver_node):
        handler = HoudiniHandler()
        hou.node.type().nameWithCategory.return_value = driver_node
        parm_mock = Mock(name="testparm")
        hou.node.parm = parm_mock

        handler.set_node_settings(hou.node)

        assert parm_mock().eval.call_count == 0
        assert parm_mock().set.call_count == 0

    @pytest.mark.parametrize("low_verbosity", [0, 1])
    def test_set_node_settings_driver_ifd_low_setting_increased_to_2(self, capfd, low_verbosity):
        handler = HoudiniHandler()

        hou.node.type().nameWithCategory.return_value = "Driver/ifd"
        alfred_parm_mock = Mock(name="alfredparm")
        verbosity_parm_mock = Mock(name="verbosityparm")
        verbosity_parm_mock.eval.side_effect = [low_verbosity, low_verbosity, 2, 2, 2]
        parm_func_mock = Mock(side_effect=[alfred_parm_mock, verbosity_parm_mock])
        hou.node.parm = parm_func_mock

        handler.set_node_settings(hou.node)

        assert parm_func_mock.call_count == 2
        alfred_parm_mock.set.assert_called_once_with(1)
        verbosity_parm_mock.set.assert_called_once_with(2)
        out, _ = capfd.readouterr()
        assert (
            "Enabled Alfred style progress\nIncreased verbosity to 2 to include basic logging\nLogging verbosity is set to 2\n"
            in out
        )

    @pytest.mark.parametrize("high_verbosity", [2, 3, 4, 5])
    def test_set_node_settings_driver_ifd_high_verbosity_no_change(self, capfd, high_verbosity):
        handler = HoudiniHandler()

        hou.node.type().nameWithCategory.return_value = "Driver/ifd"
        alfred_parm_mock = Mock(name="alfredparm")
        verbosity_parm_mock = Mock(name="verbosityparm")
        verbosity_parm_mock.eval.return_value = high_verbosity
        parm_func_mock = Mock(side_effect=[alfred_parm_mock, verbosity_parm_mock])
        hou.node.parm = parm_func_mock

        handler.set_node_settings(hou.node)

        assert parm_func_mock.call_count == 2
        alfred_parm_mock.set.assert_called_once_with(1)
        verbosity_parm_mock.set.assert_not_called()
        out, _ = capfd.readouterr()
        assert (
            f"Enabled Alfred style progress\nLogging verbosity is set to {high_verbosity}\n" in out
        )

    def test_set_node_settings_driver_ifd_keyed_parameter_correct_log_messages(self, capfd):
        handler = HoudiniHandler()

        hou.node.type().nameWithCategory.return_value = "Driver/ifd"
        alfred_parm_mock = Mock(name="alfredparm")
        verbosity_parm_mock = Mock(name="verbosityparm")
        verbosity_parm_mock.eval.return_value = 0
        parm_func_mock = Mock(side_effect=[alfred_parm_mock, verbosity_parm_mock])
        hou.node.parm = parm_func_mock

        handler.set_node_settings(hou.node)

        assert parm_func_mock.call_count == 2
        alfred_parm_mock.set.assert_called_once_with(1)
        verbosity_parm_mock.set.assert_called_once_with(2)
        out, _ = capfd.readouterr()
        assert "include basic logging" not in out
        assert "Enabled Alfred style progress\nLogging verbosity is set to 0\n" in out

    def test_set_node_settings_driver_usdrender_none_increased_to_3(self, capfd):
        handler = HoudiniHandler()

        hou.node.type().nameWithCategory.return_value = "Driver/usdrender"
        alfred_parm_mock = Mock(name="alfredparm")
        verbosity_parm_mock = Mock(name="verbosityparm")
        verbosity_parm_mock.eval.side_effect = ["", "", "3", "3", "3"]
        parm_func_mock = Mock(side_effect=[alfred_parm_mock, verbosity_parm_mock])
        hou.node.parm = parm_func_mock

        handler.set_node_settings(hou.node)

        assert parm_func_mock.call_count == 2
        alfred_parm_mock.set.assert_called_once_with(1)
        verbosity_parm_mock.set.assert_called_once_with("3")
        out, _ = capfd.readouterr()
        assert (
            "Enabled Alfred style progress\nIncreased verbosity to '3' to include basic logging\nLogging verbosity is set to '3'\n"
            in out
        )

    @pytest.mark.parametrize("verbosity", ["3", "9", "9p", "9P"])
    def test_set_node_settings_driver_usdrender_high_verbosity_not_changed(self, capfd, verbosity):
        handler = HoudiniHandler()

        hou.node.type().nameWithCategory.return_value = "Driver/usdrender"
        alfred_parm_mock = Mock(name="alfredparm")
        verbosity_parm_mock = Mock(name="verbosityparm")
        verbosity_parm_mock.eval.return_value = verbosity
        parm_func_mock = Mock(side_effect=[alfred_parm_mock, verbosity_parm_mock])
        hou.node.parm = parm_func_mock

        handler.set_node_settings(hou.node)

        assert parm_func_mock.call_count == 2
        alfred_parm_mock.set.assert_called_once_with(1)
        verbosity_parm_mock.set.assert_not_called()
        out, _ = capfd.readouterr()
        assert f"Enabled Alfred style progress\nLogging verbosity is set to '{verbosity}'\n" in out

    def test_set_node_settings_driver_usdrender_keyed_parameter_correct_log_messages(self, capfd):
        handler = HoudiniHandler()

        hou.node.type().nameWithCategory.return_value = "Driver/usdrender"
        alfred_parm_mock = Mock(name="alfredparm")
        verbosity_parm_mock = Mock(name="verbosityparm")
        verbosity_parm_mock.eval.return_value = ""
        parm_func_mock = Mock(side_effect=[alfred_parm_mock, verbosity_parm_mock])
        hou.node.parm = parm_func_mock

        handler.set_node_settings(hou.node)

        assert parm_func_mock.call_count == 2
        alfred_parm_mock.set.assert_called_with(1)
        verbosity_parm_mock.set.assert_called_with("3")
        out, _ = capfd.readouterr()
        assert "include basic logging" not in out
        assert "Enabled Alfred style progress\nLogging verbosity is set to ''\n" in out

    @pytest.mark.parametrize("driver_node", ["Driver/ifd", "Driver/usdrender"])
    def test_do_not_set_node_settings_for_none_parm(self, capfd, driver_node):
        handler = HoudiniHandler()

        hou.node.type().nameWithCategory.return_value = driver_node
        parm_mock = Mock(name="both_parms", return_value=None)
        hou.node.parm = parm_mock

        handler.set_node_settings(hou.node)

        out, _ = capfd.readouterr()
        assert "Enabled Alfred style progress\n" not in out


class TestRemapLopFilePaths:
    """Tests for HoudiniHandler._remap_lop_file_paths (fix for issue #314)"""

    def _setup_lop_nodes(self, parms):
        """Helper to mock hou.node('/').recursiveGlob returning nodes with given parms."""
        mock_node = Mock()
        mock_node.parms.return_value = parms if isinstance(parms, list) else [parms]
        mock_root = MagicMock()
        mock_root.recursiveGlob.return_value = [mock_node]
        hou.node.return_value = mock_root
        return mock_node

    def _make_parm(self, name, string_type, unexpanded_string):
        """Helper to create a mock parm with template metadata."""
        parm = Mock(name=f"parm_{name}")
        parm.name.return_value = name
        parm.path.return_value = f"/stage/node/{name}"
        parm.unexpandedString.return_value = unexpanded_string
        template = Mock()
        template.type.return_value = hou.parmTemplateType.String
        template.stringType.return_value = string_type
        parm.parmTemplate.return_value = template
        # A parm on a node that isn't inside any HDA, so a refused set() is not retried.
        parm.getReferencedParm.return_value = parm
        parm.node.return_value.parent.return_value = None
        return parm

    @patch.dict("os.environ", {}, clear=True)
    def test_early_return_no_pathmap(self):
        """Does nothing when HOUDINI_PATHMAP is not set."""
        handler = HoudiniHandler()
        handler._remap_lop_file_paths()
        hou.node.assert_not_called()

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_remaps_file_reference_parm(self, capfd):
        """Remaps parms with stringType == FileReference (sublayer case)."""
        handler = HoudiniHandler()
        parm = self._make_parm("filepath1", hou.stringParmType.FileReference, "/src/asset.usd")
        self._setup_lop_nodes(parm)
        hou.hscript.return_value = ("/dest/asset.usd\n", "")

        handler._remap_lop_file_paths()

        parm.set.assert_called_once_with("/dest/asset.usd")
        out, _ = capfd.readouterr()
        assert "/src/asset.usd -> /dest/asset.usd" in out

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_remaps_filepath_named_parm_not_tagged_as_file_reference(self, capfd):
        """Remaps parms named 'filepath*' even if stringType is Regular (reference node case)."""
        handler = HoudiniHandler()
        parm = self._make_parm("filepath1", hou.stringParmType.Regular, "/src/model.usd")
        self._setup_lop_nodes(parm)
        hou.hscript.return_value = ("/dest/model.usd\n", "")

        handler._remap_lop_file_paths()

        parm.set.assert_called_once_with("/dest/model.usd")

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_skips_empty_parm_values(self):
        """Does not call hscript for empty parm values."""
        handler = HoudiniHandler()
        parm = self._make_parm("filepath1", hou.stringParmType.FileReference, "")
        self._setup_lop_nodes(parm)

        handler._remap_lop_file_paths()

        hou.hscript.assert_not_called()
        parm.set.assert_not_called()

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    @pytest.mark.parametrize("expression", ["$HIP/assets/mesh.usd", "`chs('path')`"])
    def test_skips_expression_parms(self, expression):
        """Does not remap parms starting with $ or backtick (expression-based paths)."""
        handler = HoudiniHandler()
        parm = self._make_parm("filepath1", hou.stringParmType.FileReference, expression)
        self._setup_lop_nodes(parm)

        handler._remap_lop_file_paths()

        hou.hscript.assert_not_called()
        parm.set.assert_not_called()

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_skips_non_string_parms(self):
        """Ignores non-String parm types (int, float, etc.)."""
        handler = HoudiniHandler()
        parm = Mock(name="int_parm")
        template = Mock()
        template.type.return_value = hou.parmTemplateType.Int
        parm.parmTemplate.return_value = template
        self._setup_lop_nodes(parm)

        handler._remap_lop_file_paths()

        hou.hscript.assert_not_called()

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_no_op_when_path_unchanged(self):
        """Does not call parm.set when pathmap returns the same path."""
        handler = HoudiniHandler()
        parm = self._make_parm("filepath1", hou.stringParmType.FileReference, "/other/path.usd")
        self._setup_lop_nodes(parm)
        hou.hscript.return_value = ("/other/path.usd\n", "")

        handler._remap_lop_file_paths()

        parm.set.assert_not_called()

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_handles_hscript_error(self, capfd):
        """Prints error and continues when hscript pathmap fails."""
        handler = HoudiniHandler()
        parm = self._make_parm("filepath1", hou.stringParmType.FileReference, "/src/bad.usd")
        self._setup_lop_nodes(parm)
        hou.hscript.return_value = ("", "pathmap: error\n")

        handler._remap_lop_file_paths()

        parm.set.assert_not_called()
        out, _ = capfd.readouterr()
        assert "Error remapping" in out

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_skips_keyframed_parm(self, capfd):
        """Skips parms whose unexpandedString raises hou.OperationFailed (keyframed)."""
        handler = HoudiniHandler()
        parm = self._make_parm("filepath1", hou.stringParmType.FileReference, "/src/asset.usd")
        parm.unexpandedString.side_effect = hou.OperationFailed("Cannot get unexpanded string")
        parm.evalAsString.return_value = "/src/asset.usd"
        self._setup_lop_nodes(parm)

        handler._remap_lop_file_paths()

        parm.set.assert_not_called()
        out, _ = capfd.readouterr()
        assert "Skipping LOP parm" in out
        assert "(keyframed)" in out
        assert "will not be path-mapped" in out

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_continues_after_keyframed_parm(self, capfd):
        """Loop continues to remap subsequent parms after one raises OperationFailed."""
        handler = HoudiniHandler()
        keyframed_parm = self._make_parm(
            "filepath1", hou.stringParmType.FileReference, "/src/anim.usd"
        )
        keyframed_parm.unexpandedString.side_effect = hou.OperationFailed(
            "Cannot get unexpanded string"
        )
        keyframed_parm.evalAsString.return_value = "/src/anim.usd"
        normal_parm = self._make_parm(
            "filepath2", hou.stringParmType.FileReference, "/src/asset.usd"
        )
        self._setup_lop_nodes([keyframed_parm, normal_parm])
        hou.hscript.return_value = ("/dest/asset.usd\n", "")

        handler._remap_lop_file_paths()

        keyframed_parm.set.assert_not_called()
        normal_parm.set.assert_called_once_with("/dest/asset.usd")
        out, _ = capfd.readouterr()
        assert "Skipping LOP parm" in out
        assert "(keyframed)" in out
        assert "/src/asset.usd -> /dest/asset.usd" in out

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_skips_locked_parm(self, capfd):
        """Skips parms whose set() raises hou.PermissionError (locked HDA)."""
        handler = HoudiniHandler()
        parm = self._make_parm("filepath1", hou.stringParmType.FileReference, "/src/asset.usd")
        parm.set.side_effect = hou.PermissionError("Permission denied: locked HDA")
        self._setup_lop_nodes(parm)
        hou.hscript.return_value = ("/dest/asset.usd\n", "")

        handler._remap_lop_file_paths()

        out, _ = capfd.readouterr()
        assert "Skipping LOP parm /stage/node/filepath1" in out

    @patch.dict("os.environ", {"HOUDINI_PATHMAP": '{"/src": "/dest"}'})
    def test_continues_after_locked_parm(self, capfd):
        """Loop continues to remap subsequent parms after one raises PermissionError."""
        handler = HoudiniHandler()
        locked_parm = self._make_parm(
            "filepath1", hou.stringParmType.FileReference, "/src/locked.usd"
        )
        locked_parm.set.side_effect = hou.PermissionError("Permission denied: locked HDA")
        normal_parm = self._make_parm(
            "filepath2", hou.stringParmType.FileReference, "/src/asset.usd"
        )
        self._setup_lop_nodes([locked_parm, normal_parm])
        hou.hscript.return_value = ("/dest/asset.usd\n", "")

        handler._remap_lop_file_paths()

        normal_parm.set.assert_called_once_with("/dest/asset.usd")
        out, _ = capfd.readouterr()
        assert "Skipping LOP parm /stage/node/filepath1" in out
        assert "/src/asset.usd -> /dest/asset.usd" in out


def _locked_hda_scene(*hda_names, rop_type="Lop/usd_rop", promoted=()):
    """Fake ROP inside locked HDAs ``/stage/<hda>/...``; records unlocks and parm sets.

    The ROP's trange and alfprogress refuse set() while an HDA is locked, unless they are in
    ``promoted``, which makes them references to parms on the HDA node.
    """
    events: list = []
    states: list = []
    parent = Mock(**{"parent.return_value": None, "isLockedHDA.return_value": False})
    path = "/stage"
    for name in hda_names:
        path += "/" + name
        state = {"locked": True}
        hda = Mock(**{"parent.return_value": parent, "path.return_value": path})
        hda.isLockedHDA.side_effect = lambda s=state: s["locked"]

        def _unlock(s=state, p=path):
            s["locked"] = False
            events.append(("unlock", p))

        hda.allowEditingOfContents.side_effect = _unlock
        states.append(state)
        parent = hda
    rop = Mock(**{"parent.return_value": parent})
    rop.type().nameWithCategory.return_value = rop_type
    parms = {}
    for name in ("trange", "alfprogress"):
        parm = Mock(**{"node.return_value": rop})
        is_promoted = name in promoted
        parm.getReferencedParm.return_value = (
            Mock(**{"node.return_value": parent}) if is_promoted else parm
        )

        def _set(value, _name=name, _promoted=is_promoted):
            if not _promoted and any(s["locked"] for s in states):
                raise hou.PermissionError("Failed to modify node or parameter")
            events.append(("set " + _name, value))

        parm.set.side_effect = _set
        parms[name] = parm
    rop.parm.side_effect = parms.get
    return rop, events


class TestRenderNodeInLockedHda:
    """The adaptor unlocks the HDAs around the ROP only when they refuse a parm change."""

    @pytest.fixture(autouse=True)
    def _no_pathmap(self, monkeypatch):
        monkeypatch.delenv("HOUDINI_PATHMAP", raising=False)
        hou.renderMethod.RopByRop = None

    @staticmethod
    def _render(rop):
        handler = HoudiniHandler()
        handler.node = rop
        handler.start_render({"frame_range": {"start": 1, "end": 3, "step": 1}})

    def test_unlocks_the_hda_when_it_refuses_trange(self, capfd):
        rop, events = _locked_hda_scene("wrap")

        self._render(rop)

        assert events == [("unlock", "/stage/wrap"), ("set trange", 1)]
        rop.render.assert_called_once()
        assert "Unlocked HDA /stage/wrap for this render session only." in capfd.readouterr().out

    def test_unlocks_nested_hdas_outermost_first(self):
        rop, events = _locked_hda_scene("outer", "inner")

        self._render(rop)

        assert events == [
            ("unlock", "/stage/outer"),
            ("unlock", "/stage/outer/inner"),
            ("set trange", 1),
        ]

    def test_leaves_the_hda_locked_when_trange_is_promoted(self):
        # Like a studio wrapper HDA or the stock Karma ROP: trange follows a parm
        # on the HDA node, which can be set while the HDA is locked.
        rop, events = _locked_hda_scene("wrap", promoted=("trange",))

        self._render(rop)

        assert events == [("set trange", 1)]

    def test_unlocks_the_hda_when_it_refuses_a_node_setting(self):
        # A Driver USD Render ROP in an /out HDA that promotes only trange: set_node_settings
        # changes alfprogress before trange, so that write is the one that needs the unlock.
        rop, events = _locked_hda_scene("wrap", rop_type="Driver/usdrender", promoted=("trange",))

        self._render(rop)

        assert events == [("unlock", "/stage/wrap"), ("set alfprogress", 1), ("set trange", 1)]

    def test_reraises_when_no_locked_hda_refuses_the_change(self):
        rop, _events = _locked_hda_scene()  # not inside any HDA, e.g. a locked parm
        rop.parm("trange").set.side_effect = hou.PermissionError("parm is locked")

        with pytest.raises(hou.PermissionError):
            self._render(rop)

        rop.render.assert_not_called()

    def test_unlocks_the_hda_for_a_refused_output_path_remap(self, monkeypatch, capfd):
        rop, events = _locked_hda_scene("wrap")
        parm = Mock()
        parm.path.return_value = "/stage/wrap/render1/outputimage"
        parm.node.return_value = rop
        parm.getReferencedParm.return_value = parm
        parm.parmTemplate().type.return_value = hou.parmTemplateType.String
        parm.evalAsString.return_value = "X:/show/beauty.0001.exr"

        def _set(value):
            if rop.parent().isLockedHDA():
                raise hou.PermissionError("Failed to modify node or parameter")
            events.append(("set outputimage", value))

        parm.set.side_effect = _set
        node = Mock(**{"parm.return_value": parm})
        handler = HoudiniHandler()
        monkeypatch.setattr(
            handler, "_ods_map_output_path", lambda path: "/mnt/show/beauty.0001.exr"
        )

        handler._ods_remap_node_output_parms(node, ("outputimage",))

        assert events == [
            ("unlock", "/stage/wrap"),
            ("set outputimage", "/mnt/show/beauty.0001.exr"),
        ]
        assert "Remapped output parm /stage/wrap/render1/outputimage" in capfd.readouterr().out
