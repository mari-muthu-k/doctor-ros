"""Patient chart: a second, medical-chart style report next to ``report.html``."""

from doctor_ros.chart.collect import collect_chart
from doctor_ros.chart.render import render_chart

__all__ = ["collect_chart", "render_chart"]
