# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
"""ODS husk path: output handling for one and for several RenderProducts."""

import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from deadline.client.exceptions import NonValidInputError
from deadline.houdini_submitter.python.deadline_cloud_for_houdini import submitter
from deadline.houdini_submitter.python.deadline_cloud_for_houdini.submitter import (
    _ODS_HUSK_RUN_SCRIPT,
    _ODS_USD_REMAP_PY,
    _get_job_template,
    _ods_check_export_frame_range,
    _ods_check_unique_param_names,
    _ods_export_cost_message,
    _ods_export_render_usd,
    _ods_get_husk_step_template,
    _ods_product_dir_params,
    _ods_products_override_layer,
    _ods_split_product_path,
    _ods_usd_stage_metadata,
    _ods_usd_time_scale,
)

NODE = {"rop": "/stage/beauty", "name": "/stage/beauty-1", "start": 1, "end": 2, "step": 1}


TIME_SCALE = (30.0, 30.0)


def _step(output_products, time_scale=TIME_SCALE, stage_metadata=None):
    with patch.object(submitter.hou, "node", return_value=None):
        return _ods_get_husk_step_template(
            dict(NODE, render_strategy=submitter.RenderStrategy.SEQUENTIAL),
            "RenderUsdFile_x",
            output_products,
            time_scale,
            stage_metadata,
        )


def test_split_product_path_tokenises_frame():
    assert _ods_split_product_path("X:\\shot\\main\\beauty.0012.exr") == (
        "X:/shot/main",
        "beauty.$F4.exr",
    )


def test_single_product_keeps_o_argument():
    # given / when
    step = _step([("/Render/Products/main", "OutputDir_x", "main.$F4.exr")])

    # then: same shape as before the multi-product change
    args = step["script"]["actions"]["onRun"]["args"]
    assert args[-3:] == ["-o", "{{Param.OutputDir_x}}/main.$F4.exr", "{{Param.RenderUsdFile_x}}"]
    assert [f["name"] for f in step["script"]["embeddedFiles"]] == ["OdsHuskRun"]


def test_several_products_render_override_layer_without_o():
    # given
    products = [
        ("/Render/Products/preview", "OutputDir_x", "preview.$F4.jpg"),
        ("/Render/Products/main", "OutputDir_x_2", "main.$F4.exr"),
    ]

    # when
    step = _step(products)

    # then
    args = step["script"]["actions"]["onRun"]["args"]
    assert "-o" not in args
    assert args[-1] == "{{Task.File.OdsRenderProducts}}"
    wrapper, embedded = step["script"]["embeddedFiles"]
    assert wrapper["name"] == "OdsHuskRun"
    assert embedded["name"] == "OdsRenderProducts"
    assert embedded["filename"].endswith(".usda")
    assert "@{{Param.RenderUsdFile_x}}@" in embedded["data"]


def test_override_layer_merges_shared_parent_prims():
    # given
    products = [
        ("/Render/Products/preview", "OutputDir_x", "preview.$F4.jpg"),
        ("/Render/Products/main", "OutputDir_x_2", "main.$F4.exr"),
    ]

    # when
    text = _ods_products_override_layer("RenderUsdFile_x", products, TIME_SCALE)

    # then: one spec per prim (a layer can't hold two sibling `over "Render"`)
    assert text.startswith("#usda 1.0\n")
    assert text.count('over "Render"') == 1
    assert text.count('over "Products"') == 1
    assert 'token productName = "{{Param.OutputDir_x}}/preview.$F4.jpg"' in text
    assert 'token productName = "{{Param.OutputDir_x_2}}/main.$F4.exr"' in text


@pytest.mark.parametrize("name", ["beauty.0001.exr", "render/beauty.0001.exr", "$HIP/b.exr"])
def test_split_product_path_rejects_relative_names(name):
    with pytest.raises(RuntimeError, match="not an absolute path"):
        _ods_split_product_path(name)


@pytest.mark.parametrize("name", ["/mnt/shot/b.0001.exr", "//server/share/b.0001.exr"])
def test_split_product_path_accepts_posix_and_unc(name):
    assert _ods_split_product_path(name)[1] == "b.$F4.exr"


def test_product_dir_params_groups_shared_folders():
    # given: two products in "main", one in "crypto"
    products = [
        ("/Render/Products/a", "X:/shot/main", "a.$F4.exr"),
        ("/Render/Products/b", "X:/shot/crypto", "b.$F4.exr"),
        ("/Render/Products/c", "X:/shot/main", "c.$F4.exr"),
    ]

    # when
    dir_params, output_products = _ods_product_dir_params("OutputDir_n", products)

    # then: first folder keeps the base name, shared folders share one param
    assert dir_params == {"X:/shot/main": "OutputDir_n", "X:/shot/crypto": "OutputDir_n_2"}
    assert output_products == [
        ("/Render/Products/a", "OutputDir_n", "a.$F4.exr"),
        ("/Render/Products/b", "OutputDir_n_2", "b.$F4.exr"),
        ("/Render/Products/c", "OutputDir_n", "c.$F4.exr"),
    ]


def test_check_unique_param_names_raises_on_collision():
    # given: ROP "n" has a second folder, ROP "n_2" has its main folder
    names = [
        "RenderUsdFile_n",
        "OutputDir_n",
        "OutputDir_n_2",
        "RenderUsdFile_n_2",
        "OutputDir_n_2",
    ]

    with pytest.raises(RuntimeError, match="'OutputDir_n_2' is defined twice"):
        _ods_check_unique_param_names(names)


def test_check_unique_param_names_accepts_distinct_names():
    _ods_check_unique_param_names(["RenderUsdFile_n", "OutputDir_n", "OutputDir_n_2"])


def _make_rop_for_export(rop_name="usdrender_rop1", **extra):
    """Export ROP mock; ``extra`` adds parms as ``name=(raw, eval)``."""

    class _FakeOperationFailed(Exception):
        pass

    def _parm(raw_val, eval_val=None):
        state = {"raw": raw_val, "eval": raw_val if eval_val is None else eval_val}
        p = Mock()
        p.rawValue.side_effect = lambda: state["raw"]
        p.eval.side_effect = lambda: state["eval"]
        p.evalAsString.side_effect = lambda: str(state["raw"])
        p.isLocked.return_value = False

        def _set(val):
            state["raw"] = val
            state["eval"] = val

        p.set.side_effect = _set
        return p

    parms = {
        "lopoutput": _parm("$HIP/render/__render__.usd", ""),
        "savetodirectory_directory": _parm("$HOUDINI_TEMP_DIR/usd_renders/$RENDERID"),
        "enableoutputprocessor_savetodirectory": _parm("on", 1),
        "husk_debug": _parm("off", 0),
        "rendercommand": _parm("husk"),
    }
    parms.update({name: _parm(*values) for name, values in extra.items()})
    rop = Mock()
    rop.name.return_value = rop_name
    rop.parm.side_effect = parms.get
    return rop, parms, _FakeOperationFailed


class _FakeExportParm:
    """Minimal Parm test double with channel-reference following and state restore."""

    def __init__(
        self, path, raw, referenced=None, kind="String", time_dependent=False, string_type="Regular"
    ):
        self._path = path
        self._raw = raw
        self._string_type = string_type
        self._eval = raw
        self._referenced = self if referenced is None else referenced
        self._kind = kind
        self._time_dependent = time_dependent
        self._keyframes = ()
        self._expression = None
        self._expression_language = None
        self.set_calls = []
        self.set_expression_calls = []

    def path(self):
        return self._path

    def rawValue(self):
        return self._raw

    def eval(self):
        if self._referenced is not self:
            return self._referenced.eval()
        return self._eval

    def getReferencedParm(self):
        # Like Houdini: the parm at the end of the whole reference chain.
        parm = self
        while parm._referenced is not parm:
            parm = parm._referenced
        return parm

    def parmTemplate(self):
        return Mock(
            **{"type.return_value": self._kind, "stringType.return_value": self._string_type}
        )

    def isLocked(self):
        return False

    def isMultiParmParent(self):
        return False

    def isTimeDependent(self):
        return self._time_dependent

    def evalAtFrame(self, frame):
        return self.eval()

    def evalAsString(self):
        return str(self.eval())

    def evalAsNodes(self):
        # A node-path parm resolves to the node its value names (none for an empty value).
        value = self.eval() if self._string_type == "NodeReference" else ""
        return [types.SimpleNamespace(path=lambda: value)] if value else []

    def name(self):
        return self._path.rsplit("/", 1)[-1]

    def tuple(self):
        return types.SimpleNamespace(name=self.name)

    def keyframes(self):
        # Like Houdini: a channel reference is an expression on the parm's channel.
        if self._referenced is not self and not self._keyframes:
            return ("reference",)
        return self._keyframes

    def expression(self):
        if self._expression is None:
            raise RuntimeError("Parameter is not animated")
        return self._expression

    def expressionLanguage(self):
        if self._expression is None:
            raise RuntimeError("Parameter is not animated")
        return self._expression_language

    def set(self, value, language=None, follow_parm_reference=True):
        self.set_calls.append((value, follow_parm_reference))
        if follow_parm_reference and self._referenced is not self:
            self._referenced.set(value)
            return
        self._raw = value
        self._eval = value
        if self._keyframes:
            self._keyframes = self._keyframes + (("temporary", value),)

    def setExpression(self, expression, language=None):
        self.set_expression_calls.append((expression, language))
        self._expression = expression
        self._expression_language = language
        self._raw = expression
        self._eval = expression

    def deleteAllKeyframes(self):
        # Removes the parm's channel, which is also where a channel reference lives.
        self._keyframes = ()
        self._expression = None
        self._referenced = self


def test_husk_step_runs_wrapper_with_rules_file_and_renderer_first():
    # given / when: the renderer comes from the ROP parm, here the default
    step = _step([("/Render/Products/main", "OutputDir_x", "main.$F4.exr")])

    # then: husk is started by the wrapper, which gets the session's path mapping rules as $1,
    # the renderer as $2 and no -R
    action = step["script"]["actions"]["onRun"]
    assert action["command"] == "bash"
    assert action["args"][:3] == [
        "{{Task.File.OdsHuskRun}}",
        "{{Session.PathMappingRulesFile}}",
        "BRAY_HdKarma",
    ]
    assert "-R" not in action["args"]
    (wrapper,) = step["script"]["embeddedFiles"]
    assert wrapper["filename"] == "ods_husk_run.sh"
    assert wrapper["data"] == _ODS_HUSK_RUN_SCRIPT


def _find_bash():
    candidates = [shutil.which("bash"), r"C:\Program Files\Git\bin\bash.exe"]
    for candidate in candidates:
        # WSL's bash.exe stub in System32 is not usable here
        if candidate and os.path.exists(candidate) and "system32" not in candidate.lower():
            return candidate
    return None


def _bash_path(path):
    # A #! stub run by Git Bash on Windows needs /c/... paths; POSIX paths stay as they are.
    text = str(path).replace("\\", "/")
    if os.name == "nt" and len(text) > 1 and text[1] == ":":
        text = "/" + text[0].lower() + text[2:]
    return text


_WRAPPER_ENV = (
    "ODS_HUSK_RENDERER_MAP",
    "ODS_USD_REMAP_VAR",
    "ODS_USD_REMAP_REQUIRED",
    "ODS_USD_ROOT_ALIASES",
    "STUB_ENV",
)


