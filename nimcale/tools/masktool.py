# SPDX-License-Identifier: GPL-3.0-or-later
"""State of the cutout mask editor: the edit layer (see core/maskedit.py) plus the tool settings."""
import numpy as np

from nimcale.core import maskedit


class MaskTool:
    def __init__(self):
        self.layer = None          # uint8 (h, w) source-space layer (0 auto / 1 keep / 2 remove), or None
        self.rev = 0               # bumped whenever the committed layer changes (pipeline cache key)
        self.live = 0              # bumped while painting (overlay refresh only)
        self.tool = "brush"        # brush | wand
        self.action = "remove"     # brush / wand action: keep | remove | restore
        self.radius = 0.025        # brush radius, fraction of the plate's longest side
        self.tolerance = 0.12      # magic wand tolerance (0..1)
        self.contiguous = True     # wand: only the connected area (off = colour range over the whole image)
        self.wand_src = "texture"  # texture | height
        self.op_px = 3.0           # grow / shrink / smooth amount (working pixels)
        self.overlay = True
        self.opacity = 0.55
        self.stroking = False
        self.last = None

    def reset(self):
        self.layer = None
        self.rev += 1

    def has_edits(self):
        return maskedit.has_edits(self.layer)

    def set_layer(self, layer):
        self.layer = layer if maskedit.has_edits(layer) else None
        self.rev += 1

    # ------------------------------------------------------------------ brush strokes
    def begin(self, shape):
        """Start a stroke (copy-on-write: undo snapshots keep the previous layer)."""
        if self.layer is None:
            self.layer = np.zeros(shape, np.uint8)
        else:
            self.layer = maskedit.fit_layer(self.layer, shape).copy()
        self.stroking = True
        self.last = None

    def stroke_to(self, x, y, r_px, action=None):
        code = maskedit.ACTION_CODE[action or self.action]
        a = self.last if self.last is not None else (x, y)
        maskedit.stamp_segment(self.layer, a, (x, y), r_px, code)
        self.last = (x, y)
        self.live += 1

    def end(self):
        self.stroking = False
        self.last = None
        if not maskedit.has_edits(self.layer):
            self.layer = None
        self.rev += 1
