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

"""Tests for deps.dev's dependents, in ecosystem/deps_dev.py"""

import shutil
import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import requests

from ecosystem.cli.ci import CliCI
from ecosystem.deps_dev import DependencyPath, Dependents, DepsDevPackage
from ecosystem.error_handling import EcosystemError
from ecosystem.metrics import MetricsStorage
from tests.test_crates import reverse_dependencies


def listed(*names, version="1.0"):
    """A `directSample` or `indirectSample` of the website endpoint"""
    return [{"package": {"name": name}, "version": version} for name in names]


def answer(direct=(), indirect=(), direct_count=None, indirect_count=None, total=None):
    """The website's dependents of one version; `total` when some are of both kinds"""
    counts = {
        "directCount": len(direct) if direct_count is None else direct_count,
        "indirectCount": len(indirect) if indirect_count is None else indirect_count,
    }
    return {
        "directSample": listed(*direct),
        "indirectSample": listed(*indirect),
        "totalCount": sum(counts.values()) if total is None else total,
    } | counts


def missing(url, missing_ok):
    """A 404, as `request_json` answers it"""
    if missing_ok:
        return None
    raise EcosystemError(f"Bad response {url}: Not Found (404)")


def fake_deps_dev(versions, answers, graphs=None, gone=()):
    """`request_json` as deps.dev would answer it: `answers` by version, None a 404.

    `graphs` by name, or by (name, version) for one release; every package has `versions`
    but the `gone` ones.
    """

    def request(url, missing_ok=False, **_):
        if url.endswith("/dependents"):
            version = url.split("/v/")[1].split("/")[0]
            if answers.get(version) is None:
                return missing(url, missing_ok)
            if answers[version] == "down":
                raise EcosystemError(f"Bad response {url}: Unavailable (503)")
            return {"version": version} | answers[version]
        if url.endswith(":dependencies"):
            name, _, version = url.split("/packages/")[1].partition("/versions/")
            version = version.removesuffix(":dependencies")
            resolved = (graphs or {}).get((name, version), (graphs or {}).get(name))
            return missing(url, missing_ok) if resolved is None else resolved
        if url.split("/packages/")[1] in gone:
            return missing(url, missing_ok)
        return {"versions": [{"versionKey": {"version": v}} for v in versions]}

    return patch("ecosystem.deps_dev.request_json", side_effect=request)


def graph(*edges, nodes):
    """A deps.dev resolved graph: `nodes` as (name, version), node 0 the root"""
    return {
        "nodes": [{"versionKey": {"name": n, "version": v}} for n, v in nodes],
        "edges": [{"fromNode": f, "toNode": t, "requirement": r} for f, t, r in edges],
    }