@pytest.fixture
def run_wrapper(tmp_path):
    bash = _find_bash()
    if bash is None:
        pytest.skip("bash not available")
    (tmp_path / "ods_husk_run.sh").write_bytes(_ODS_HUSK_RUN_SCRIPT.encode())
    # stub husk: the value of the variable named by STUB_ENV (if set), then one argument per line
    (tmp_path / "husk").write_bytes(
        b'#!/bin/bash\n[[ -n "${STUB_ENV-}" ]] && echo "ENV ${!STUB_ENV}"\nprintf "%s\\n" "$@"\n'
    )
    # python3 -> this interpreter, so the remap doesn't depend on the machine's python3
    (tmp_path / "python3").write_bytes(
        ('#!/bin/bash\nexec "%s" "$@"\n' % _bash_path(sys.executable)).encode()
    )
    for stub in ("husk", "python3"):
        (tmp_path / stub).chmod(0o755)

    def run(renderer_map, *args, env=None, rules="rules.json", check=True):
        env_vars = dict(os.environ)
        for name in _WRAPPER_ENV:
            env_vars.pop(name, None)
        if renderer_map is not None:
            env_vars["ODS_HUSK_RENDERER_MAP"] = renderer_map
        env_vars.update(env or {})
        if not (env and "PATH" in env):
            env_vars["PATH"] = str(tmp_path) + os.pathsep + env_vars["PATH"]
        done = subprocess.run(
            [bash, "ods_husk_run.sh", rules, *args],
            cwd=tmp_path,
            env=env_vars,
            capture_output=True,
            check=check,
        )
        lines = done.stdout.decode().splitlines()
        return lines if check else (done.returncode, lines)

    return run


@pytest.mark.parametrize(
    "renderer_map", [None, "", "  ", "Other=Thing", "Studio-Husk", "=x", "Studio-Husk="]
)
def test_wrapper_keeps_scene_renderer_when_no_mapping_applies(run_wrapper, renderer_map):
    out = run_wrapper(renderer_map, "Studio-Husk", "-s", "/a b/c", "-f", "5")

    assert out == ["-R", "Studio-Husk", "-s", "/a b/c", "-f", "5"]


def test_wrapper_maps_renderer_and_logs_it(run_wrapper):
    out = run_wrapper("Studio-Husk=HdArnoldRendererPlugin", "Studio-Husk", "-s", "/a b/c")

    assert out == [
        "ODS: renderer Studio-Husk -> HdArnoldRendererPlugin (ODS_HUSK_RENDERER_MAP)",
        "-R",
        "HdArnoldRendererPlugin",
        "-s",
        "/a b/c",
    ]


def test_wrapper_picks_matching_entry_and_ignores_malformed_ones(run_wrapper):
    out = run_wrapper(" junk ; A=B ; Studio-Husk = HdArnoldRendererPlugin ;", "Studio-Husk", "x")

    assert out[-3:] == ["-R", "HdArnoldRendererPlugin", "x"]


def test_wrapper_matches_exactly_and_does_not_chain(run_wrapper):
    out = run_wrapper("studio-husk=Wrong;Studio-Husk=Mid;Mid=End", "Studio-Husk")

    assert out[-2:] == ["-R", "Mid"]


# --- USD path remap -------------------------------------------------------------------------


def _remap_module():
    namespace = {"__name__": "ods_usd_remap"}
    exec(_ODS_USD_REMAP_PY, namespace)
    return namespace


def test_wrapper_has_no_format_string_braces():
    # the wrapper is an OpenJD embedded file, whose text is a format string
    assert "{{" not in _ODS_HUSK_RUN_SCRIPT
    assert "}}" not in _ODS_HUSK_RUN_SCRIPT


def test_parse_aliases_normalises_and_skips_malformed_entries():
    parse_aliases = _remap_module()["parse_aliases"]

    pairs = parse_aliases(" A:=//srv/one ; B:=\\\\srv\\two\\ ;junk;=x;Q:=")

    assert pairs == [("A:", "//srv/one"), ("B:", "//srv/two")]


def test_build_remaps_adds_the_other_spelling_of_each_root():
    build_remaps = _remap_module()["build_remaps"]
    rules = [
        {"source_path": "A:\\proj\\cube", "destination_path": "/s/r1"},
        {"source_path": "//srv/two/proj", "destination_path": "/s/r2/"},
        {"source_path": "", "destination_path": "/s/ignored"},
        "junk",
    ]

    remaps = build_remaps(rules, [("A:", "//srv/one"), ("B:", "//srv/two")])

    # real roots first, then aliases; longest prefix first in each group
    assert remaps == [
        {"from": "//srv/two/proj", "to": "/s/r2"},
        {"from": "A:/proj/cube", "to": "/s/r1"},
        {"from": "//srv/one/proj/cube", "to": "/s/r1"},
        {"from": "B:/proj", "to": "/s/r2"},
    ]


def test_build_remaps_drops_an_alias_inside_a_real_root():
    # given: one storage uploaded twice, as X:\\proj and its assets subfolder by UNC spelling
    build_remaps = _remap_module()["build_remaps"]
    rules = [
        {"source_path": "X:\\proj", "destination_path": "/s/drive"},
        {"source_path": "\\\\fs\\share\\proj\\assets", "destination_path": "/s/unc"},
    ]

    remaps = build_remaps(rules, [("X:", "//fs/share")])

    # then: no "X:/proj/assets -> /s/unc", which would take the files uploaded under X:\\proj
    assert remaps == [
        {"from": "//fs/share/proj/assets", "to": "/s/unc"},
        {"from": "X:/proj", "to": "/s/drive"},
        {"from": "//fs/share/proj", "to": "/s/drive"},
    ]


def test_build_remaps_keeps_other_existing_entries_after_its_own():
    build_remaps = _remap_module()["build_remaps"]
    previous = [{"from": "x:/PROJ", "to": "/elsewhere"}, {"from": "L:", "to": "//lib"}, {"a": 1}, 2]

    remaps = build_remaps([{"source_path": "X:\\proj\\", "destination_path": "/s/r"}], [], previous)

    assert remaps == [{"from": "X:/proj", "to": "/s/r"}, {"from": "L:", "to": "//lib"}]


def test_build_remaps_drops_existing_entries_equal_to_or_inside_a_root():
    # given: the resolver picks the longest matching prefix, so these would beat our entry
    build_remaps = _remap_module()["build_remaps"]
    previous = [
        {"from": "X:/proj/", "to": "/site/trailing-slash"},
        {"from": "X:\\proj", "to": "/site/backslash"},
        {"from": "X:/proj/assets", "to": "/site/subfolder"},
        {"from": "X:/projects", "to": "/site/lookalike"},
        {"from": "X:", "to": "/site/drive"},
    ]

    remaps = build_remaps([{"source_path": "X:\\proj", "destination_path": "/s/r"}], [], previous)

    # then: only entries that don't overlap the root stay, in their own order
    assert remaps == [
        {"from": "X:/proj", "to": "/s/r"},
        {"from": "X:/projects", "to": "/site/lookalike"},
        {"from": "X:", "to": "/site/drive"},
    ]


def test_build_remaps_ignores_rules_with_non_string_paths():
    build_remaps = _remap_module()["build_remaps"]
    rules = [
        {"source_path": 5, "destination_path": "/x"},
        {"source_path": "X:/a", "destination_path": ["/x"]},
        {"source_path": None, "destination_path": None},
        {"source_path": "X:/ok", "destination_path": "/s/ok"},
    ]

    assert build_remaps(rules, []) == [{"from": "X:/ok", "to": "/s/ok"}]


_RULES = {
    "version": "pathmapping-1.0",
    "path_mapping_rules": [
        {
            "source_path_format": "WINDOWS",
            "source_path": "A:\\proj",
            "destination_path": "/sessions/a/root1",
        }
    ],
}


def test_wrapper_without_remap_variable_writes_nothing(run_wrapper, tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))

    out = run_wrapper(None, "R", "x")

    assert out == ["-R", "R", "x"]
    assert not (tmp_path / "ods_usd_path_remap.json").exists()


def test_wrapper_writes_remap_and_points_the_named_variable_at_it(run_wrapper, tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))
    env = {
        "ODS_USD_REMAP_VAR": "STUDIO_REMAP",
        "ODS_USD_ROOT_ALIASES": "A:=//srv/one",
        "STUB_ENV": "STUDIO_REMAP",
    }

    out = run_wrapper(None, "R", "-s", "/a b", env=env)

    data = json.loads((tmp_path / "ods_usd_path_remap.json").read_text())
    assert data == {
        "remaps": [
            {"from": "A:/proj", "to": "/sessions/a/root1"},
            {"from": "//srv/one/proj", "to": "/sessions/a/root1"},
        ]
    }
    assert "ODS: usd remap A:/proj -> /sessions/a/root1" in out
    assert out[-5].startswith("ENV ") and out[-5].endswith("/ods_usd_path_remap.json")
    assert out[-4:] == ["-R", "R", "-s", "/a b"]


def test_wrapper_appends_the_existing_remap_file(run_wrapper, tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))
    (tmp_path / "site.json").write_text(json.dumps({"remaps": [{"from": "L:", "to": "//lib"}]}))

    run_wrapper(None, "R", env={"ODS_USD_REMAP_VAR": "STUDIO_REMAP", "STUDIO_REMAP": "site.json"})

    data = json.loads((tmp_path / "ods_usd_path_remap.json").read_text())
    assert data["remaps"] == [
        {"from": "A:/proj", "to": "/sessions/a/root1"},
        {"from": "L:", "to": "//lib"},
    ]


def test_wrapper_leaves_the_variable_alone_when_the_rules_file_is_missing(run_wrapper, tmp_path):
    # given: the variable already points at an existing remap file
    env = {
        "ODS_USD_REMAP_VAR": "STUDIO_REMAP",
        "STUDIO_REMAP": "site.json",
        "STUB_ENV": "STUDIO_REMAP",
    }

    out = run_wrapper(None, "R", "x", env=env, rules="nope.json")

    # then: husk renders without our remap and still sees the original file
    assert out[0].startswith("ODS: path mapping rules not read")
    assert out[1] == "ODS: USD path remap failed; rendering without it"
    assert out[2:] == ["ENV site.json", "-R", "R", "x"]
    assert not (tmp_path / "ods_usd_path_remap.json").exists()


def test_wrapper_leaves_the_variable_alone_when_python_fails(run_wrapper, tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))
    (tmp_path / "python3").write_bytes(b"#!/bin/bash\nexit 1\n")
    env = {
        "ODS_USD_REMAP_VAR": "STUDIO_REMAP",
        "STUDIO_REMAP": "site.json",
        "STUB_ENV": "STUDIO_REMAP",
    }

    out = run_wrapper(None, "R", "x", env=env)

    assert out == [
        "ODS: USD path remap failed; rendering without it",
        "ENV site.json",
        "-R",
        "R",
        "x",
    ]


def test_wrapper_treats_an_empty_remap_variable_like_an_unset_one(run_wrapper, tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))

    out = run_wrapper(None, "R", "x", env={"ODS_USD_REMAP_VAR": ""})

    assert out == ["-R", "R", "x"]
    assert not (tmp_path / "ods_usd_path_remap.json").exists()


def test_wrapper_still_remaps_when_the_existing_remap_file_is_malformed(run_wrapper, tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))
    (tmp_path / "site.json").write_text("{not json")

    out = run_wrapper(
        None, "R", env={"ODS_USD_REMAP_VAR": "STUDIO_REMAP", "STUDIO_REMAP": "site.json"}
    )

    assert any(line.startswith("ODS: existing remap file site.json not read") for line in out)
    data = json.loads((tmp_path / "ods_usd_path_remap.json").read_text())
    assert data["remaps"] == [{"from": "A:/proj", "to": "/sessions/a/root1"}]


def test_wrapper_python_ignores_modules_in_the_session_directory(run_wrapper, tmp_path):
    # given: a stray json.py next to the wrapper, which a plain `python3 -` would import
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))
    (tmp_path / "json.py").write_text('raise SystemExit("imported json.py from the session dir")\n')

    run_wrapper(None, "R", env={"ODS_USD_REMAP_VAR": "STUDIO_REMAP"})

    assert (tmp_path / "ods_usd_path_remap.json").exists()


def test_wrapper_skips_remap_for_an_invalid_variable_name(run_wrapper, tmp_path):
    out = run_wrapper(None, "R", "x", env={"ODS_USD_REMAP_VAR": "NOT A NAME"})

    assert out[0].startswith("ODS: ODS_USD_REMAP_VAR='NOT A NAME' is not a variable name")
    assert out[-3:] == ["-R", "R", "x"]
    assert not (tmp_path / "ods_usd_path_remap.json").exists()


