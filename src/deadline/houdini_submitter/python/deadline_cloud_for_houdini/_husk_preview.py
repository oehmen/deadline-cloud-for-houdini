# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import hou


HuskExportKey = tuple[str, str, tuple[int, int, int]]


def _file_stamp(path: str) -> tuple[int, int]:
    stat = Path(path).stat()
    return stat.st_mtime_ns, stat.st_size


class HuskExportPreview:
    """Keep a single-use USD export while its Houdini scene and files are current."""

    def __init__(self, on_stale: Callable[[], None]):
        self._on_stale = on_stale
        self._exports: dict[HuskExportKey, str] = {}
        self._stamps: dict[str, tuple[int, int]] = {}
        self._context: tuple = ()
        self._nodes: list[hou.OpNode] = []
        self._events: tuple = ()
        self._watching_hip = False
        self._watching_context_options = False
        self._ignore_unchanged_writes = None
        self._valid = False

    @staticmethod
    def _scene_context(rop: hou.OpNode) -> tuple:
        return (
            rop.sessionId(),
            hou.hipFile.path(),
            hou.getenv("HIP"),
            hou.getenv("JOB"),
            hou.time(),
            hou.fps(),
            hou.playbar.frameRange(),
            hou.takes.currentTake().name(),
        )

    def watch(self, rop: hou.OpNode, exports: dict[HuskExportKey, str]) -> None:
        """Arm scene-change callbacks after the export has restored the ROP parameters."""
        self.clear()
        try:
            event = hou.nodeEventType
            self._events = (
                event.BeingDeleted,
                event.NameChanged,
                event.InputRewired,
                event.FlagChanged,
                event.ParmTupleChanged,
                event.ParmTupleAnimated,
                event.ParmTupleChannelChanged,
                event.ParmTupleLockChanged,
                event.SpareParmTemplatesChanged,
                event.CustomDataChanged,
                event.ChildCreated,
                event.ChildDeleted,
                event.ChildReordered,
                event.IndirectInputCreated,
                event.IndirectInputRewired,
                event.IndirectInputDeleted,
            )
            self._stamps = {path: _file_stamp(path) for path in exports.values()}
            self._context = self._scene_context(rop)
            root = hou.node("/")
            # Solaris expressions and references may read outside the wired ROP network.
            for node in (root, *root.allSubChildren(recurse_in_locked_nodes=False)):
                if isinstance(node, hou.OpNode):
                    node.addEventCallback(self._events, self._scene_edited)
                    self._nodes.append(node)
            hou.hipFile.addEventCallback(self._hip_changed)
            self._watching_hip = True
            # Global Solaris context options can change the cook without a node edit.
            hou.addContextOptionChangeCallback(self.invalidate)
            self._watching_context_options = True
        except Exception as exc:
            # Not being able to watch the scene only costs the reuse. The scan result stays on
            # screen, and the bundle build exports again. This includes a Houdini build that
            # lacks one of the callback APIs above.
            print(f"ODS: could not watch the scene, so the scanned USD will not be reused: {exc}")
            self.clear()
            return
        self._exports = exports
        self._valid = True

    def invalidate(self, *_args) -> None:
        if self._valid:
            self._valid = False
            self._on_stale()

    def _scene_edited(self, node, event_type, **_kwargs) -> None:
        if (
            node == self._ignore_unchanged_writes
            and event_type == hou.nodeEventType.ParmTupleChanged
        ):
            return
        self.invalidate()

    def _hip_changed(self, event_type, **_kwargs) -> None:
        hip_event = hou.hipFileEventType
        if event_type in (hip_event.BeforeClear, hip_event.BeforeLoad, hip_event.BeforeMerge):
            self.invalidate()
        elif event_type == hip_event.AfterSave and hou.hipFile.path() != self._context[1]:
            self.invalidate()

    @staticmethod
    def _parm_state(rop: hou.OpNode) -> tuple:
        return tuple(
            (parm.name(), parm.rawValue(), tuple(key.asCode() for key in parm.keyframes()))
            for parm in rop.parms()
        )

    def persist_settings(self, rop: hou.OpNode, write: Callable[[], None]) -> None:
        """Let a submitter write its settings without invalidating on identical parm writes."""
        if not self._valid:
            write()
            return

        try:
            before = self._parm_state(rop)
        except hou.Error:
            self.invalidate()
            write()
            return

        self._ignore_unchanged_writes = rop
        try:
            write()
        finally:
            self._ignore_unchanged_writes = None
            try:
                if before != self._parm_state(rop):
                    self.invalidate()
            except hou.Error:
                self.invalidate()

    def take_exports(self, rop: hou.OpNode) -> dict[HuskExportKey, str]:
        """Return the exports once if the ROP, scene context, and files still match."""
        try:
            if (
                self._valid
                and self._context == self._scene_context(rop)
                and all(_file_stamp(path) == stamp for path, stamp in self._stamps.items())
            ):
                return self._exports
            self.invalidate()
            return {}
        except (OSError, hou.Error):
            self.invalidate()
            return {}
        finally:
            self.clear()

    def clear(self) -> None:
        """Drop the preview and remove only its own Houdini callbacks."""
        self._valid = False
        self._exports = {}
        self._stamps = {}
        self._context = ()
        # Houdini raises hou.OperationFailed when a callback is no longer registered. This runs
        # from take_exports(), so a failure here must not abort the bundle build.
        if self._watching_context_options:
            self._watching_context_options = False
            try:
                hou.removeContextOptionChangeCallback(self.invalidate)
            except hou.Error:
                pass
        if self._watching_hip:
            self._watching_hip = False
            try:
                hou.hipFile.removeEventCallback(self._hip_changed)
            except hou.Error:
                pass
        for node in self._nodes:
            try:
                node.removeEventCallback(self._events, self._scene_edited)
            except hou.Error:
                # Deleting a node also removes its callbacks.
                pass
        self._nodes.clear()