class TestCounts(TestCase):
    """A package's dependents, out of its versions'"""

    def counts(self, answers, graphs=None):
        """The counts of a package with those versions"""
        with fake_deps_dev(list(answers), answers, graphs):
            return DepsDevPackage("pypi", "banana").counts()

    def test_a_dependent_of_two_versions_counts_once(self):
        """Two releases of a dependent can resolve to two releases of ours"""
        counts = self.counts(
            {"1.0": answer(["apple", "kiwi"]), "2.0": answer(["kiwi", "lime"])}
        )
        self.assertEqual(Dependents(direct=3, indirect=0), counts)

    def test_indirect_is_only_through_others(self):
        """A package direct of one version and indirect of another is direct"""
        counts = self.counts(
            {"1.0": answer(["apple"], ["kiwi"]), "2.0": answer([], ["apple", "lime"])}
        )
        self.assertEqual(Dependents(direct=1, indirect=2), counts)

    #: the newest release names one of its 570 direct dependents; apple is listed under 1.0
    CAPPED = {"1.0": answer(["apple"]), "2.0": answer(["kiwi"], direct_count=570)}

    def test_a_dependent_held_on_an_older_version_adds_to_the_capped_count(self):
        """The list stops at 100 names, and apple is none of the 570"""
        graphs = {
            "apple": graph((0, 1, "<2"), nodes=[("apple", "1"), ("banana", "1.0")])
        }
        self.assertEqual(571, self.counts(self.CAPPED, graphs).direct)

    def test_a_dependent_reaching_the_capped_version_is_in_its_count(self):
        """apple's release that resolves to 2.0 is one of the 570"""
        graphs = {"apple": graph((0, 1, ""), nodes=[("apple", "1"), ("banana", "2.0")])}
        self.assertEqual(570, self.counts(self.CAPPED, graphs).direct)

    def test_any_release_of_the_dependent_can_reach_it(self):
        """A looser older release of apple resolves to 2.0, its newest pins 1.0"""
        graphs = {
            ("apple", "2.0"): graph(
                (0, 1, "<2"), nodes=[("apple", "2"), ("banana", "1.0")]
            ),
            ("apple", "1.0"): graph(
                (0, 1, ""), nodes=[("apple", "1"), ("banana", "2.0")]
            ),
        }
        self.assertEqual(570, self.counts(self.CAPPED, graphs).direct)

    def test_a_dependent_gone_from_the_registry_is_not_held_back(self):
        """deps.dev still lists it under the version it resolved to"""
        with fake_deps_dev(list(self.CAPPED), self.CAPPED, gone={"apple"}):
            self.assertEqual(570, DepsDevPackage("pypi", "banana").counts().direct)

    def test_the_newest_release_held_back_is_the_one_kept(self):
        """Not whichever deps.dev happens to list: that is the one whose path says how"""
        graphs = {
            ("apple", "2.0"): graph(
                (0, 1, "<2"), nodes=[("apple", "2"), ("banana", "1.0")]
            ),
            ("apple", "1.0"): graph(
                (0, 1, "<2"), nodes=[("apple", "1"), ("banana", "1.0")]
            ),
        }
        with fake_deps_dev(list(self.CAPPED), self.CAPPED, graphs):
            held_back = DepsDevPackage("pypi", "banana").older_only
        self.assertEqual({"apple": "2.0"}, held_back["direct"])

    def test_held_back_through_others_now_is_indirect(self):
        """apple depended on banana 1.0 directly once; its newest release, through lime"""
        graphs = {
            "apple": graph(
                (0, 1, ""),
                (1, 2, "<2"),
                nodes=[("apple", "2"), ("lime", "1"), ("banana", "1.0")],
            )
        }
        self.assertEqual(
            Dependents(direct=570, indirect=1), self.counts(self.CAPPED, graphs)
        )

    def test_a_dependent_of_both_kinds_is_direct(self):
        """deps.dev counts a package with a release of each kind in both"""
        answers = {
            "1.0": answer(),
            "2.0": answer(
                ["kiwi"], ["kiwi"], direct_count=570, indirect_count=9, total=575
            ),
        }
        self.assertEqual(Dependents(direct=570, indirect=5), self.counts(answers))

    def test_an_indirect_one_held_on_an_older_version(self):
        """Listed indirect under 1.0 only, and direct nowhere"""
        answers = {
            "1.0": answer([], ["lime"]),
            "2.0": answer(["kiwi"], direct_count=570, indirect_count=9),
        }
        self.assertEqual(Dependents(direct=570, indirect=10), self.counts(answers))

    def test_a_dropped_connection_is_tried_again(self):
        """Once in thousands of requests deps.dev resets one"""
        fail_once = [requests.exceptions.ConnectionError("reset"), {"versions": []}]
        with patch("ecosystem.deps_dev.request_json", side_effect=fail_once):
            with patch("ecosystem.deps_dev.time.sleep"):
                self.assertEqual([], DepsDevPackage("pypi", "banana").versions())

    def test_a_connection_that_keeps_dropping_is_an_error(self):
        """An `EcosystemError`, so the package gets no row rather than the run dying"""
        reset = requests.exceptions.ConnectionError("reset")
        with patch("ecosystem.deps_dev.request_json", side_effect=reset):
            with patch("ecosystem.deps_dev.time.sleep"):
                with self.assertRaises(EcosystemError):
                    DepsDevPackage("pypi", "banana").versions()

    def test_direct_in_an_old_release_and_indirect_now_is_indirect(self):
        """With a capped version, where it puts the dependent, as its count does"""
        answers = {
            "1.0": answer(["apple"]),
            "2.0": answer(["kiwi"], ["apple"], direct_count=570),
        }
        graphs = {"apple": graph((0, 1, ""), nodes=[("apple", "2"), ("banana", "2.0")])}
        with fake_deps_dev(list(answers), answers, graphs):
            package = DepsDevPackage("pypi", "banana")
            self.assertEqual(Dependents(direct=570, indirect=1), package.counts())
            self.assertEqual({"apple": "1.0"}, package.indirect_dependents())

    def test_no_graph_is_asked_when_the_lists_are_whole(self):
        """Only a capped version needs the walk, a request per release of each dependent"""
        answers = {"1.0": answer(["apple"]), "2.0": answer(["kiwi"])}
        with fake_deps_dev(list(answers), answers) as request:
            DepsDevPackage("pypi", "banana").counts()
        urls = [call.args[0] for call in request.call_args_list]
        self.assertFalse([url for url in urls if url.endswith(":dependencies")])

    def test_a_version_deps_dev_has_no_list_of_is_left_out(self):
        """A 404, like a release it has not resolved yet, is no dependents"""
        counts = self.counts({"1.0": answer(["apple"]), "2.0": None})
        self.assertEqual(Dependents(direct=1, indirect=0), counts)

    def test_a_version_that_failed_fails_the_package(self):
        """All or nothing: a count missing a version is a smaller number"""
        with self.assertRaises(EcosystemError):
            self.counts({"1.0": answer(["apple"]), "2.0": "down"})

    def test_the_newest_version_of_a_dependent_is_kept(self):
        """It is the one whose graph says how it reaches us"""
        answers = {"1.0": answer(), "2.0": answer()}
        answers["1.0"]["indirectSample"] = listed("kiwi", version="0.9")
        answers["2.0"]["indirectSample"] = listed("kiwi", version="0.10")
        with fake_deps_dev(list(answers), answers):
            dependents = DepsDevPackage("pypi", "banana").indirect_dependents()
        self.assertEqual({"kiwi": "0.10"}, dependents)