def test_build_remaps_keeps_posix_roots_case_sensitive():
    build_remaps = _remap_module()["build_remaps"]
    rules = [
        {"source_path_format": "POSIX", "source_path": "/mnt/Proj", "destination_path": "/s/upper"},
        {"source_path_format": "POSIX", "source_path": "/mnt/proj", "destination_path": "/s/lower"},
    ]
    previous = [
        {"from": "/mnt/Proj/assets", "to": "/site/drop-upper"},
        {"from": "/mnt/proj/assets", "to": "/site/drop-lower"},
        {"from": "/mnt/PROJ/assets", "to": "/site/keep-other-case"},
    ]

    remaps = build_remaps(rules, [("/mnt/Proj", "A:/Proj")], previous)

    assert remaps == [
        {"from": "/mnt/Proj", "to": "/s/upper"},
        {"from": "/mnt/proj", "to": "/s/lower"},
        {"from": "A:/Proj", "to": "/s/upper"},
        {"from": "/mnt/PROJ/assets", "to": "/site/keep-other-case"},
    ]


def test_build_remaps_folds_case_for_windows_rules():
    build_remaps = _remap_module()["build_remaps"]
    rules = [
        {"source_path_format": "WINDOWS", "source_path": "A:\\Proj", "destination_path": "/s/r1"},
        {"source_path_format": "WINDOWS", "source_path": "a:\\proj", "destination_path": "/s/r2"},
    ]

    remaps = build_remaps(
        rules, [("a:", "//srv/one")], [{"from": "A:/PROJ/sub", "to": "/site/sub"}]
    )

    assert remaps == [
        {"from": "A:/Proj", "to": "/s/r1"},
        {"from": "//srv/one/Proj", "to": "/s/r1"},
    ]


@pytest.mark.parametrize("flag", ["1", "true", "TRUE", "yes", "on"])
def test_wrapper_required_fails_when_rules_file_is_missing(run_wrapper, flag):
    env = {"ODS_USD_REMAP_VAR": "STUDIO_REMAP", "ODS_USD_REMAP_REQUIRED": flag}

    rc, out = run_wrapper(None, "R", "x", env=env, rules="nope.json", check=False)

    assert rc == 1
    assert out[0].startswith("ODS: path mapping rules not read")
    assert out[1] == "ODS: USD path remap failed; aborting (ODS_USD_REMAP_REQUIRED)"
    assert "-R" not in out


def test_wrapper_required_fails_when_python_is_missing(run_wrapper, tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))
    (tmp_path / "python3").unlink()
    env = {
        "ODS_USD_REMAP_VAR": "STUDIO_REMAP",
        "ODS_USD_REMAP_REQUIRED": "1",
        "PATH": str(tmp_path),
    }

    rc, out = run_wrapper(None, "R", "x", env=env, check=False)

    assert rc == 1
    assert out == ["ODS: python3 not found; aborting (ODS_USD_REMAP_REQUIRED)"]


def test_wrapper_required_fails_when_python_exits_nonzero(run_wrapper, tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(_RULES))
    (tmp_path / "python3").write_bytes(b"#!/bin/bash\nexit 1\n")
    env = {"ODS_USD_REMAP_VAR": "STUDIO_REMAP", "ODS_USD_REMAP_REQUIRED": "1"}

    rc, out = run_wrapper(None, "R", "x", env=env, check=False)

    assert rc == 1
    assert out == ["ODS: USD path remap failed; aborting (ODS_USD_REMAP_REQUIRED)"]


def test_wrapper_required_fails_for_invalid_variable_name(run_wrapper):
    env = {"ODS_USD_REMAP_VAR": "NOT A NAME", "ODS_USD_REMAP_REQUIRED": "1"}

    rc, out = run_wrapper(None, "R", "x", env=env, check=False)

    assert rc == 1
    assert out == [
        "ODS: ODS_USD_REMAP_VAR='NOT A NAME' is not a variable name; aborting (ODS_USD_REMAP_REQUIRED)"
    ]


def test_wrapper_required_allows_an_empty_rule_list(run_wrapper, tmp_path):
    empty_rules = {"version": "pathmapping-1.0", "path_mapping_rules": []}
    (tmp_path / "rules.json").write_text(json.dumps(empty_rules))
    env = {
        "ODS_USD_REMAP_VAR": "STUDIO_REMAP",
        "ODS_USD_REMAP_REQUIRED": "1",
        "STUB_ENV": "STUDIO_REMAP",
    }

    out = run_wrapper(None, "R", "x", env=env)

    assert json.loads((tmp_path / "ods_usd_path_remap.json").read_text()) == {"remaps": []}
    assert out[-4].startswith("ENV ") and out[-4].endswith("/ods_usd_path_remap.json")
    assert out[-3:] == ["-R", "R", "x"]


def test_wrapper_required_does_nothing_when_remap_variable_is_unset(run_wrapper, tmp_path):
    out = run_wrapper(None, "R", "x", env={"ODS_USD_REMAP_REQUIRED": "1"}, rules="nope.json")

    assert out == ["-R", "R", "x"]
    assert not (tmp_path / "ods_usd_path_remap.json").exists()


# --- time scale of the override layer ---------------------------------------------------------


def _products():
    return [
        ("/Render/Products/preview", "OutputDir_x", "preview.$F4.jpg"),
        ("/Render/Products/main", "OutputDir_x_2", "main.$F4.exr"),
    ]


def test_override_layer_declares_the_time_scale_of_the_export():
    # given: a 30 fps export. A root layer without a rate gets USD's 24, which stretches the
    # export's samples by 30 / 24 and makes every frame read the wrong time.
    text = _ods_products_override_layer("RenderUsdFile_x", _products(), (30.0, 30.0))

    lines = text.split("\n")
    assert lines[:5] == [
        "#usda 1.0",
        "(",
        "    timeCodesPerSecond = 30.0",
        "    framesPerSecond = 30.0",
        "    subLayers = [",
    ]
    assert lines.index("    subLayers = [") < lines.index("    ]") < lines.index(")")


def test_override_layer_keeps_fractional_and_separate_rates():
    text = _ods_products_override_layer("RenderUsdFile_x", _products(), (23.976, 24.0))

    assert "    timeCodesPerSecond = 23.976\n    framesPerSecond = 24.0\n" in text


def test_multi_product_step_embeds_the_time_scale_it_was_given():
    step = _step(_products(), (25.0, 25.0))

    (_, layer) = step["script"]["embeddedFiles"]
    assert "timeCodesPerSecond = 25.0" in layer["data"]
    assert "framesPerSecond = 25.0" in layer["data"]


def test_single_product_step_needs_no_override_layer():
    step = _step([("/Render/Products/main", "OutputDir_x", "main.$F4.exr")], (30.0, 30.0))

    assert [f["name"] for f in step["script"]["embeddedFiles"]] == ["OdsHuskRun"]


def _fake_pxr(layer):
    sdf = types.SimpleNamespace(Layer=types.SimpleNamespace(FindOrOpen=lambda path: layer))
    return {"pxr": types.SimpleNamespace(Sdf=sdf)}


def test_usd_time_scale_reads_the_export_layer():
    layer = types.SimpleNamespace(timeCodesPerSecond=30.0, framesPerSecond=30)

    with patch.dict(sys.modules, _fake_pxr(layer)):
        assert _ods_usd_time_scale("X:/export/__render__.usd") == (30.0, 30.0)


def test_usd_time_scale_raises_when_the_export_cannot_be_opened():
    with patch.dict(sys.modules, _fake_pxr(None)):
        with pytest.raises(RuntimeError, match="cannot open X:/export/__render__.usd"):
            _ods_usd_time_scale("X:/export/__render__.usd")


# --- root-layer stage metadata and _get_job_template husk wire-up -----------------------------


def _fake_stage_layer(
    *,
    start=None,
    end=None,
    meters_per_unit=None,
    up_axis=None,
    cms=None,
    color_cfg=None,
    reload_fn=None,
):
    info = {}
    if meters_per_unit is not None:
        info["metersPerUnit"] = meters_per_unit
    if up_axis is not None:
        info["upAxis"] = up_axis
    pseudo = types.SimpleNamespace(
        HasInfo=lambda k: k in info,
        GetInfo=lambda k: info[k],
    )
    ns = types.SimpleNamespace(
        HasStartTimeCode=lambda: start is not None,
        startTimeCode=0.0 if start is None else start,
        HasEndTimeCode=lambda: end is not None,
        endTimeCode=0.0 if end is None else end,
        pseudoRoot=pseudo,
        HasColorManagementSystem=lambda: cms is not None,
        colorManagementSystem="" if cms is None else cms,
        HasColorConfiguration=lambda: color_cfg is not None,
        colorConfiguration=types.SimpleNamespace(path=color_cfg) if color_cfg is not None else None,
    )
    if reload_fn is not None:
        ns.Reload = reload_fn
    return ns


def test_usd_stage_metadata_reads_authored_fields_and_reloads_layer():
    reloaded = []
    layer = _fake_stage_layer(
        start=1001,
        end=1050,
        meters_per_unit=1,
        up_axis="Z",
        cms="OpenColorIO",
        color_cfg="ocio://default",
        reload_fn=lambda: reloaded.append(True),
    )

    with patch.dict(sys.modules, _fake_pxr(layer)):
        meta = _ods_usd_stage_metadata("A:/proj/export/__render__.usd")

    assert reloaded == [True]
    assert meta == {
        "startTimeCode": 1001.0,
        "endTimeCode": 1050.0,
        "metersPerUnit": 1.0,
        "upAxis": "Z",
        "colorManagementSystem": "OpenColorIO",
        "colorConfiguration": "ocio://default",
    }


def test_usd_stage_metadata_omits_unauthored_and_invalid_fields():
    layer = _fake_stage_layer(
        meters_per_unit=0.0,
        up_axis='bad"axis',
        cms="bad{{brace}}",
        color_cfg="bad}}brace",
    )

    with patch.dict(sys.modules, _fake_pxr(layer)):
        assert _ods_usd_stage_metadata("A:/proj/export/__render__.usd") == {}


@pytest.mark.parametrize(
    ("raw_cfg", "expected"),
    [
        ("../ocio/studio.ocio", "A:/proj/ocio/studio.ocio"),
        ("ocio://cg-config-v1.0.0", "ocio://cg-config-v1.0.0"),
        ("B:\\ocio\\config.ocio", "B:/ocio/config.ocio"),
        ("\\\\srv\\one\\ocio\\config.ocio", "//srv/one/ocio/config.ocio"),
        ("/mnt/ocio/config.ocio", "/mnt/ocio/config.ocio"),
    ],
)
def test_usd_stage_metadata_normalises_color_configuration_paths(raw_cfg, expected):
    layer = _fake_stage_layer(color_cfg=raw_cfg)

    with patch.dict(sys.modules, _fake_pxr(layer)):
        meta = _ods_usd_stage_metadata("A:/proj/export/__render__.usd")

    assert meta["colorConfiguration"] == expected


def test_usd_stage_metadata_raises_when_the_export_cannot_be_opened():
    with patch.dict(sys.modules, _fake_pxr(None)):
        with pytest.raises(RuntimeError, match="cannot open A:/export/__render__.usd"):
            _ods_usd_stage_metadata("A:/export/__render__.usd")


def test_override_layer_forwards_root_stage_metadata_and_escapes_assets():
    meta = {
        "startTimeCode": 1001.0,
        "endTimeCode": 1004.0,
        "metersPerUnit": 1.0,
        "upAxis": "Z",
        "colorManagementSystem": "OpenColorIO",
        "colorConfiguration": "A:/studio/@ocio/config.ocio",
    }

    text = _ods_products_override_layer("RenderUsdFile_x", _products(), (30.0, 30.0), meta)

    lines = text.split("\n")
    assert lines[:11] == [
        "#usda 1.0",
        "(",
        "    timeCodesPerSecond = 30.0",
        "    framesPerSecond = 30.0",
        "    startTimeCode = 1001.0",
        "    endTimeCode = 1004.0",
        "    metersPerUnit = 1.0",
        '    upAxis = "Z"',
        '    colorManagementSystem = "OpenColorIO"',
        "    colorConfiguration = @@@A:/studio/@ocio/config.ocio@@@",
        "    subLayers = [",
    ]
    assert lines.index("    subLayers = [") < lines.index("    ]") < lines.index(")")


