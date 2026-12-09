"""A transparent, click-through diagnostic grid over a Dofus content rect.

This is deliberately an AppKit overlay, not a capture or image-analysis path:
the game remains visible and interactive underneath it, and Screen Recording is
not requested.
"""
from __future__ import annotations

from typing import Any

import AppKit
import objc


def _flip(height: float, x: float, y: float) -> tuple[float, float]:
    return float(x), float(height - y)


class _GridView(AppKit.NSView):
    def initWithModel_(self, model: dict[str, Any]):
        self = objc.super(_GridView, self).initWithFrame_(AppKit.NSMakeRect(0, 0, model["width"], model["height"]))
        if self is None:
            return None
        self.model = model
        return self

    def updateModel_(self, model: dict[str, Any]) -> None:
        self.model = model
        self.setNeedsDisplay_(True)

    def drawRect_(self, rect) -> None:
        model = self.model
        height = float(self.bounds().size.height)
        AppKit.NSColor.clearColor().set()
        AppKit.NSRectFill(rect)
        grid_colour = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.20, 0.85, 1.0, 0.42)
        grid_colour.set()
        for diamond in model.get("diamonds", ()):
            path = AppKit.NSBezierPath.bezierPath()
            first = True
            for x, y in diamond:
                point = AppKit.NSMakePoint(*_flip(height, x, y))
                if first:
                    path.moveToPoint_(point); first = False
                else:
                    path.lineToPoint_(point)
            path.closePath()
            path.setLineWidth_(0.55)
            path.stroke()
        for sample in model.get("samples", ()):
            x, y = _flip(height, sample["x"], sample["y"])
            colour = (AppKit.NSColor.systemGreenColor() if sample.get("state") == "accepted"
                      else AppKit.NSColor.systemRedColor())
            colour.set()
            AppKit.NSBezierPath.bezierPathWithOvalInRect_(AppKit.NSMakeRect(x - 3, y - 3, 6, 6)).fill()


class GridOverlay:
    def __init__(self) -> None:
        self.panel: AppKit.NSPanel | None = None
        self.view: _GridView | None = None

    @staticmethod
    def _appkit_frame(x: float, y: float, width: float, height: float):
        # CGWindow/CGEvent use top-left origin.  Dofus runs on the primary
        # display in our supported layout; AppKit's primary screen is
        # bottom-left based.
        screen = AppKit.NSScreen.mainScreen()
        if screen is None:
            raise RuntimeError("no active macOS screen for calibration overlay")
        screen_height = float(screen.frame().size.height)
        return AppKit.NSMakeRect(float(x), screen_height - float(y) - float(height), float(width), float(height))

    def show(self, x: float, y: float, width: float, height: float,
             diamonds: list[list[tuple[float, float]]], samples: list[dict[str, Any]]) -> None:
        model = {"width": float(width), "height": float(height), "diamonds": diamonds, "samples": samples}
        frame = self._appkit_frame(x, y, width, height)
        if self.panel is None:
            self.panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                frame, AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
            self.panel.setOpaque_(False)
            self.panel.setBackgroundColor_(AppKit.NSColor.clearColor())
            self.panel.setHasShadow_(False)
            self.panel.setIgnoresMouseEvents_(True)
            self.panel.setLevel_(AppKit.NSFloatingWindowLevel)
            self.panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
            self.view = _GridView.alloc().initWithModel_(model)
            self.panel.setContentView_(self.view)
        else:
            self.panel.setFrame_display_(frame, True)
            assert self.view is not None
            self.view.updateModel_(model)
        self.panel.orderFrontRegardless()

    def hide(self) -> None:
        if self.panel is not None:
            self.panel.orderOut_(None)