class TestPaths(TestCase):
    """How an indirect dependent reaches the package"""

    NODES = [
        ("kiwi", "1.0"),
        ("apple", "2.0"),
        ("lime", "3.0"),
        ("qiskit", "2.6.3"),
    ]

    def test_the_shortest_paths_first(self):
        """With the version of every step and the requirement it met"""
        resolved = graph(
            (0, 1, "~=2.0"),
            (1, 3, "<3"),
            (0, 2, ""),
            (2, 1, ">=2"),
            nodes=self.NODES,
        )
        version, paths = DepsDevPackage.paths_in(resolved, "qiskit")
        self.assertEqual("2.6.3", version)
        self.assertEqual(
            [
                "apple 2.0 (~=2.0) > qiskit 2.6.3 (<3)",
                "lime 3.0 > apple 2.0 (>=2) > qiskit 2.6.3 (<3)",
            ],
            [str(path) for path in paths],
        )

    def test_no_more_than_max_paths(self):
        """A big graph has many more, and the shortest say how"""
        nodes = [("kiwi", "1.0")] + [(f"p{i}", "1") for i in range(9)]
        nodes.append(("qiskit", "2.6.3"))
        edges = [(0, i, "") for i in range(1, 10)] + [(i, 10, "") for i in range(1, 10)]
        _, paths = DepsDevPackage.paths_in(graph(*edges, nodes=nodes), "qiskit")
        self.assertEqual(DepsDevPackage.MAX_PATHS, len(paths))

    def test_a_graph_without_the_package(self):
        """deps.dev resolved it differently since it listed the dependent"""
        resolved = graph((0, 1, ""), nodes=self.NODES[:2])
        self.assertEqual((None, []), DepsDevPackage.paths_in(resolved, "qiskit"))

    def test_a_path_prints_as_its_steps(self):
        """What `qiskit_dependents.csv` stores"""
        path = DependencyPath((("apple", "2.0", "~=2.0"), ("qiskit", "2.6.3", "")))
        self.assertEqual("apple 2.0 (~=2.0) > qiskit 2.6.3", str(path))