def test_override_layer_skips_non_positive_or_nan_time_scale():
    text = _ods_products_override_layer(
        "RenderUsdFile_x", _products(), (24.0, 0.0), {"metersPerUnit": float("nan")}
    )

    assert "timeCodesPerSecond = 24.0" in text
    assert "framesPerSecond" not in text
    assert "metersPerUnit" not in text


def test_multi_product_step_embeds_stage_metadata():
    step = _step(_products(), (30.0, 30.0), {"metersPerUnit": 1.0, "upAxis": "Z"})

    (_, layer) = step["script"]["embeddedFiles"]
    assert "metersPerUnit = 1.0" in layer["data"]
    assert 'upAxis = "Z"' in layer["data"]


def _mock_dc_rop():
    def _parm(name):
        p = Mock()
        if name == "ods_use_husk":
            p.eval.return_value = 1
        elif name == "separate_steps":
            p.eval.return_value = 0
        elif name == "name":
            p.evalAsString.return_value = "Husk Job"
        elif name == "description":
            p.evalAsString.return_value = ""
        elif name == "include_adaptor_wheels":
            p.eval.return_value = 0
        else:
            p.eval.return_value = None
        return p

    rop = Mock()
    rop.path.return_value = "/out/deadline_cloud1"
    rop.userData.return_value = None
    rop.parm.side_effect = _parm
    return rop


def test_get_job_template_husk_multi_product_wires_time_scale_and_stage_metadata(capsys):
    dc_rop = _mock_dc_rop()
    step_node = {
        "rop": "/stage/beauty",
        "name": "/stage/beauty-1",
        "start": 1001,
        "end": 1004,
        "step": 1,
        "render_strategy": submitter.RenderStrategy.SEQUENTIAL,
    }
    products = [
        ("/Render/Products/preview", "A:/shot/preview", "preview.$F4.jpg"),
        ("/Render/Products/main", "B:/shot/main", "main.$F4.exr"),
    ]
    stage_meta = {
        "startTimeCode": 1001.0,
        "endTimeCode": 1004.0,
        "metersPerUnit": 1.0,
        "upAxis": "Z",
        "colorManagementSystem": "OpenColorIO",
        "colorConfiguration": "ocio://default",
    }

    with (
        patch.object(submitter, "_get_steps", return_value=[step_node]),
        patch.object(
            submitter, "_ods_export_render_usd", return_value="A:/shot/_ods_husk_export/r.usd"
        ) as export_mock,
        patch.object(
            submitter, "_ods_render_products_from_usd", return_value=products
        ) as products_mock,
        patch.object(submitter, "_ods_usd_time_scale", return_value=(30.0, 29.97)) as scale_mock,
        patch.object(
            submitter, "_ods_usd_stage_metadata", return_value=stage_meta
        ) as metadata_mock,
        patch.object(submitter.hou, "node", return_value=None),
    ):
        parameter_values = []
        template = _get_job_template(dc_rop, husk_parameter_values=parameter_values)

    export_mock.assert_called_once_with("/stage/beauty", frame_range=(1001, 1004, 1))
    assert "ODS: exported frames 1001-1004 for husk in " in capsys.readouterr().out
    products_mock.assert_called_once_with(
        "A:/shot/_ods_husk_export/r.usd", "/Render/rendersettings"
    )
    scale_mock.assert_called_once_with("A:/shot/_ods_husk_export/r.usd")
    metadata_mock.assert_called_once_with("A:/shot/_ods_husk_export/r.usd")

    param_names = [p["name"] for p in template["parameterDefinitions"]]
    assert param_names == [
        "RenderUsdFile__stage_beauty_1",
        "OutputDir__stage_beauty_1",
        "OutputDir__stage_beauty_1_2",
    ]
    assert parameter_values == [
        {"name": "RenderUsdFile__stage_beauty_1", "value": "A:/shot/_ods_husk_export/r.usd"},
        {"name": "OutputDir__stage_beauty_1", "value": "A:/shot/preview"},
        {"name": "OutputDir__stage_beauty_1_2", "value": "B:/shot/main"},
    ]
    (_, layer) = template["steps"][0]["script"]["embeddedFiles"]
    assert "timeCodesPerSecond = 30.0" in layer["data"]
    assert "framesPerSecond = 29.97" in layer["data"]
    assert "startTimeCode = 1001.0" in layer["data"]
    assert "endTimeCode = 1004.0" in layer["data"]
    assert "metersPerUnit = 1.0" in layer["data"]
    assert 'upAxis = "Z"' in layer["data"]
    assert 'colorManagementSystem = "OpenColorIO"' in layer["data"]
    assert "colorConfiguration = @ocio://default@" in layer["data"]


def test_get_job_template_husk_single_product_uses_o_without_override_layer():
    dc_rop = _mock_dc_rop()
    step_node = {
        "rop": "/stage/beauty",
        "name": "/stage/beauty-1",
        "start": 1001,
        "end": 1002,
        "step": 1,
        "render_strategy": submitter.RenderStrategy.SEQUENTIAL,
    }
    products = [("/Render/Products/main", "A:/shot/main", "main.$F4.exr")]

    with (
        patch.object(submitter, "_get_steps", return_value=[step_node]),
        patch.object(
            submitter, "_ods_export_render_usd", return_value="A:/shot/_ods_husk_export/r.usd"
        ),
        patch.object(submitter, "_ods_render_products_from_usd", return_value=products),
        patch.object(submitter, "_ods_usd_time_scale", return_value=(30.0, 30.0)),
        patch.object(submitter, "_ods_usd_stage_metadata", return_value={"metersPerUnit": 1.0}),
        patch.object(submitter.hou, "node", return_value=None),
    ):
        template = _get_job_template(dc_rop)

    step = template["steps"][0]
    assert [f["name"] for f in step["script"]["embeddedFiles"]] == ["OdsHuskRun"]
    assert step["script"]["actions"]["onRun"]["args"][-3:] == [
        "-o",
        "{{Param.OutputDir__stage_beauty_1}}/main.$F4.exr",
        "{{Param.RenderUsdFile__stage_beauty_1}}",
    ]


# --- issue 39: the export must hold every frame of the job ------------------------------------


@pytest.mark.parametrize(
    ("meta", "start", "end"),
    [
        ({"startTimeCode": 1001.0, "endTimeCode": 1004.0}, 1001, 1004),
        ({"startTimeCode": 1001.0, "endTimeCode": 1004.0}, 1002, 1003),
        ({"startTimeCode": 1003.0, "endTimeCode": 1003.0}, 1003, 1003),
        ({}, 1001, 1004),
        ({"startTimeCode": 1001.0}, 1001, 1004),
    ],
)
def test_check_export_frame_range_accepts_covering_or_unauthored_ranges(meta, start, end):
    node = {"rop": "/stage/beauty", "start": start, "end": end}

    _ods_check_export_frame_range(node, "A:/shot/r.usd", meta)


@pytest.mark.parametrize(
    ("meta", "start", "end"),
    [
        ({"startTimeCode": 1001.0, "endTimeCode": 1001.0}, 1001, 1005),
        ({"startTimeCode": 1002.0, "endTimeCode": 1005.0}, 1001, 1005),
        ({"startTimeCode": 1.0, "endTimeCode": 1.0}, 1001, 1001),
    ],
)
def test_check_export_frame_range_rejects_a_short_export(meta, start, end):
    node = {"rop": "/stage/beauty", "start": start, "end": end}

    with pytest.raises(NonValidInputError, match="/stage/beauty holds frames"):
        _ods_check_export_frame_range(node, "A:/shot/r.usd", meta)


def test_get_job_template_husk_fails_when_export_holds_only_the_first_frame():
    dc_rop = _mock_dc_rop()
    step_node = {
        "rop": "/stage/beauty",
        "name": "/stage/beauty-1",
        "start": 1,
        "end": 5,
        "step": 1,
        "render_strategy": submitter.RenderStrategy.PARALLEL,
    }
    products = [("/Render/Products/main", "A:/shot/main", "main.$F4.exr")]

    with (
        patch.object(submitter, "_get_steps", return_value=[step_node]),
        patch.object(
            submitter, "_ods_export_render_usd", return_value="A:/shot/_ods_husk_export/r.usd"
        ),
        patch.object(submitter, "_ods_render_products_from_usd", return_value=products),
        patch.object(submitter, "_ods_usd_time_scale", return_value=(24.0, 24.0)),
        patch.object(
            submitter,
            "_ods_usd_stage_metadata",
            return_value={"startTimeCode": 1.0, "endTimeCode": 1.0},
        ),
        patch.object(submitter.hou, "node", return_value=None),
    ):
        with pytest.raises(
            NonValidInputError,
            match="holds frames 1-1, but the Deadline Cloud ROP plan renders frames 1-5",
        ):
            _get_job_template(dc_rop)


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        (
            {"startTimeCode": 1001.0, "endTimeCode": 1240.0},
            "ODS: exported frames 1001-1240 for husk in 42.3 s",
        ),
        ({}, "ODS: exported husk USD in 42.3 s (the export authored no frame range)"),
        (
            {"startTimeCode": 1001.0},
            "ODS: exported husk USD in 42.3 s (the export authored no frame range)",
        ),
    ],
)
def test_export_cost_message_reports_range_and_duration(meta, expected):
    assert _ods_export_cost_message(meta, 42.34) == expected


def test_check_export_frame_range_warns_when_the_export_authors_no_range(capsys):
    node = {"rop": "/stage/beauty", "start": 1001, "end": 1004}

    _ods_check_export_frame_range(node, "A:/shot/r.usd", {})

    out = capsys.readouterr().out
    assert "/stage/beauty authors no frame range" in out
    assert "1001-1004" in out


def test_check_export_frame_range_is_silent_when_the_range_covers_the_job(capsys):
    node = {"rop": "/stage/beauty", "start": 1001, "end": 1004}

    _ods_check_export_frame_range(
        node, "A:/shot/r.usd", {"startTimeCode": 1001.0, "endTimeCode": 1004.0}
    )

    assert capsys.readouterr().out == ""


def test_check_export_frame_range_uses_last_scheduled_step_frame():
    node = {"rop": "/stage/beauty", "start": 11, "end": 16, "step": 2}

    # OpenJD schedules 11, 13, 15 — an export covering 11..15 is valid.
    _ods_check_export_frame_range(
        node, "A:/shot/r.usd", {"startTimeCode": 11.0, "endTimeCode": 15.0}
    )

    with pytest.raises(NonValidInputError, match="renders frames 11-15"):
        _ods_check_export_frame_range(
            node, "A:/shot/r.usd", {"startTimeCode": 11.0, "endTimeCode": 13.0}
        )


