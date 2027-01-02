# This code is part of Qiskit.
#
# (C) Copyright IBM 2026.
#
# This code is licensed under the Apache License, Version 2.0. You may
# obtain a copy of this license in the LICENSE.txt file in the root directory
# of this source tree or at https://www.apache.org/licenses/LICENSE-2.0.
#
# Any modifications or derivative works of this code must retain this
# copyright notice, and modified files need to carry a notice indicating
# that they have been altered from the originals.


"""Pages in https://qiskit.github.io/ecosystem/pypi/<package-name>"""

from datetime import date
from statistics import StatisticsError, correlation

from ecosystem.docs.metrics_chart import MetricsChart
from ecosystem.docs import command_block
from ecosystem.docs.card import (
    ProjectSummaryCard,
    PypiPackageCard,
    qiskit_compatibility,
)
from .project_page import ProjectPage


class DownloadsChart(MetricsChart):
    """A line per source, broken where a source has no sample for a while.

    Held across a hole (like a window pepy has no data for), a step line would draw a
    number nobody measured.
    """

    #: samples further apart than this are not joined
    MAX_GAP_DAYS = 31

    def spec(self) -> dict:
        previous = {}
        segment = {}
        for point in sorted(self.points, key=lambda p: p["date"]):
            series = point.get("series")
            day = date.fromisoformat(point["date"])
            if series in previous and (day - previous[series]).days > self.MAX_GAP_DAYS:
                segment[series] = segment.get(series, 0) + 1
            previous[series] = day
            point["segment"] = f"{series} {segment.get(series, 0)}"
        spec = super().spec()
        spec["layer"][0]["encoding"]["detail"] = {"field": "segment", "type": "nominal"}
        return spec


class PypiPage(ProjectPage):
    """represents a markdown file in docs/pypi/"""

    def __init__(self, package, project, filename):
        """each of the files in docs/pypi/*.md"""
        super().__init__(project, filename)
        self.package = package

    def generate_all_lines(self):
        """Returns all the docs/p/<uuid>.md lines"""
        lines = []
        lines += self.front_matter()
        lines += self.title(self.package.package_name) + [""]
        lines += self.description() + [""]
        lines += self.general_summary()
        lines += self.over_time()
        lines += qiskit_compatibility(self.package, heading=True)
        # lines += self.checkups()
        return lines

    #: (pypistats column, pepy column, title): the same window from both sources
    DOWNLOADS = (
        (
            "last_month_downloads",
            "pepy_%slast_month_downloads",
            "Downloads, last month",
        ),
        (
            "last_180_days_downloads",
            "pepy_%slast_180_days_downloads",
            "Downloads, last 180 days",
        ),
    )

    def charts(self):
        """The time graphs of this package, out of `metrics/pypi.csv`"""
        rows = self.metrics.files["pypi"].series(
            self.project.name_id, self.package.package_name
        )
        charts = []
        for pypistats, pepy, title in self.DOWNLOADS:
            chart = DownloadsChart(title=title, unit="downloads")
            chart.add(rows, pypistats, "pypistats")
            chart.add(rows, pepy % "", "pepy.tech, without CI")
            chart.add(rows, pepy % "ci_", "pepy.tech, with CI")
            chart.subtitle = self.agreement(rows, pypistats, pepy)
            chart.releases = self.metrics.releases.releases(
                self.project.name_id, "pypi", self.package.package_name
            )
            charts.append(chart)
        if self.project.github:
            # GitHub counts dependents per repository, so this is the project's
            charts.append(self.dependents_chart())
        return [chart for chart in charts if not chart.is_empty]

    @staticmethod
    def correlation(rows, column, other):
        """(r, samples) of two columns, on the rows with both; None when it cannot be told"""
        pairs = [
            (int(row[column]), int(row[other]))
            for row in rows
            if row.get(column) not in (None, "") and row.get(other) not in (None, "")
        ]
        if len(pairs) < 3:
            return None
        try:
            return correlation(*zip(*pairs)), len(pairs)
        except StatisticsError:  # one of them never changed
            return None

    def agreement(self, rows, pypistats, pepy):
        """How each pepy series moves with pypistats, on the days both have a number"""
        parts = []
        for label, column in (("without CI", pepy % ""), ("with CI", pepy % "ci_")):
            found = self.correlation(rows, pypistats, column)
            if found:
                parts.append(f"{found[0]:.2f} {label}")
        return "r with pypistats: " + ", ".join(parts) if parts else None

    def general_summary(self):
        return (
            ['<div class="grid cards" markdown>', ""]
            + self.pypi_card()
            + self.project_card()
            + ["</div>"]
        )

    def description(self):
        """package summary, pip install command and the PyPI project page"""
        lines = []
        if self.package.description:
            lines += [f"> {self.package.description}", ""]
        lines += command_block(f"pip install {self.package.package_name}")
        lines += ["", f":simple-pypi: [{self.pypi_url}]({self.pypi_url})"]
        return lines

    @property
    def pypi_url(self):
        """The PyPI project page of the package.

        `self.package.url` comes from PyPI itself, but a package that was never fetched (or
        does not exist anymore) has none, and the URL is a function of the name anyway.
        """
        return (
            self.package.url or f"https://pypi.org/project/{self.package.package_name}/"
        )

    def pypi_card(self):
        """Python pacakge"""
        card = PypiPackageCard.from_pypi_data(self.package)
        card.title = None
        return card.generate()

    def project_card(self):
        """Project summary, with project name in the title"""
        card = ProjectSummaryCard.from_project(self.project)
        card.body_lines = [
            f":material-code-tags: **Project** [{self.project.name}]"
            f"(../p/{self.project.short_uuid}.md)",
            "",
        ] + card.body_lines
        return card.generate()