class TestUpdateDependents(TestCase):
    """`ci update_dependents`, on a resources directory with one member"""

    MEMBER = """name = "Banana"
url = "https://github.com/banana-org/banana"

[[pypi]]
package_name = "banana"
"""

    def setUp(self) -> None:
        self.path = Path(tempfile.mkdtemp())
        (self.path / "members").mkdir()
        (self.path / "members" / "banana_1.toml").write_text(self.MEMBER)
        self.addCleanup(shutil.rmtree, self.path)
        self.metrics = MetricsStorage(self.path)

    def run_it(self, answers, graphs=None, every_days=7):
        """The command, against deps.dev answering `answers` for every package"""
        with fake_deps_dev(list(answers), answers, graphs):
            CliCI.update_dependents(resources_dir=str(self.path), every_days=every_days)

    def direct(self):
        """The direct counts stored"""
        return {row["direct"] for row in self.metrics.dependents["pypi"].read()}

    def test_a_row_per_package_and_qiskit(self):
        """Qiskit is the row with no member"""
        self.run_it({"1.0": answer(["apple"], ["kiwi"])})
        rows = self.metrics.dependents["pypi"].read()
        self.assertEqual(
            [("", "qiskit", "1", "1"), ("banana_1", "banana", "1", "1")],
            [(r["member"], r["package"], r["direct"], r["indirect"]) for r in rows],
        )

    def test_crates_come_from_crates_io(self):
        """deps.dev's cargo resolver fails most crates"""
        member = self.path / "members" / "banana_1.toml"
        member.write_text(self.MEMBER + '\n[[crates]]\npackage_name = "banana_rs"\n')
        with reverse_dependencies({"banana_rs": {"apple": "normal"}}):
            self.run_it({"1.0": answer(["kiwi"])})
        rows = self.metrics.dependents["crates"].read()
        self.assertEqual(
            [("banana_1", "banana_rs", "1", "0")],
            [(r["member"], r["package"], r["direct"], r["indirect"]) for r in rows],
        )

    def test_the_paths_of_qiskit_indirect_dependents(self):
        """A row per path"""
        graphs = {
            "kiwi": graph(
                (0, 1, ""),
                (1, 2, ">=2"),
                nodes=[("kiwi", "1.0"), ("apple", "2.0"), ("qiskit", "2.6.3")],
            )
        }
        self.run_it({"1.0": answer(["apple"], ["kiwi"])}, graphs)
        self.assertEqual(
            [
                {
                    "dependent": "kiwi",
                    "version": "1.0",
                    "kind": "indirect",
                    "qiskit_version": "2.6.3",
                    "path": "apple 2.0 > qiskit 2.6.3 (>=2)",
                }
            ],
            self.metrics.qiskit_dependents.read(),
        )

    def test_a_direct_dependent_held_on_an_older_qiskit(self):
        """Counted, and its edge into Qiskit stored; its other paths are not about it"""
        graphs = {
            "apple": graph(
                (0, 2, "<2"),
                (0, 1, ""),
                (1, 2, ""),
                nodes=[("apple", "1.0"), ("lime", "3.0"), ("qiskit", "1.0")],
            )
        }
        self.run_it(TestCounts.CAPPED, graphs)
        qiskit = self.metrics.dependents["pypi"].series("", "qiskit")
        self.assertEqual("571", qiskit[-1]["direct"])
        self.assertEqual(
            [
                {
                    "dependent": "apple",
                    "version": "2.0",
                    "kind": "direct",
                    "qiskit_version": "1.0",
                    "path": "qiskit 1.0 (<2)",
                }
            ],
            self.metrics.qiskit_dependents.read(),
        )

    def test_once_a_week(self):
        """The daily workflow calls it every day"""
        self.run_it({"1.0": answer(["apple"])})
        self.run_it({"1.0": answer(["apple", "kiwi"])})
        self.assertEqual({"1"}, self.direct())
        self.run_it({"1.0": answer(["apple", "kiwi"])}, every_days=0)
        self.assertEqual({"2"}, self.direct())

    def test_nothing_is_written_for_what_could_not_be_fetched(self):
        """No row, and the paths as they were"""
        self.metrics.qiskit_dependents.write(
            [
                {
                    "dependent": "kiwi",
                    "version": "1.0",
                    "kind": "indirect",
                    "qiskit_version": "2.0.0",
                    "path": "apple 2.0 > qiskit 2.0.0",
                }
            ]
        )
        self.run_it({"1.0": "down"})
        self.assertEqual([], self.metrics.dependents["pypi"].read())
        self.assertEqual(
            "2.0.0", self.metrics.qiskit_dependents.read()[0]["qiskit_version"]
        )

    def test_the_sample_date_is_today(self):
        """In UTC, like the other samples"""
        self.run_it({"1.0": answer(["apple"])})
        self.assertEqual(
            MetricsStorage.today(), self.metrics.dependents["pypi"].last_sampled()
        )
        self.assertIsInstance(self.metrics.dependents["pypi"].last_sampled(), date)