def test_get_job_template_husk_logs_deadline_rop_range_before_export(capsys):
    dc_rop = _mock_dc_rop()
    dc_rop.parmTuple.return_value.eval.return_value = (5520.0, 5522.0, 1.0)
    orig_parm = dc_rop.parm.side_effect

    def _parm(name):
        if name == "trange":
            return Mock(evalAsString=Mock(return_value="normal"))
        return orig_parm(name)

    dc_rop.parm.side_effect = _parm
    step_node = {
        "rop": "/stage/FG_beauty",
        "name": "/stage/FG_beauty-1",
        "start": 5520,
        "end": 5522,
        "step": 1,
        "render_strategy": submitter.RenderStrategy.PARALLEL,
    }
    products = [("/Render/Products/main", "A:/shot/main", "main.$F4.exr")]
    out_before_export: list[str] = []

    def _fake_export(rop_path, frame_range=None):
        out_before_export.append(capsys.readouterr().out)
        return "A:/shot/_ods_husk_export/r.usd"

    with (
        patch.object(submitter, "_get_steps", return_value=[step_node]),
        patch.object(submitter, "_ods_export_render_usd", side_effect=_fake_export) as export_mock,
        patch.object(submitter, "_ods_render_products_from_usd", return_value=products),
        patch.object(submitter, "_ods_usd_time_scale", return_value=(24.0, 24.0)),
        patch.object(
            submitter,
            "_ods_usd_stage_metadata",
            return_value={"startTimeCode": 5520.0, "endTimeCode": 5522.0},
        ),
        patch.object(submitter.hou, "node", return_value=None),
    ):
        _get_job_template(dc_rop)

    export_mock.assert_called_once_with("/stage/FG_beauty", frame_range=(5520, 5522, 1))
    assert len(out_before_export) == 1
    assert "Deadline Cloud ROP /out/deadline_cloud1 (normal 5520-5522:1)" in out_before_export[0]
    assert "resolved 1 husk step(s), 3 task(s)." in out_before_export[0]
    assert "exporting USD Render ROP /stage/FG_beauty for frames 5520-5522:1 (3 task(s))." in (
        out_before_export[0]
    )


def test_headless_husk_exports_and_schedules_from_deadline_rop_plan(capsys):
    dc_rop = _mock_dc_rop()
    dc_rop.type().name.return_value = "deadline_cloud"
    dc_rop.parmTuple.return_value.eval.return_value = (11.0, 16.0, 2.0)
    orig_parm = dc_rop.parm.side_effect

    def _parm(name):
        if name == "separate_steps":
            return Mock(eval=Mock(return_value=1))
        if name == "trange":
            return Mock(evalAsString=Mock(return_value="normal"))
        return orig_parm(name)

    dc_rop.parm.side_effect = _parm
    beauty_rop = Mock()
    beauty_rop.type().name.return_value = "usdrender_rop"
    beauty_rop.parm.return_value = None
    matte_rop = Mock()
    matte_rop.type().name.return_value = "usdrender_rop"
    matte_rop.parm.return_value = None
    nodes = {
        "/out/deadline_cloud1": dc_rop,
        "/stage/beauty": beauty_rop,
        "/stage/matte": matte_rop,
    }
    dc_rop.inputs.return_value = [matte_rop]
    render_plan = (
        "1 [ ] /stage/beauty \t( 11 16 2 )\n"
        "2 [ 1 ] /stage/matte \t( 3 3 1 )\n"
        "3 [ 2 ] /out/deadline_cloud1 \t( 11 16 2 )\n"
    )
    exports = ["A:/shot/beauty.usd", "A:/shot/matte.usd"]
    products = [("/Render/Products/main", "A:/shot/main", "main.$F4.exr")]
    metadata = [
        {"startTimeCode": 11.0, "endTimeCode": 15.0},
        {"startTimeCode": 3.0, "endTimeCode": 3.0},
    ]
    headless = submitter.HoudiniSubmitter("/out/deadline_cloud1")
    settings = submitter.HoudiniSubmitterSettings()
    with (
        patch.object(submitter.hou, "node", side_effect=nodes.get),
        patch.object(submitter.hou, "hscript", return_value=(render_plan, "")),
        patch.object(submitter, "_ods_export_render_usd", side_effect=exports) as export_mock,
        patch.object(submitter, "_ods_render_products_from_usd", return_value=products),
        patch.object(submitter, "_ods_usd_time_scale", return_value=(24.0, 24.0)),
        patch.object(submitter, "_ods_usd_stage_metadata", side_effect=metadata),
        patch.object(submitter, "get_queue_parameter_values_as_openjd", return_value=[]),
    ):
        values = headless.get_parameter_values(settings, [])
        template = headless.get_job_template(settings)

    assert [p["value"] for p in values if p["name"].startswith("RenderUsdFile_")] == exports
    assert export_mock.call_args_list == [
        (("/stage/beauty",), {"frame_range": (11, 16, 2)}),
        (("/stage/matte",), {"frame_range": (3, 3, 1)}),
    ]
    beauty, matte = template["steps"]
    assert beauty["parameterSpace"]["taskParameterDefinitions"][0]["range"] == "11-16:2"
    assert matte["parameterSpace"]["taskParameterDefinitions"][0]["range"] == "3-3:1"
    assert matte["dependencies"] == [{"dependsOn": beauty["name"]}]
    stdout = capsys.readouterr().out
    assert "resolved 2 husk step(s), 4 task(s)." in stdout


_PARM_TYPES = types.SimpleNamespace(
    Button="Button",
    Data="Data",
    Float="Float",
    Folder="Folder",
    FolderSet="FolderSet",
    Label="Label",
    Ramp="Ramp",
    Separator="Separator",
    String="String",
)
_STRING_TYPES = types.SimpleNamespace(NodeReference="NodeReference", NodeReferenceList="NodeList")


def _patched_parm_types():
    return (
        patch.object(submitter.hou, "parmTemplateType", _PARM_TYPES, create=True),
        patch.object(submitter.hou, "stringParmType", _STRING_TYPES, create=True),
        patch.object(submitter.hou, "Error", RuntimeError, create=True),
        patch.object(
            submitter.hou, "exprLanguage", types.SimpleNamespace(Python="python"), create=True
        ),
    )


class _FakeTake:
    def __init__(self, name, parent=None, parm_tuples=()):
        self._name = name
        self._parent = parent
        self._parm_tuples = [
            types.SimpleNamespace(
                name=lambda n=n: n, node=lambda p=p: types.SimpleNamespace(path=lambda: p)
            )
            for p, n in parm_tuples
        ]

    def name(self):
        return self._name

    def parent(self):
        return self._parent

    def parmTuples(self):
        return self._parm_tuples


class _FakeTakes:
    """``hou.takes`` with a Main take and a Work take below it; records take switches."""

    def __init__(self, current="Main"):
        self.main = _FakeTake("Main")
        self.work = _FakeTake("Work", self.main)
        self.current = self.work if current == "Work" else self.main
        self.switches = []

    def rootTake(self):
        return self.main

    def currentTake(self):
        return self.current

    def setCurrentTake(self, take):
        self.switches.append(take.name())
        self.current = take

    def findTake(self, name):
        return {"Main": self.main, "Work": self.work}.get(name)


def _artist_rop(name, lopoutput_eval="", take="_current_", scripts=None):
    """The artist's ROP for the export tests: ``lopoutput``, ``take`` and switched-on scripts."""
    parms = {
        "lopoutput": Mock(**{"eval.return_value": lopoutput_eval}),
        "take": Mock(**{"evalAsString.return_value": take}),
    }
    for script, text in (scripts or {}).items():
        parms["t" + script] = Mock(**{"evalAsInt.return_value": 1})
        parms[script] = Mock(**{"evalAsString.return_value": text})
    artist = Mock()
    artist.name.return_value = name
    artist.parm.side_effect = parms.get
    return artist


def _export_with_copy(
    tmp_path, copy, op_failed, frame_range=None, lopoutput_eval="", takes=None, artist=None
):
    """Run ``_ods_export_render_usd`` with ``copy`` as the temporary export ROP.

    Returns ``(usd_path, artist_rop, network)``. The artist's ROP is a Mock whose parms must
    never be changed.
    """
    artist = artist or _artist_rop(copy.name(), lopoutput_eval)
    network = Mock()
    takes = takes or _FakeTakes()
    artist_take = takes.current
    with (
        patch.object(submitter.hou, "node", return_value=artist),
        patch.object(
            submitter.hou,
            "getenv",
            side_effect=lambda k: str(tmp_path) if k == "HIP" else "",
            create=True,
        ),
        patch.object(submitter.hou, "OperationFailed", op_failed, create=True),
        patch.object(submitter.hou, "takes", takes, create=True),
        patch.object(submitter, "_ods_export_rop_copy", return_value=(network, copy)) as make_copy,
    ):
        try:
            usd_path = _ods_export_render_usd("/stage/usdrender_rop1", frame_range=frame_range)
        finally:
            assert takes.current is artist_take
    make_copy.assert_called_once()
    assert make_copy.call_args[0][0] is artist
    return usd_path, artist, network


@pytest.mark.parametrize(
    "artist_take, rop_take, setup_take, switches",
    [
        ("Main", "_current_", "Main", []),
        ("Work", "_current_", "Work", []),
        ("Work", "Work", "Work", []),
        ("Work", "Main", "Main", ["Main", "Work"]),
        ("Main", "Work", "Main", []),
    ],
    ids=[
        "artist-in-main",
        "artist-in-a-take-renders-it",
        "artist-in-the-take-the-rop-names",
        "artist-in-a-take-rop-renders-main",
        "artist-in-main-rop-renders-a-take",
    ],
)
def test_export_render_usd_switches_to_main_only_when_the_rop_renders_another_take(
    tmp_path, artist_take, rop_take, setup_take, switches
):
    # Parm changes made while a take is current go into that take, so a render with another
    # take wouldn't see them. Switching takes for every submit would recook the nodes the take
    # changes and the viewport, and restart a running IPR.
    copy, parms, op_failed = _make_rop_for_export("usdrender_rop1")
    takes = _FakeTakes(current=artist_take)
    artist = _artist_rop("usdrender_rop1", take=rop_take)
    seen = []
    write = _write_export(parms, op_failed)
    set_rendercommand = parms["rendercommand"].set.side_effect

    def _set(value):
        seen.append(("set rendercommand", takes.current.name()))
        set_rendercommand(value)

    def _render(**kwargs):
        seen.append(("render", takes.current.name()))
        write(**kwargs)

    parms["rendercommand"].set.side_effect = _set
    copy.render.side_effect = _render

    _export_with_copy(tmp_path, copy, op_failed, takes=takes, artist=artist)

    assert seen == [("set rendercommand", setup_take), ("render", artist_take)]
    assert takes.switches == switches


def _write_export(parms, op_failed):
    """Fake render(): write the export where the copy's Save to Directory points."""

    def _fake_render(*, frame_range=None, verbose=False):
        export_dir = Path(parms["savetodirectory_directory"].eval())
        (export_dir / "__render__.usd").write_text("#usda 1.0\n", encoding="utf-8")
        raise op_failed("blanked rendercommand")

    return _fake_render


def test_export_render_usd_exports_from_the_copy_to_a_neutral_hip_dir(tmp_path):
    copy, parms, op_failed = _make_rop_for_export("usdrender_rop1")
    copy.render.side_effect = _write_export(parms, op_failed)

    with patch.object(submitter.time, "time", return_value=1795441351.976):
        usd_path, artist, network = _export_with_copy(tmp_path, copy, op_failed)

    expected = (
        tmp_path / "_ods_husk_export" / "usdrender_rop1" / "1795441351976" / "__render__.usd"
    ).as_posix()
    assert usd_path == expected
    assert "ayon" not in Path(usd_path).parts
    # The export parms are set on the copy only; the copy is deleted afterwards.
    assert parms["savetodirectory_directory"].rawValue() == Path(expected).parent.as_posix()
    assert parms["rendercommand"].rawValue() == ""
    assert parms["husk_debug"].rawValue() == 0
    artist.render.assert_not_called()
    network.destroy.assert_called_once_with()


def test_export_render_usd_deletes_the_copy_and_restores_the_take_when_the_render_fails(tmp_path):
    # The artist is in a take and the ROP renders Main, so the copy is set up in Main. A
    # render error other than the expected OperationFailed still restores the artist's take.
    copy, _parms, op_failed = _make_rop_for_export("usdrender_rop1")
    copy.render.side_effect = RuntimeError("cook failed")
    artist = _artist_rop("usdrender_rop1", take="Main")
    network = Mock()
    takes = _FakeTakes(current="Work")

    with (
        patch.object(submitter.hou, "node", return_value=artist),
        patch.object(
            submitter.hou,
            "getenv",
            side_effect=lambda k: str(tmp_path) if k == "HIP" else "",
            create=True,
        ),
        patch.object(submitter.hou, "OperationFailed", op_failed, create=True),
        patch.object(submitter.hou, "takes", takes, create=True),
        patch.object(submitter, "_ods_export_rop_copy", return_value=(network, copy)),
    ):
        with pytest.raises(RuntimeError, match="cook failed"):
            _ods_export_render_usd("/stage/usdrender_rop1")

    network.destroy.assert_called_once_with()
    assert takes.switches == ["Main", "Work"]
    assert takes.current is takes.work


