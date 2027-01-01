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

"""Tests for the `qiskit-dependents.md` page"""

import shutil
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from ecosystem.docs.qiskit_dependents_page import QiskitDependentsPage
from ecosystem.metrics import MetricsStorage
from ecosystem.qiskit_requirement import QiskitReleases


class TestQiskitDependentsPage(TestCase):
    """The page, out of an empty temporary `resources/`"""

    def setUp(self) -> None:
        self.path = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.path)
        self.metrics = MetricsStorage(self.path)
        patcher = patch.object(QiskitReleases, "latest", return_value="2.6.3")
        patcher.start()
        self.addCleanup(patcher.stop)

    def sample(self, month, direct, indirect):
        """Qiskit's counts, as `ci update_dependents` appends them"""
        self.metrics.dependents["pypi"].append(
            [
                {
                    "date": f"2026-{month:02d}-01",
                    "member": "",
                    "package": "qiskit",
                    "direct": direct,
                    "indirect": indirect,
                }
            ]
        )

    def paths(self, *rows, kind="indirect"):
        """`qiskit_dependents.csv`, a (dependent, path) per row"""
        self.metrics.qiskit_dependents.write(
            [
                {
                    "dependent": dependent,
                    "version": "1.0",
                    "kind": kind,
                    "qiskit_version": path.rsplit("qiskit ", 1)[1].split(" ")[0],
                    "path": path,
                }
                for dependent, path in rows
            ]
        )

    def rendered(self, members=frozenset()):
        """The whole page, as one string"""
        return "\n".join(QiskitDependentsPage(self.metrics, members).lines())

    def test_the_latest_counts(self):
        """Before there are months enough for a bar"""
        self.sample(1, 570, 109)
        self.assertIn(
            "On 2026-01-01, **570** packages on PyPI depend on `qiskit` directly, and "
            "**109** only through other packages.",
            self.rendered(),
        )

    def test_the_months_are_bars_of_both_kinds(self):
        """Stacked, with both totals in the subtitle"""
        for month, direct, indirect in ((1, 500, 100), (2, 520, 104), (3, 570, 109)):
            self.sample(month, direct, indirect)
        self.assertIn(
            '"subtitle":"570 direct and 109 indirect in total"', self.rendered()
        )

    def test_not_sampled_yet(self):
        """A page all the same, since the navigation names it"""
        page = self.rendered()
        self.assertIn("# Qiskit dependents", page)
        self.assertIn("deps.dev has not been sampled yet.", page)
        self.assertNotIn("## Indirect dependents", page)

    def test_a_row_per_dependent_with_its_paths(self):
        """The steps of a path as arrows, a path per line of the cell"""
        self.paths(
            ("kiwi", "apple 2.0 (~=2.0) > qiskit 2.6.3 (<3)"),
            ("kiwi", "lime 3.0 > qiskit 2.6.3"),
        )
        self.assertIn(
            "| [kiwi](https://pypi.org/project/kiwi/) | 1.0 | 2.6.3 "
            "| [apple](https://pypi.org/project/apple/) 2.0 (~=2.0) → "
            "[qiskit](https://pypi.org/project/qiskit/) 2.6.3 (<3)"
            "<br>[lime](https://pypi.org/project/lime/) 3.0 → "
            "[qiskit](https://pypi.org/project/qiskit/) 2.6.3 |",
            self.rendered(),
        )

    def test_a_member_package_links_to_its_page(self):
        """Rather than to PyPI"""
        self.paths(("kiwi", "apple 2.0 > qiskit 2.6.3"))
        self.assertIn("[apple](pypi/apple.md) 2.0", self.rendered({"apple"}))

    def test_a_direct_dependent_on_an_older_qiskit(self):
        """A table of its own, its edge into Qiskit marked"""
        self.paths(("apple", "qiskit 1.4.3 (<2)"), kind="direct")
        page = self.rendered()
        self.assertIn("## Direct dependents on an older Qiskit", page)
        self.assertIn(
            "| [apple](https://pypi.org/project/apple/) | 1.0 | 1.4.3 "
            "| [qiskit](https://pypi.org/project/qiskit/) 1.4.3 (<2) "
            ':material-history:{ title="Older than Qiskit 2.6.3" } |',
            page,
        )
        self.assertNotIn("## Indirect dependents", page)

    def test_the_held_back_are_in_the_summary(self):
        """Part of the direct count"""
        self.sample(1, 699, 131)
        self.paths(
            ("apple", "qiskit 1.4.3 (<2)"), ("fig", "qiskit 2.1.0"), kind="direct"
        )
        self.assertIn(
            "**699** packages on PyPI depend on `qiskit` directly (**2** of them on an "
            "older Qiskit only), and **131** only through other packages.",
            self.rendered(),
        )

    def test_an_indirect_path_into_an_older_qiskit_is_marked(self):
        """Only the step into Qiskit, not the newest"""
        self.paths(
            ("kiwi", "apple 2.0 > qiskit 1.4.3 (<2)"), ("lime", "fig 1 > qiskit 2.6.3")
        )
        page = self.rendered()
        self.assertEqual(1, page.count('{ title="Older than Qiskit 2.6.3" }'))
        self.assertIn("qiskit/) 1.4.3 (<2) :material-history:", page)
