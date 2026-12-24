"""Shared interactive plots for the desktop."""

import os
from pathlib import Path

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties

COLORS = (
    "#52e0c4",
    "#ffbb65",
    "#72b7ff",
    "#ed8fb9",
    "#c3a6ff",
    "#bbdc78",
    "#ef8974",
    "#aae1fa",
)
FONT = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc"


def font():
    return (
        FontProperties(fname=str(FONT), size=9)
        if FONT.exists()
        else FontProperties(size=9)
    )


class Plot(FigureCanvasQTAgg):
    def __init__(self):
        super().__init__(Figure(figsize=(6, 2.4), dpi=100, facecolor="#14232f"))
        self.setMinimumHeight(165)
        self.mpl_connect("motion_notify_event", self.hover)
        self._map = None
        self.series = []
        self.ax = None
        self.mpl_connect("scroll_event", self.zoom)
        self.mpl_connect("button_press_event", self.restore)

    def zoom(self, event):
        if (
            event.inaxes is not self.ax
            or self.ax is None
            or event.xdata is None
            or not (self.series or self._map is not None)
        ):
            return
        scale = 0.8 if event.step > 0 else 1.25
        for value, limits, set_limits in [
            (event.xdata, self.ax.get_xlim(), self.ax.set_xlim),
            (event.ydata, self.ax.get_ylim(), self.ax.set_ylim),
        ]:
            set_limits([value + (boundary - value) * scale for boundary in limits])
        self.draw_idle()

    def restore(self, event):
        if event.dblclick and self.ax and (self.series or self._map is not None):
            self.ax.autoscale(enable=True, axis="both")
            self.draw_idle()

    def hover(self, event):
        if event.inaxes is not self.ax or self.ax is None or event.xdata is None:
            self.setToolTip("")
            return
        if self._map is not None:
            x, y, z = self._map
            i, j = np.abs(x - event.xdata).argmin(), np.abs(y - event.ydata).argmin()
            text = f"X  {x[i]:.5g} mm     Y  {y[j]:.5g} mm\n{z[j, i]:.6g} W/mm²"
        else:
            text = "\n".join(
                f"{name}   {x[i]:.5g} mm   {y[i]:.5g} {self.unit}"
                for name, x, y in self.series
                for i in [np.abs(x - event.xdata).argmin()]
            )
        self.setToolTip(text + "\n滚轮缩放，双击复位")

    def reset(self):
        self.figure.clear()
        self.series = []
        self._map = None
        self.ax = ax = self.figure.add_subplot()
        ax.set_facecolor("#14232f")
        ax.tick_params(colors="#afc6d9", labelsize=9, length=0, pad=6)
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.yaxis.offsetText.set_color("#afc6d9")
        return ax

    def heat(self, g, equal=False):
        ax = self.reset()
        self._map = g
        ax.set_aspect("equal" if equal else "auto", adjustable="box")
        self.figure.subplots_adjust(0.092, 0.22, 0.965, 0.93)
        mesh = ax.pcolormesh(*g, shading="nearest", cmap="inferno", vmin=0)
        bar = self.figure.colorbar(mesh, ax=ax, pad=0.025, aspect=17, fraction=0.085)
        bar.ax.tick_params(colors="#c4d7e7", labelsize=8, length=0)
        bar.ax.yaxis.offsetText.set_color("#c4d7e7")
        bar.outline.set_visible(False)
        bar.set_label("W/mm²", color="#c4d7e7", fontsize=9)
        ax.set_xlabel("X / mm", color="#afc6d9", fontsize=9)
        ax.set_ylabel("Y / mm", color="#afc6d9", fontsize=9)
        self.draw_idle()

    def empty(self, message):
        ax = self.reset()
        ax.set_axis_off()
        ax.text(
            0.5,
            0.5,
            message,
            ha="center",
            va="center",
            color="#9eb9cd",
            fontproperties=font(),
        )
        self.draw_idle()

    def curves(self, series, unit, trend=False):
        ax = self.reset()
        self.unit = unit
        self.series = series
        self.figure.subplots_adjust(0.092, 0.21, 0.735, 0.92)
        ax.grid(color="#294050", lw=0.6)
        ax.set_ylabel(unit, color="#afc6d9", fontsize=9)
        ax.set_xlabel("OFHC / mm" if trend else "X / mm", color="#afc6d9", fontsize=9)
        for i, (name, x, y) in enumerate(series):
            ax.plot(
                x,
                y,
                color=COLORS[i % len(COLORS)],
                lw=1.7,
                label=name,
                marker="o" if trend else None,
                ms=4,
            )
        ax.legend(
            loc="center left",
            bbox_to_anchor=(1, 0.5),
            frameon=False,
            labelcolor="#c4d7e7",
            prop=font(),
            handlelength=1.4,
        )
        self.draw_idle()