@pytest.mark.parametrize("with_instance_message", [True, False], ids=["hou-error", "plain"])
def test_export_render_usd_reports_houdinis_error_when_the_export_is_missing(
    tmp_path, with_instance_message
):
    # A failed pre-render script or cook raises the same error type as the blanked render
    # command, so its text has to reach the "not found" error.
    copy, _parms, op_failed = _make_rop_for_export("usdrender_rop1")
    text = "Error:       Python error: Traceback ...\nhou.OperationFailed: Invalid parm name\n"

    class _CookFailed(op_failed):
        def instanceMessage(self):
            return text

    copy.render.side_effect = _CookFailed() if with_instance_message else op_failed(text)

    with pytest.raises(RuntimeError) as raised:
        _export_with_copy(tmp_path, copy, op_failed)

    message = str(raised.value)
    assert message.startswith("husk render path: exported USD not found for /stage/usdrender_rop1")
    assert message.endswith(
        "Houdini reported while exporting:\n"
        "Error:       Python error: Traceback ...\nhou.OperationFailed: Invalid parm name"
    )


def test_export_render_usd_says_where_the_render_scripts_ran_when_the_export_fails(tmp_path):
    copy, _parms, op_failed = _make_rop_for_export("usdrender_rop1")
    copy.path.return_value = "/out/ods_husk_export/usdrender_rop1"
    copy.render.side_effect = op_failed("Invalid parm name")
    artist = _artist_rop(
        "usdrender_rop1",
        scripts={"prerender": 'hou.pwd().parent().evalParm("x")', "postframe": "print(1)"},
    )

    with pytest.raises(RuntimeError) as raised:
        _export_with_copy(tmp_path, copy, op_failed, artist=artist)

    assert str(raised.value).endswith(
        "\nThe ROP's prerender, postframe script(s) run on a temporary copy "
        "(/out/ods_husk_export/usdrender_rop1) whose parent is the export network, so a script "
        "that reads its parent's parms or uses relative node paths fails there."
    )


def test_export_render_usd_prints_the_export_error_when_it_falls_back(tmp_path, capsys):
    # The fallback may find an older export; the artist should see why this one wrote nothing.
    copy, _parms, op_failed = _make_rop_for_export("usdrender_rop1")
    copy.render.side_effect = op_failed("Error:       Invalid parm name")
    older = tmp_path / "render" / "__render__.usd"
    older.parent.mkdir()
    older.write_text("#usda 1.0\n", encoding="utf-8")

    usd_path, _artist, _network = _export_with_copy(
        tmp_path, copy, op_failed, lopoutput_eval=older.as_posix()
    )

    assert usd_path == older.as_posix()
    stdout = capsys.readouterr().out
    assert f"using {older.as_posix()}, which may be from an earlier export" in stdout
    assert stdout.rstrip().endswith("Error:       Invalid parm name")


def test_export_render_usd_renders_all_frames_in_one_process(tmp_path):
    copy, parms, op_failed = _make_rop_for_export("usdrender_rop1", allframesatonce=("off", 0))
    seen_during_render = []
    write = _write_export(parms, op_failed)

    def _fake_render(**kwargs):
        seen_during_render.append(parms["allframesatonce"].eval())
        write(**kwargs)

    copy.render.side_effect = _fake_render

    _export_with_copy(tmp_path, copy, op_failed)

    assert seen_during_render == [1]


def test_export_render_usd_switches_the_copy_out_of_from_stage_mode(tmp_path):
    copy, parms, op_failed = _make_rop_for_export("usdrender_rop1", trange=("stage", 3))
    seen: list[tuple] = []
    write = _write_export(parms, op_failed)

    def _fake_render(*, frame_range=None, verbose=False):
        seen.append((parms["trange"].eval(), frame_range))
        write(frame_range=frame_range, verbose=verbose)

    copy.render.side_effect = _fake_render

    _export_with_copy(tmp_path, copy, op_failed, frame_range=(101, 105, 2))

    assert seen == [(1, (101, 105, 2))]


def test_export_render_usd_leaves_a_non_stage_trange_alone(tmp_path):
    copy, parms, op_failed = _make_rop_for_export("usdrender_rop1", trange=("off", 0))
    seen: list = []
    write = _write_export(parms, op_failed)

    def _fake_render(*, frame_range=None, verbose=False):
        seen.append(frame_range)
        write(frame_range=frame_range, verbose=verbose)

    copy.render.side_effect = _fake_render

    _export_with_copy(tmp_path, copy, op_failed, frame_range=(4, 6, 1))

    assert seen == [(4, 6, 1)]
    parms["trange"].set.assert_not_called()


def test_export_render_usd_unlocks_a_locked_trange_on_the_copy(tmp_path):
    # A parm lock on the artist's trange used to stop the From Stage export. The copy's
    # parm lock can be released, since the copy is ours.
    copy, parms, op_failed = _make_rop_for_export("usdrender_rop1", trange=("stage", 3))
    parms["trange"].isLocked.return_value = True
    copy.render.side_effect = _write_export(parms, op_failed)

    _export_with_copy(tmp_path, copy, op_failed, frame_range=(4, 6, 1))

    parms["trange"].lock.assert_called_once_with(False)
    assert parms["trange"].rawValue() == 1


def test_export_render_usd_falls_back_to_ayon_driver_path(tmp_path):
    copy, _parms, op_failed = _make_rop_for_export("renderLightingMain")
    legacy = (
        tmp_path
        / "ayon"
        / "renderLightingMain"
        / "usd"
        / "shot_v001"
        / "renderLightingMain"
        / "__render__.usd"
    )
    legacy.parent.mkdir(parents=True)
    legacy.write_text("#usda 1.0\n", encoding="utf-8")
    env = {"HIP": str(tmp_path), "HIPNAME": "shot_v001"}
    artist = Mock()
    artist.name.return_value = "renderLightingMain"
    artist.parm.return_value.eval.return_value = ""

    with (
        patch.object(submitter.hou, "node", return_value=artist),
        patch.object(submitter.hou, "getenv", side_effect=lambda k: env.get(k, ""), create=True),
        patch.object(submitter.hou, "takes", _FakeTakes(), create=True),
        patch.object(submitter, "_ods_export_rop_copy", return_value=(Mock(), copy)),
    ):
        usd_path = _ods_export_render_usd("/out/renderLightingMain")

    assert usd_path == legacy.as_posix()


def test_export_set_drops_a_reference_on_the_copy_instead_of_writing_through(tmp_path):
    # The copy's Save to Directory still references the artist's HDA parm. Setting it must
    # change the copy's parm, not the HDA parm (the #67 bug).
    hda_parm = _FakeExportParm("/stage/wrap/path_layer", "$HIP/render/beauty.usd")
    copy, parms, op_failed = _make_rop_for_export("usdrender_rop1")
    savedir = _FakeExportParm(
        "/out/ods_husk_export/usdrender_rop1/savetodirectory_directory",
        'chs("/stage/wrap/path_layer")',
        referenced=hda_parm,
    )
    parms["savetodirectory_directory"] = savedir
    copy.render.side_effect = _write_export(parms, op_failed)

    _export_with_copy(tmp_path, copy, op_failed)

    assert hda_parm.set_calls == []
    assert hda_parm.rawValue() == "$HIP/render/beauty.usd"
    assert savedir.getReferencedParm() is savedir


def _bake(copy_parm, src_parm, read_at_render=False):
    patches = _patched_parm_types()
    with patches[0], patches[1], patches[2], patches[3]:
        submitter._ods_bake_parm(copy_parm, src_parm, read_at_render=read_at_render)


def _reader(src):
    """The expression the bake gives a copy parm that reads ``src``."""
    return (f"hou.parm({src.path()!r}).evalAtFrame(hou.frame())", "python")


def _run_reader(expression, parms, frame):
    """Evaluate a reader expression with a fake ``hou`` that knows ``parms`` by path."""
    fake_hou = types.SimpleNamespace(parm=lambda path: parms[path], frame=lambda: frame)
    return eval(expression, {"hou": fake_hou})


def _broken_copy_parm(name, kind="String", string_type="Regular"):
    """The copy's parm after copyNodesTo: its relative reference resolves to nothing."""
    missing = _FakeExportParm("/out/ods_husk_export/path_layer", "", kind=kind)
    return _FakeExportParm(
        "/out/ods_husk_export/usdrender_rop1/" + name,
        'chs("../path_layer")',
        referenced=missing,
        kind=kind,
        string_type=string_type,
    )


def _assert_untouched(*parms):
    for parm in parms:
        assert parm.set_calls == [], parm.path()
        assert parm.set_expression_calls == [], parm.path()


@pytest.mark.parametrize("two_step", [False, True], ids=["direct-reference", "two-step-chain"])
def test_bake_reads_a_referenced_parm_without_writing_it(two_step):
    final = _FakeExportParm("/stage/wrap/path_layer", "$HIP/render/beauty.usd")
    middle = None
    target = final
    if two_step:
        middle = _FakeExportParm("/stage/wrap/path_mid", 'chs("path_layer")', referenced=final)
        target = middle
    src = _FakeExportParm(
        "/stage/wrap/usdrender_rop1/lopoutput", 'chs("../path_mid")', referenced=target
    )
    copy_parm = _broken_copy_parm("lopoutput")

    _bake(copy_parm, src)

    # The copy no longer references anything; it reads the artist's parm instead.
    assert copy_parm.getReferencedParm() is copy_parm
    assert copy_parm.set_expression_calls == [_reader(src)]
    _assert_untouched(*(p for p in (src, middle, final) if p is not None))


def test_bake_reads_the_artists_parm_at_each_frame():
    # A wrapper HDA parm $HIP/render/$OS/beauty.$F4.exr behind chs("../path"): $OS differs
    # on the copy, so a value taken at one frame would give every frame the same file.
    class _FrameValues(_FakeExportParm):
        def evalAtFrame(self, frame):
            return "/show/render/wrap/beauty.%04d.exr" % frame

    src = _FrameValues(
        "/stage/wrap/render1/outputimage", "/show/render/wrap/beauty.0001.exr", time_dependent=True
    )
    copy_parm = _broken_copy_parm("outputimage")

    _bake(copy_parm, src)

    ((expression, language),) = copy_parm.set_expression_calls
    assert language == "python"
    parms = {src.path(): src}
    assert [_run_reader(expression, parms, f) for f in (1, 2, 3)] == [
        "/show/render/wrap/beauty.0001.exr",
        "/show/render/wrap/beauty.0002.exr",
        "/show/render/wrap/beauty.0003.exr",
    ]
    _assert_untouched(src)


def test_bake_reads_an_animated_parm_even_when_it_matches_now():
    src = _FakeExportParm("/stage/rop/f2", 10.0, kind="Float", time_dependent=True)
    src._keyframes = ("key-at-1", "key-at-10")
    copy_parm = _FakeExportParm("/out/ods_husk_export/rop/f2", 10.0, kind="Float")
    copy_parm._keyframes = ("key-at-1", "key-at-10")

    _bake(copy_parm, src)

    assert copy_parm.set_expression_calls == [_reader(src)]


def test_bake_reads_a_reference_even_when_it_matches_now():
    # The copy's chs("../picture") doesn't resolve and gives "", the same as the HDA's value
    # in the take the copy is set up in. In the take the ROP renders with, the HDA's value
    # can differ, so equal values now prove nothing.
    hda_parm = _FakeExportParm("/out/wrap/picture", "")
    src = _FakeExportParm("/out/wrap/rop/outputimage", 'chs("../picture")', referenced=hda_parm)
    copy_parm = _broken_copy_parm("outputimage")
    assert copy_parm.eval() == src.eval() == ""

    _bake(copy_parm, src)

    assert copy_parm.set_expression_calls == [_reader(src)]
    _assert_untouched(src, hda_parm)


