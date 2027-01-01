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

"""The `qiskit-dependents.md` page: who depends on Qiskit, and how"""

import mkdocs_gen_files
from packaging.version import InvalidVersion, Version

from ecosystem.docs import cell
from ecosystem.docs.metrics_chart import MonthlyChange
from ecosystem.metrics import MetricsStorage
from ecosystem.qiskit_requirement import QiskitReleases


class QiskitDependentsPage:
    """Qiskit's dependents as deps.dev counts them, and the paths of the indirect ones"""

    FILENAME = "qiskit-dependents.md"

    def __init__(self, metrics: MetricsStorage, members: set[str] = frozenset()):
        """
        Args:
            metrics: the `resources/metrics/` files.
            members: the PyPI names that have a page of their own, to link them.
        """
        self.metrics = metrics
        self.members = members

    @property
    def series(self) -> list[dict]:
        """Qiskit's weekly counts, oldest first"""
        return self.metrics.dependents["pypi"].series(
            QiskitReleases.MEMBER, QiskitReleases.PACKAGE
        )

    def link(self, name: str) -> str:
        """A package, linked to its page here if it has one, or to PyPI"""
        if name in self.members:
            return f"[{cell(name)}](pypi/{name}.md)"
        return f"[{cell(name)}](https://pypi.org/project/{name}/)"

    def step(self, text: str) -> str:
        """One step of a stored path, `name version (requirement)`, with the name linked.

        The step into Qiskit is marked when it is an older Qiskit than the newest release.
        """
        name, _, rest = text.partition(" ")
        step = f"{self.link(name)} {cell(rest)}"
        if name == QiskitReleases.PACKAGE and self.is_older(rest.partition(" ")[0]):
            step += f' {self.OLDER}{{ title="Older than Qiskit {self.latest}" }}'
        return step

    #: the mark of a step into an older Qiskit than the newest release
    OLDER = ":material-history:"

    @property
    def latest(self) -> str | None:
        """The newest Qiskit release, from `releases.csv`"""
        return QiskitReleases.latest()

    def is_older(self, version: str) -> bool:
        """Whether that Qiskit is older than the newest release"""
        try:
            return bool(self.latest) and Version(version) < Version(self.latest)
        except InvalidVersion:
            return False

    def held_back(self) -> set[str]:
        """The direct dependents no release of which resolves to the newest Qiskit"""
        rows = self.metrics.qiskit_dependents.read()
        return {row["dependent"] for row in rows if row["kind"] == "direct"}

    def summary(self) -> list[str]:
        """The latest counts, and the chart of what they grew each month"""
        if not self.series:
            return ["deps.dev has not been sampled yet.", ""]
        last = self.series[-1]
        held_back = len(self.held_back())
        lines = [
            f"On {last['date']}, **{int(last['direct']):,}** packages on PyPI depend on "
            "`qiskit` directly"
            + (
                f" (**{held_back:,}** of them on an older Qiskit only)"
                if held_back
                else ""
            )
            + f", and **{int(last['indirect']):,}** only through other packages.",
            "",
        ]
        dependents = self.metrics.dependents["pypi"]
        chart = MonthlyChange.stacked(
            dependents,
            self.series,
            {"direct": "direct", "indirect": "indirect"},
            title="New dependent packages per month",
            unit="new dependents",
        )
        return lines + chart.lines()

    TABLES = {
        "direct": (
            "Direct dependents on an older Qiskit",
            "deps.dev names only a hundred of the direct dependents of the newest Qiskit. "
            "These are the ones no release of which resolves to it, held back by their "
            "own requirement or by another dependency's: the newest version of each that "
            "deps.dev resolves, and the Qiskit that one gets.",
        ),
        "indirect": (
            "Indirect dependents",
            "The shortest paths from the newest version of each that reaches Qiskit, as "
            "deps.dev resolves it, with the requirement of every step in parentheses.",
        ),
    }

    def table(self, kind: str) -> list[str]:
        """A row per dependent of that kind: the Qiskit it resolves to, and the path"""
        rows = [r for r in self.metrics.qiskit_dependents.read() if r["kind"] == kind]
        if not rows:
            return []
        paths = {}
        for row in rows:
            key = (row["dependent"], row["version"], row["qiskit_version"])
            paths.setdefault(key, []).append(row["path"])
        title, intro = self.TABLES[kind]
        if self.latest:
            intro += f" {self.OLDER} marks a Qiskit older than {self.latest}."
        lines = [
            f"## {title}",
            "",
            intro,
            "",
            "| Package | Version | Qiskit | Path |",
            "|:--|:--|:--|:--|",
        ]
        for (name, version, qiskit_version), its_paths in paths.items():
            through = "<br>".join(
                " → ".join(self.step(step) for step in path.split(" > "))
                for path in its_paths
            )
            lines.append(
                f"| {self.link(name)} | {cell(version)} | {cell(qiskit_version)} "
                f"| {through} |"
            )
        return lines + [""]

    def lines(self) -> list[str]:
        """The whole page"""
        return [
            "# Qiskit dependents",
            "",
            "The packages on PyPI that depend on `qiskit`, as "
            "[deps.dev](https://deps.dev/pypi/qiskit) resolves them, sampled weekly. A "
            "package counts once, whatever versions of it depend on whatever versions of "
            "Qiskit. deps.dev resolves a plain install, so a package that gets Qiskit "
            "only through an extra (`pip install something[qiskit]`) is not here.",
            "",
            *self.summary(),
            *self.table("direct"),
            *self.table("indirect"),
        ]

    def write_page(self):
        """Writes the page through `mkdocs_gen_files`"""
        with mkdocs_gen_files.open(self.FILENAME, "w") as page:
            page.write("\n".join(self.lines()))
