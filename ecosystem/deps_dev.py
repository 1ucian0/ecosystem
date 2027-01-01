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

"""Who depends on a package, directly or through others, according to deps.dev.

deps.dev counts dependents per version, and the counts overlap: two releases of one
dependent can resolve to two releases of ours. So a package's dependents are the union of
the names over all its versions, which only the endpoint behind the deps.dev website gives
(undocumented, and at most `LISTED` names per list). A version with more than that (Qiskit's
newest) is counted by its own number, plus the dependents listed under other versions that
no release of theirs resolves to it: the ones held on an older release.

deps.dev resolves a plain install: a package that reaches qiskit only through an extra
(`qsharp[qiskit]`) is not a dependent here.
"""

from dataclasses import dataclass
from functools import cached_property
from urllib.parse import quote

import time

import requests
from packaging.version import InvalidVersion, Version

from .error_handling import EcosystemError
from .request import request_json


@dataclass(frozen=True)
class Dependents:
    """How many packages depend on one: directly, or only through other packages"""

    direct: int
    indirect: int


@dataclass(frozen=True)
class DependencyPath:
    """How a dependent reaches a package: each step a (name, version, requirement)"""

    steps: tuple[tuple[str, str, str], ...]

    def __str__(self):
        return " > ".join(
            f"{name} {version}" + (f" ({requirement})" if requirement else "")
            for name, version, requirement in self.steps
        )