def test_bake_reads_a_node_path_expression_even_when_it_resolves_the_same_now():
    src = _node_path_parm(["/stage/settings"], keyframes=("chsop",))
    src.path.return_value = "/out/wrap/rop/loppath"
    copy_parm = _node_path_parm(["/stage/settings"], keyframes=("chsop",))

    _bake(copy_parm, src)

    copy_parm.set.assert_not_called()
    expression, language = copy_parm.setExpression.call_args[0]
    assert (expression, language) == (
        "\" \".join(n.path() for n in hou.parm('/out/wrap/rop/loppath').evalAsNodes())",
        "python",
    )


def test_bake_reads_a_string_with_a_backtick_expression():
    src = _FakeExportParm("/out/wrap/rop/outputimage", '`chs("../picture")`/beauty.$F4.exr')
    copy_parm = _FakeExportParm(
        "/out/ods_husk_export/rop/outputimage", '`chs("../picture")`/beauty.$F4.exr'
    )

    _bake(copy_parm, src)

    assert copy_parm.set_expression_calls == [_reader(src)]


def test_bake_leaves_a_constant_string_with_variables_alone():
    # $HIP, $OS and $F4 evaluate the same on the copy, which keeps the ROP's name.
    src = _FakeExportParm("/out/rop/outputimage", "$HIP/render/$OS.$F4.exr")
    copy_parm = _FakeExportParm("/out/ods_husk_export/rop/outputimage", "$HIP/render/$OS.$F4.exr")

    _bake(copy_parm, src)

    _assert_untouched(copy_parm)


def test_bake_reads_a_referenced_number_parm():
    hda_parm = _FakeExportParm("/stage/wrap/trange", 1, kind="Float")
    src = _FakeExportParm(
        "/stage/wrap/usdrender_rop1/trange", 'ch("../trange")', referenced=hda_parm, kind="Float"
    )
    copy_parm = _broken_copy_parm("trange", kind="Float")

    _bake(copy_parm, src)

    assert copy_parm.set_expression_calls == [_reader(src)]
    _assert_untouched(src, hda_parm)


def test_bake_leaves_the_artists_expression_and_keyframes_alone():
    final = _FakeExportParm("/stage/wrap/path_layer", "$HIP/render/beauty.usd")
    final._expression = "from pipeline import paths; return paths.render_layer()"
    final._expression_language = "python-sentinel"
    final._keyframes = ("key-at-1", "key-at-10")
    src = _FakeExportParm("/stage/wrap/usdrender_rop1/lopoutput", "", referenced=final)
    copy_parm = _broken_copy_parm("lopoutput")

    _bake(copy_parm, src)

    assert final.expression() == "from pipeline import paths; return paths.render_layer()"
    assert final.expressionLanguage() == "python-sentinel"
    assert final.keyframes() == ("key-at-1", "key-at-10")
    _assert_untouched(src, final)


def test_bake_keeps_a_value_that_already_matches():
    src = _FakeExportParm("/stage/rop/husk_debug", "off")
    copy_parm = _FakeExportParm("/out/ods_husk_export/rop/husk_debug", "off")

    _bake(copy_parm, src)

    assert copy_parm.set_calls == []
    assert copy_parm.set_expression_calls == []


def _node_path_parm(nodes=(), raises=None, keyframes=()):
    """A node-path parm; constant unless ``keyframes`` (an expression or reference) is given."""
    parm = Mock(
        **{
            "isMultiParmParent.return_value": False,
            "isLocked.return_value": False,
            "keyframes.return_value": keyframes,
            "rawValue.return_value": " ".join(nodes),
        }
    )
    parm.parmTemplate.return_value = Mock(
        **{"type.return_value": "String", "stringType.return_value": "NodeReference"}
    )
    if raises is not None:
        parm.evalAsNodes.side_effect = raises
    else:
        parm.evalAsNodes.return_value = [Mock(**{"path.return_value": n}) for n in nodes]
    return parm


@pytest.mark.parametrize(
    "copy_parm",
    [
        _node_path_parm(),
        _node_path_parm(raises=RuntimeError("broken reference")),
        _node_path_parm(raises=TypeError("not a node path")),
    ],
    ids=["resolves-elsewhere", "hou-error", "type-error"],
)
def test_bake_makes_node_paths_absolute(copy_parm):
    src = _node_path_parm(["/stage/wrap/karma_settings"])

    _bake(copy_parm, src)

    copy_parm.deleteAllKeyframes.assert_called_once_with()
    copy_parm.set.assert_called_once_with("/stage/wrap/karma_settings")
    src.set.assert_not_called()


@pytest.mark.parametrize("now", [["/stage/settings"], []], ids=["matches-now", "empty-now"])
def test_bake_reads_a_take_overridden_node_path_during_the_render(now):
    # The render take points loppath elsewhere. The copy's parm is in no take, so a path
    # baked now would keep the current take's value (and an empty one would be skipped).
    src = _node_path_parm(now)
    src.path.return_value = "/out/rop/loppath"
    copy_parm = _node_path_parm(["/stage/settings"])

    _bake(copy_parm, src, read_at_render=True)

    copy_parm.set.assert_not_called()
    copy_parm.setExpression.assert_called_once()
    expression, language = copy_parm.setExpression.call_args[0]
    assert language == "python"
    target = Mock(**{"path.return_value": "/stage/b"})
    during_render = Mock(**{"evalAsNodes.return_value": [target]})
    fake_hou = types.SimpleNamespace(parm={"/out/rop/loppath": during_render}.__getitem__)
    assert eval(expression, {"hou": fake_hou}) == "/stage/b"
    src.set.assert_not_called()


def test_bake_reads_a_take_overridden_value_even_when_it_matches_now():
    src = _FakeExportParm("/out/rop/camera", "/cameras/main")
    copy_parm = _FakeExportParm("/out/ods_husk_export/rop/camera", "/cameras/main")

    _bake(copy_parm, src, read_at_render=True)

    assert copy_parm.set_expression_calls == [_reader(src)]
    _assert_untouched(src)


def test_bake_leaves_the_copy_alone_when_the_artists_node_path_fails():
    src = _node_path_parm(raises=TypeError("not a node path"))
    copy_parm = _node_path_parm()

    _bake(copy_parm, src)

    copy_parm.set.assert_not_called()


def test_bake_skips_buttons_folders_and_multiparm_counts():
    for kind in ("Button", "Folder", "FolderSet", "Label", "Separator", "Data"):
        src = Mock(**{"isMultiParmParent.return_value": False})
        src.parmTemplate.return_value.type.return_value = kind
        copy_parm = Mock()

        _bake(copy_parm, src)

        copy_parm.set.assert_not_called()
        copy_parm.setExpression.assert_not_called()
    count = Mock(**{"isMultiParmParent.return_value": True})
    copy_parm = Mock()

    _bake(copy_parm, count)

    copy_parm.set.assert_not_called()


class _FakeMultiparmNode:
    """A node with multiparm counts; a nested count exists only while its parent count is 1+."""

    def __init__(self, counts, nested):
        self.counts = dict(counts)  # every count parm, by name
        self.nested = nested  # {parent count name: nested count name}
        self.set_calls = []

    def _exists(self, name):
        parent = next((p for p, child in self.nested.items() if child == name), None)
        return name in self.counts and (parent is None or self.counts[parent] >= 1)

    def _count_parm(self, name):
        parm = Mock()
        parm.name.return_value = name
        parm.isMultiParmParent.return_value = True
        parm.parmTemplate.return_value.type.return_value = "Folder"
        parm.evalAsInt.side_effect = lambda: self.counts[name]

        def _set(value):
            self.set_calls.append((name, value))
            self.counts[name] = value

        parm.set.side_effect = _set
        return parm

    def parms(self):
        return [self._count_parm(name) for name in self.counts if self._exists(name)]

    def parm(self, name):
        return self._count_parm(name) if self._exists(name) else None


def test_multiparm_counts_are_baked_before_their_instances_nested_ones_included():
    # Karma's inner ROP: optioncount = ch("../optioncount") evaluates 0 on the copy.
    nested = {"optioncount": "nested1"}
    artist = _FakeMultiparmNode({"optioncount": 1, "nested1": 2}, nested)
    copy = _FakeMultiparmNode({"optioncount": 0, "nested1": 0}, nested)
    patches = _patched_parm_types()

    with patches[0], patches[1], patches[2], patches[3]:
        submitter._ods_bake_multiparm_counts(copy, artist)

    assert copy.set_calls == [("optioncount", 1), ("nested1", 2)]
    assert artist.set_calls == []


_ARTIST_TAKE = object()  # the artist's current take, passed through to the take lookup


def _rop_for_copy(category):
    rop = Mock()
    rop.type.return_value.category.return_value = category
    rop.path.return_value = "/out/usdrender1"
    rop.inputs.return_value = []
    rop.parm.side_effect = lambda name: Mock(name="src_" + name)
    return rop


def _copy_patches(lop_category, out, copy, bake=None, take_parms=frozenset()):
    return (
        patch.object(submitter.hou, "lopNodeTypeCategory", lambda: lop_category, create=True),
        patch.object(submitter.hou, "node", return_value=out),
        patch.object(submitter.hou, "copyNodesTo", return_value=(copy,), create=True),
        patch.object(submitter, "_ods_bake_multiparm_counts", Mock()),
        patch.object(submitter, "_ods_bake_parm", bake or Mock()),
        patch.object(submitter, "_ods_take_overridden_parms", return_value=set(take_parms)),
    )


@pytest.mark.parametrize("lop", [True, False], ids=["lop-rop", "driver-rop"])
def test_export_rop_copy_copies_into_a_temporary_network_under_out(lop):
    lop_category, driver_category = object(), object()
    rop = _rop_for_copy(lop_category if lop else driver_category)
    copy = Mock()
    copy.parms.return_value = [Mock(**{"name.return_value": "lopoutput"})]
    out = Mock()
    baked = []
    patches = _copy_patches(
        lop_category, out, copy, lambda c, s, read_at_render: baked.append((c, s))
    )

    with (
        patches[0],
        patches[1],
        patches[2] as copy_to,
        patches[3] as counts,
        patches[4],
        patches[5],
    ):
        network, result = submitter._ods_export_rop_copy(rop, _ARTIST_TAKE)

    out.createNode.assert_called_once_with("lopnet" if lop else "subnet", "ods_husk_export")
    assert network is out.createNode.return_value
    copy_to.assert_called_once_with([rop], network)
    counts.assert_called_once_with(copy, rop)
    assert result is copy
    assert [c.name() for c, _s in baked] == ["lopoutput"]


@pytest.mark.parametrize(
    "error", [RuntimeError("no copy"), KeyboardInterrupt()], ids=["error", "interrupt"]
)
def test_export_rop_copy_deletes_the_network_when_copying_fails(error):
    rop = _rop_for_copy(object())
    out = Mock()

    with (
        patch.object(submitter.hou, "lopNodeTypeCategory", lambda: None, create=True),
        patch.object(submitter.hou, "node", return_value=out),
        patch.object(submitter.hou, "copyNodesTo", side_effect=error, create=True),
    ):
        with pytest.raises(type(error)):
            submitter._ods_export_rop_copy(rop, _ARTIST_TAKE)

    out.createNode.return_value.destroy.assert_called_once_with()


def test_export_rop_copy_feeds_a_lop_rops_input_through_a_fetch():
    # A LOP ROP without a LOP Path renders its wired input; copyNodesTo drops the wire.
    lop_category = object()
    rop = _rop_for_copy(lop_category)
    rop.inputs.return_value = [Mock(**{"path.return_value": "/stage/karma_settings"})]
    copy = Mock(**{"parms.return_value": []})
    out = Mock()
    network = out.createNode.return_value
    fetch = network.createNode.return_value
    patches = _copy_patches(lop_category, out, copy)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
        submitter._ods_export_rop_copy(rop, _ARTIST_TAKE)

    network.createNode.assert_called_once_with("fetch", "input_stage")
    fetch.parm.assert_called_once_with("loppath")
    fetch.parm.return_value.set.assert_called_once_with("/stage/karma_settings")
    copy.setInput.assert_called_once_with(0, fetch)


def test_export_rop_copy_refuses_a_driver_rop_with_input_rops():
    # rop.render() on the artist's ROP rendered its input ROPs; the copy has no inputs, so
    # a stale cache would go to the farm without the artist noticing.
    rop = _rop_for_copy(object())
    rop.inputs.return_value = [
        Mock(**{"path.return_value": "/out/cache1"}),
        Mock(**{"path.return_value": "/out/sim1"}),
    ]
    copy = Mock(**{"parms.return_value": []})
    out = Mock()
    patches = _copy_patches(object(), out, copy)

    with patches[0], patches[1], patches[2] as copy_to, patches[3], patches[4], patches[5]:
        with pytest.raises(NonValidInputError) as raised:
            submitter._ods_export_rop_copy(rop, _ARTIST_TAKE)

    assert str(raised.value) == (
        "Husk mode doesn't render the input ROPs of /out/usdrender1 (/out/cache1, /out/sim1). "
        "Render them first and then remove the wire, or remove the wire if the render doesn't "
        "need their output."
    )
    out.createNode.assert_not_called()
    copy_to.assert_not_called()


def test_export_rop_copy_reads_the_render_takes_parms_during_the_render():
    rop = _rop_for_copy(object())
    src = {"loppath": Mock(), "f1": Mock()}
    src["loppath"].tuple.return_value.name.return_value = "loppath"
    src["f1"].tuple.return_value.name.return_value = "f"
    rop.parm.side_effect = src.get
    copy = Mock()
    copy.parms.return_value = [Mock(**{"name.return_value": n}) for n in ("loppath", "f1")]
    baked = []
    patches = _copy_patches(
        object(),
        Mock(),
        copy,
        lambda c, s, read_at_render: baked.append((c.name(), read_at_render)),
        take_parms={"loppath"},
    )

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5] as takes:
        submitter._ods_export_rop_copy(rop, _ARTIST_TAKE)

    takes.assert_called_once_with(rop, _ARTIST_TAKE)
    assert baked == [("loppath", True), ("f1", False)]


def _take_overrides(take_value, artist_take):
    main = _FakeTake("Main")
    render = _FakeTake("Render", main, [("/out/rop", "loppath"), ("/stage/other", "loppath")])
    child = _FakeTake("RenderChild", render, [("/out/rop", "camera")])
    work = _FakeTake("Work", main, [("/out/rop", "f")])
    takes = {t.name(): t for t in (main, render, child, work)}
    rop = Mock()
    rop.path.return_value = "/out/rop"
    take_parm = None if take_value is None else Mock(**{"evalAsString.return_value": take_value})
    rop.parm.side_effect = lambda name: take_parm if name == "take" else None
    fake_takes = types.SimpleNamespace(findTake=takes.get)
    with patch.object(submitter.hou, "takes", fake_takes, create=True):
        render_take = submitter._ods_render_take(rop, takes[artist_take])
        return submitter._ods_take_overridden_parms(rop, render_take)


@pytest.mark.parametrize(
    "take_value, artist_take, expected",
    [
        ("Render", "Main", {"loppath"}),
        ("RenderChild", "Main", {"loppath", "camera"}),
        ("Render", "Work", {"loppath"}),
        ("Main", "Work", set()),
        ("_current_", "Work", {"f"}),
        ("_current_", "Main", set()),
        ("Missing", "Main", set()),
        (None, "Work", {"f"}),
    ],
    ids=[
        "render-take",
        "inherits-the-parent-take",
        "render-take-while-the-artist-is-in-another",
        "renders-main",
        "renders-the-artists-take",
        "renders-the-artists-main-take",
        "missing-take",
        "no-take-parm-renders-the-current-take",
    ],
)
def test_take_overridden_parms_lists_the_rops_parms_its_render_take_sets(
    take_value, artist_take, expected
):
    assert _take_overrides(take_value, artist_take) == expected


def test_export_never_writes_the_artists_rop_or_hda(tmp_path):
    # The real copy, bake and export, with fake parms that model channel references. The
    # artist's ROP references a locked wrapper HDA; the copy's parms still hold the copied
    # references (absolute here, so they still resolve on the copy).
    hda = {
        name: _FakeExportParm("/stage/wrap/" + name, value)
        for name, value in (("path_layer", "$HIP/render/beauty.usd"), ("debug", "off"))
    }
    names = (
        "savetodirectory_directory",
        "enableoutputprocessor_savetodirectory",
        "husk_debug",
        "allframesatonce",
        "rendercommand",
        "lopoutput",
    )
    refs = {"savetodirectory_directory": "path_layer", "husk_debug": "debug"}

    def _parms(root):
        return {
            n: _FakeExportParm(f"{root}/{n}", "", referenced=hda[refs[n]] if n in refs else None)
            for n in names
        }

    artist_parms = _parms("/stage/wrap/usdrender_rop1")
    copy_parms = _parms("/out/ods_husk_export/usdrender_rop1")

    def _node(parms, name):
        node = Mock()
        node.name.return_value = name
        node.path.return_value = "/x/" + name
        node.parm.side_effect = parms.get
        node.parms.return_value = list(parms.values())
        node.inputs.return_value = []
        return node

    artist = _node(artist_parms, "usdrender_rop1")
    copy = _node(copy_parms, "usdrender_rop1")
    op_failed = type("OperationFailed", (Exception,), {})

    def _fake_render(**_kwargs):
        export_dir = Path(copy_parms["savetodirectory_directory"].eval())
        (export_dir / "__render__.usd").write_text("#usda 1.0\n", encoding="utf-8")
        raise op_failed("blanked rendercommand")

    copy.render.side_effect = _fake_render
    out = Mock()
    nodes = {"/stage/wrap/usdrender_rop1": artist, "/out": out}
    patches = _patched_parm_types()

    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(submitter.hou, "node", side_effect=nodes.get),
        patch.object(
            submitter.hou,
            "getenv",
            side_effect=lambda k: str(tmp_path) if k == "HIP" else "",
            create=True,
        ),
        patch.object(submitter.hou, "OperationFailed", op_failed, create=True),
        patch.object(submitter.hou, "lopNodeTypeCategory", lambda: object(), create=True),
        patch.object(submitter.hou, "copyNodesTo", return_value=(copy,), create=True),
        patch.object(submitter.hou, "takes", _FakeTakes(), create=True),
    ):
        usd_path = _ods_export_render_usd("/stage/wrap/usdrender_rop1", frame_range=(1, 3, 1))

    assert Path(usd_path).is_file()
    _assert_untouched(*artist_parms.values(), *hda.values())
    assert hda["path_layer"].rawValue() == "$HIP/render/beauty.usd"
    out.createNode.return_value.destroy.assert_called_once_with()
    submitter.hou.undos.disabler.assert_called_once_with()


class _TakeValueParm(_FakeExportParm):
    """An HDA parm whose value depends on the current take (``values`` by take name)."""

    def __init__(self, path, values, takes):
        super().__init__(path, values["Main"])
        self._values = values
        self._takes = takes

    def eval(self):
        return self._values.get(self._takes.current.name(), self._values["Main"])


@pytest.mark.parametrize(
    "artist_take, rop_take",
    [("Work", "_current_"), ("Main", "Work")],
    ids=["artist-in-the-take", "rop-renders-the-take"],
)
def test_export_copy_renders_with_a_takes_override_of_an_hda_parm(tmp_path, artist_take, rop_take):
    # A take changes the wrapper HDA's parms (it can't change parms inside a locked HDA).
    # The ROP reads them through references that don't resolve on the copy. The real copy,
    # bake and export; the fake render switches to the ROP's render take like Houdini does.
    takes = _FakeTakes(current=artist_take)
    hda = {
        # Main's value is what the copy's broken reference gives (""), so comparing values
        # in Main can't show that they differ in the take.
        "picture": _TakeValueParm(
            "/out/wrap/picture", {"Main": "", "Work": "/render/work.$F4.exr"}, takes
        ),
        "lop_path": _TakeValueParm(
            "/out/wrap/lop_path", {"Main": "/stage/main", "Work": "/stage/work"}, takes
        ),
    }
    names = (
        "savetodirectory_directory",
        "enableoutputprocessor_savetodirectory",
        "husk_debug",
        "allframesatonce",
        "rendercommand",
        "lopoutput",
    )
    rop_path = "/out/wrap/usdrender_rop1"
    artist_parms = {n: _FakeExportParm(f"{rop_path}/{n}", "") for n in names}
    artist_parms["outputimage"] = _FakeExportParm(
        f"{rop_path}/outputimage", 'chs("../picture")', referenced=hda["picture"]
    )
    artist_parms["loppath"] = _FakeExportParm(
        f"{rop_path}/loppath",
        'chsop("../lop_path")',
        referenced=hda["lop_path"],
        string_type="NodeReference",
    )
    artist_parms["take"] = _FakeExportParm(f"{rop_path}/take", rop_take)
    copy_parms = {n: _FakeExportParm(f"/out/ods_husk_export/usdrender_rop1/{n}", "") for n in names}
    copy_parms["outputimage"] = _broken_copy_parm("outputimage")
    copy_parms["loppath"] = _broken_copy_parm("loppath", string_type="NodeReference")
    copy_parms["take"] = _FakeExportParm("/out/ods_husk_export/usdrender_rop1/take", rop_take)

    def _node(parms, path):
        node = Mock()
        node.name.return_value = "usdrender_rop1"
        node.path.return_value = path
        node.parm.side_effect = parms.get
        node.parms.return_value = list(parms.values())
        node.inputs.return_value = []
        return node

    artist = _node(artist_parms, rop_path)
    copy = _node(copy_parms, "/out/ods_husk_export/usdrender_rop1")
    op_failed = type("OperationFailed", (Exception,), {})
    seen = {}

    def _fake_render(**_kwargs):
        take_name = copy_parms["take"].eval()
        previous = takes.current
        if take_name != "_current_":
            takes.current = takes.findTake(take_name)
        try:
            artist_by_path = {p.path(): p for p in artist_parms.values()}
            for name in ("outputimage", "loppath"):
                parm = copy_parms[name]
                seen[name] = (
                    _run_reader(parm.expression(), artist_by_path, 1)
                    if parm.set_expression_calls
                    else parm.eval()
                )
            seen["take"] = takes.current.name()
        finally:
            takes.current = previous
        export_dir = Path(copy_parms["savetodirectory_directory"].eval())
        (export_dir / "__render__.usd").write_text("#usda 1.0\n", encoding="utf-8")
        raise op_failed("blanked rendercommand")

    copy.render.side_effect = _fake_render
    out = Mock()
    nodes = {rop_path: artist, "/out": out}
    patches = _patched_parm_types()

    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patch.object(submitter.hou, "node", side_effect=nodes.get),
        patch.object(
            submitter.hou,
            "getenv",
            side_effect=lambda k: str(tmp_path) if k == "HIP" else "",
            create=True,
        ),
        patch.object(submitter.hou, "OperationFailed", op_failed, create=True),
        patch.object(submitter.hou, "lopNodeTypeCategory", lambda: object(), create=True),
        patch.object(submitter.hou, "copyNodesTo", return_value=(copy,), create=True),
        patch.object(submitter.hou, "takes", takes, create=True),
    ):
        _ods_export_render_usd(rop_path, frame_range=(1, 1, 1))

    assert seen == {"outputimage": "/render/work.$F4.exr", "loppath": "/stage/work", "take": "Work"}
    assert takes.current.name() == artist_take
    _assert_untouched(*artist_parms.values(), *hda.values())