class DepsDevPackage:
    """A package of a registry, as deps.dev knows it"""

    API = "api.deps.dev/v3/systems"
    WEB = "deps.dev/_/s"
    #: registry section: deps.dev system. Not cargo: its resolver fails most crates, and
    #: `crates.CratesDependents` asks crates.io instead
    SYSTEMS = {"pypi": "pypi"}
    #: names the website endpoint lists, at most, for each kind of dependent
    LISTED = 100
    #: paths kept per dependent, shortest first; a big graph has many more
    MAX_PATHS = 5
    KINDS = ("direct", "indirect")

    def __init__(self, source: str, name: str):
        self.source = source
        self.name = name
        self.system = self.SYSTEMS[source]
        self._per_version = None

    #: tries of a request whose connection dropped: the walk makes thousands
    TRIES = 3

    @classmethod
    def request(cls, url: str, missing_ok: bool = False) -> dict | None:
        """`request_json`, trying again when the connection drops"""
        for attempt in range(1, cls.TRIES + 1):
            try:
                return request_json(url, missing_ok=missing_ok)
            except requests.exceptions.RequestException as error:
                if attempt == cls.TRIES:
                    raise EcosystemError(f"{url}: {error}") from error
                time.sleep(5 * attempt)
        return None

    def versions(self) -> list[str]:
        """Every version deps.dev has of the package"""
        package = self.request(f"{self.API}/{self.system}/packages/{quote(self.name)}")
        return [version["versionKey"]["version"] for version in package["versions"]]

    def version_dependents(self, version: str) -> dict | None:
        """The website's dependents of one version, or None when deps.dev has no list"""
        return self.request(
            f"{self.WEB}/{self.system}/p/{quote(self.name)}/v/{quote(version)}"
            "/dependents",
            missing_ok=True,
        )

    @property
    def per_version(self) -> list[dict]:
        """The dependents of every version that has a list; an error is an exception.

        All or nothing: a count missing some versions is a smaller number, not a fetched
        one.
        """
        if self._per_version is None:
            # one at a time: the requests cache is a SQLite file, and threads crash it
            answers = [self.version_dependents(v) for v in self.versions()]
            self._per_version = [answer for answer in answers if answer]
        return self._per_version

    def listed(self, kind: str, answers: list[dict] | None = None) -> dict[str, str]:
        """{name: newest version listed} of the `kind` ("direct", "indirect") dependents"""
        names = {}
        for answer in self.per_version if answers is None else answers:
            for dependent in answer.get(f"{kind}Sample") or []:
                name, version = dependent["package"]["name"], dependent["version"]
                if name not in names or self._newer(version, names[name]):
                    names[name] = version
        return names

    def capped(self) -> dict | None:
        """The version whose lists stop short of its counts, the biggest, or None"""
        short = [
            answer
            for answer in self.per_version
            if any(
                len(answer.get(f"{kind}Sample") or [])
                < (answer.get(f"{kind}Count") or 0)
                for kind in self.KINDS
            )
        ]
        return max(
            short, key=lambda answer: answer.get("totalCount") or 0, default=None
        )

    @cached_property
    def older_only(self) -> dict[str, dict[str, str]]:
        """{kind: {name: newest release reaching it}} of the ones the capped count misses.

        Listed under other versions only, and no release of theirs resolving to the capped
        one: held on an older release of this package. Not the ones gone from the
        registry, which deps.dev still lists. None are missed without a capped version,
        as the lists are whole then.
        """
        capped = self.capped()
        if capped is None:
            return {kind: {} for kind in self.KINDS}
        others = [answer for answer in self.per_version if answer is not capped]
        seen = {
            d["package"]["name"]
            for k in self.KINDS
            for d in capped.get(f"{k}Sample") or []
        }
        direct = self.listed("direct", others)
        candidates = {
            "direct": direct,
            "indirect": {
                name: version
                for name, version in self.listed("indirect", others).items()
                if name not in direct
            },
        }
        held_back = {kind: {} for kind in self.KINDS}
        for kind, names in candidates.items():
            for name, listed in names.items():
                if name in seen:
                    continue
                reached, newest = self.reaches(name, capped["version"])
                if reached is False:
                    held_back[kind][name] = newest or listed
        # where the newest release puts it, as the capped count does: direct once, through
        # others now, is indirect
        for name, release in list(held_back["direct"].items()):
            _, paths = self.paths_from(name, release)
            if paths and len(paths[0].steps) > 1:
                held_back["indirect"][name] = held_back["direct"].pop(name)
        return held_back

    def counts(self) -> Dependents:
        """The union over the versions. A version that lists fewer than it counts gives
        its own count, plus the dependents only other versions have"""
        capped = self.capped()
        if capped is None:
            direct = self.listed("direct")
            indirect = [name for name in self.listed("indirect") if name not in direct]
            return Dependents(direct=len(direct), indirect=len(indirect))
        direct = capped.get("directCount") or 0
        # a dependent with a release of each kind is in both counts, and only direct here
        total = capped.get("totalCount") or direct + (capped.get("indirectCount") or 0)
        return Dependents(
            direct=direct + len(self.older_only["direct"]),
            indirect=total - direct + len(self.older_only["indirect"]),
        )

    def reaches(self, name: str, version: str) -> tuple[bool | None, str | None]:
        """(whether a release of `name` resolves to that version of this package, the
        newest release of it that resolves to any); None first when deps.dev has no
        `name` any more, gone from the registry"""
        package = self.request(
            f"{self.API}/{self.system}/packages/{quote(name)}", missing_ok=True
        )
        if package is None:
            return None, None
        newest = None
        for release in reversed(package["versions"]):
            release = release["versionKey"]["version"]
            graph = self.graph(name, release) or {}
            ours = {
                node["versionKey"]["version"]
                for node in graph.get("nodes") or []
                if node["versionKey"]["name"] == self.name
            }
            newest = newest or (release if ours else None)
            if version in ours:
                return True, release
        return False, newest

    def graph(self, name: str, version: str) -> dict | None:
        """deps.dev's resolved graph of a release, or None when it has not resolved it"""
        return self.request(
            f"{self.API}/{self.system}/packages/{quote(name)}"
            f"/versions/{quote(version)}:dependencies",
            missing_ok=True,
        )

    def indirect_dependents(self) -> dict[str, str]:
        """{name: version} of the packages that depend on this one only indirectly.

        As `counts` has them: with a capped version, the ones not direct there and not
        held back direct (a package that depended on it directly in an old release and
        reaches it through others now is indirect); otherwise the ones never direct.
        """
        capped = self.capped()
        if capped is None:
            direct = set(self.listed("direct"))
        else:
            direct = {d["package"]["name"] for d in capped.get("directSample") or []}
            direct |= set(self.older_only["direct"])
        indirect = self.listed("indirect") | self.older_only["indirect"]
        return {k: v for k, v in indirect.items() if k not in direct}

    def paths_from(self, name: str, version: str) -> tuple[str | None, list]:
        """(the version of this package it resolves to, its `DependencyPath`s)"""
        graph = self.graph(name, version)
        if graph is None:
            return None, []
        return self.paths_in(graph, self.name)

    @classmethod
    def paths_in(cls, graph: dict, target: str) -> tuple[str | None, list]:
        """(target version, shortest `DependencyPath`s from the root) in a deps.dev graph"""
        nodes = graph.get("nodes") or []
        keys = [(n["versionKey"]["name"], n["versionKey"]["version"]) for n in nodes]
        ends = [i for i, (name, _) in enumerate(keys) if name == target]
        if not ends:
            return None, []
        edges = {}
        for edge in graph.get("edges") or []:
            edges.setdefault(edge["fromNode"], []).append(edge)
        # breadth first from the root, so the paths come out shortest first
        paths, frontier = [], [(0, ())]
        while frontier and len(paths) < cls.MAX_PATHS:
            following = []
            for node, steps in frontier:
                for edge in edges.get(node, []):
                    to = edge["toNode"]
                    if any(to == seen for seen, _ in steps) or to == 0:
                        continue
                    path = steps + ((to, edge.get("requirement") or ""),)
                    if to == ends[0]:
                        paths.append(path)
                    else:
                        following.append((to, path))
            frontier = following
        return keys[ends[0]][1], [
            DependencyPath(tuple((*keys[n], req) for n, req in path))
            for path in paths[: cls.MAX_PATHS]
        ]

    @staticmethod
    def _newer(version: str, than: str) -> bool:
        try:
            return Version(version) > Version(than)
        except InvalidVersion:
            return version > than
