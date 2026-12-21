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

"""Tests for ecosystem/discovery.py and `members discover_packages`"""

import shutil
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from ecosystem.cargo import CargoData
from ecosystem.cli.members import CliMembers
from ecosystem.dao import DAO
from ecosystem.discovery import github_repository, new_packages, purl_key
from ecosystem.github import GitHubData
from ecosystem.julia import JuliaData
from ecosystem.member import Member
from ecosystem.pypi import PyPIData

REPO = "https://github.com/banana-org/banana"
OLD_REPO = "https://github.com/banana-org/old-banana"


def package(purl, repository_url=REPO):
    """One entry of a packages.ecosyste.ms lookup, cut down to the keys that are read"""
    return {"purl": purl, "repository_url": repository_url}


class FakeIndex:
    """packages.ecosyste.ms lookups, from a list of packages"""

    def __init__(self, *packages):
        self.packages = packages
        self.queries = []

    def __call__(self, repository_url=None, purl=None):
        self.queries.append(repository_url or purl)
        if purl:
            return [p for p in self.packages if purl_key(p["purl"]) == purl_key(purl)]
        return [
            p
            for p in self.packages
            if github_repository(p["repository_url"]) == repository_url
        ]


class TestPurlKey(TestCase):
    """What two purls of the same package have in common"""

    def test_qualifiers_and_versions_are_dropped(self):
        """ecosyste.ms writes Julia purls without the uuid a section stores"""
        self.assertEqual("julia/Banana", purl_key("pkg:julia/Banana?uuid=1234"))
        self.assertEqual("cargo/banana", purl_key("pkg:cargo/banana@1.0.0"))

    def test_pypi_names_are_canonical(self):
        """the purl spec and PyPI normalize the same way"""
        self.assertEqual("pypi/banana-split", purl_key("pkg:pypi/Banana_Split"))

    def test_cargo_names_are_kept(self):
        """crates.io names are not normalized"""
        self.assertEqual("cargo/banana_split", purl_key("pkg:cargo/banana_split"))


class TestGithubRepository(TestCase):
    """A repository URL as registries store it"""

    def test_spellings_of_the_same_repository(self):
        """case, `.git`, a trailing slash and a deeper path all name one repository"""
        for url in (
            "https://github.com/Banana-Org/Banana",
            "https://github.com/banana-org/banana.git",
            "git+https://github.com/banana-org/banana/",
            "https://github.com/banana-org/banana/tree/main/python",
        ):
            with self.subTest(url):
                self.assertEqual(REPO, github_repository(url))

    def test_not_a_github_repository(self):
        """nothing to compare a member with"""
        for url in (
            None,
            "",
            "https://gitlab.com/banana/banana",
            "https://github.com/",
        ):
            with self.subTest(url):
                self.assertIsNone(github_repository(url))


class TestNewPackages(TestCase):
    """`new_packages` against a fake index"""

    def run_on(self, index, **kwargs):
        """`new_packages(REPO, ...)` with `index` as packages.ecosyste.ms"""
        kwargs.setdefault("known", set())
        with patch("ecosystem.discovery.lookup", side_effect=index):
            return new_packages(REPO, **kwargs)

    def test_a_package_of_the_repository_is_new(self):
        """one per registry with a section, as the URL `packages` takes"""
        index = FakeIndex(
            package("pkg:pypi/banana"),
            package("pkg:cargo/banana-core"),
            package("pkg:julia/Banana"),
        )
        self.assertEqual(
            [
                "https://crates.io/crates/banana-core",
                "https://juliahub.com/ui/Packages/General/Banana",
                "https://pypi.org/project/banana/",
            ],
            self.run_on(index),
        )

    def test_known_and_ignored_packages_are_not_new(self):
        """known by any spelling of the purl"""
        index = FakeIndex(
            package("pkg:pypi/banana"),
            package("pkg:julia/Banana"),
            package("pkg:pypi/banana-docs"),
        )
        found = self.run_on(
            index,
            known={"pkg:pypi/Banana", "pkg:julia/Banana?uuid=1234"},
            ignored={"pkg:pypi/banana_docs"},
        )
        self.assertEqual([], found)

    def test_registries_without_a_section_are_left_out(self):
        """the go module of every GitHub repository, conda, npm..."""
        index = FakeIndex(
            package("pkg:golang/github.com/banana-org/banana"),
            package("pkg:conda/banana"),
        )
        self.assertEqual([], self.run_on(index))

    def test_the_old_name_of_a_renamed_repository_is_looked_up(self):
        """a known package that declares the old name says what else to look up"""
        index = FakeIndex(
            package("pkg:pypi/banana", repository_url=OLD_REPO),
            package("pkg:pypi/banana-extras", repository_url=OLD_REPO),
        )
        found = self.run_on(index, known={"pkg:pypi/banana"})
        self.assertEqual(["https://pypi.org/project/banana-extras/"], found)

    def test_a_published_declared_crate_is_new(self):
        """a `[cargo]` section that crates.io now has"""
        index = FakeIndex(package("pkg:cargo/banana-ffi"))
        found = self.run_on(index, unpublished={"pkg:cargo/banana-ffi"})
        self.assertEqual(["https://crates.io/crates/banana-ffi"], found)

    def test_a_declared_name_published_by_someone_else_is_not_new(self):
        """`xtask` is on crates.io, and it is not this repository's"""
        index = FakeIndex(
            package("pkg:cargo/xtask", repository_url="https://github.com/a/xtask")
        )
        self.assertEqual([], self.run_on(index, unpublished={"pkg:cargo/xtask"}))

    def test_a_known_declared_name_is_not_looked_up(self):
        """one request per name that can still be new"""
        index = FakeIndex()
        self.run_on(index, known={"pkg:pypi/banana"}, unpublished={"pkg:pypi/banana"})
        self.assertEqual(["pkg:pypi/banana", REPO], index.queries)


class TestMemberDiscoverPackages(TestCase):
    """What a member passes to `new_packages`"""

    def test_the_known_purls_come_from_the_sections(self):
        """published sections are known, unpublished ones are looked up"""
        member = Member(
            "Banana",
            url=REPO,
            github=GitHubData(owner="banana-org", repo="banana"),
            pypi=[PyPIData("banana")],
            julia=[JuliaData(package_name="Banana")],
            cargo=[CargoData(package_name="banana-ffi")],
            ignored_packages=["pkg:pypi/banana-docs"],
        )
        with patch(
            "ecosystem.discovery.new_packages", return_value=["https://pypi.org/x/"]
        ) as found:
            self.assertEqual(["https://pypi.org/x/"], member.discover_packages())
        found.assert_called_once_with(
            REPO,
            known={"pkg:pypi/banana", "pkg:julia/Banana"},
            unpublished={"pkg:cargo/banana-ffi"},
            ignored={"pkg:pypi/banana-docs"},
        )

    def test_packages_other_members_publish_are_skipped(self):
        """they reach `new_packages` as ignored"""
        member = Member(
            "Banana", url=REPO, github=GitHubData(owner="banana-org", repo="banana")
        )
        with patch("ecosystem.discovery.new_packages", return_value=[]) as found:
            member.discover_packages(claimed={"pkg:pypi/split"})
        self.assertEqual({"pkg:pypi/split"}, found.call_args.kwargs["ignored"])

    def test_a_member_in_a_subdirectory_is_skipped(self):
        """the repository's packages cannot be told apart between its members"""
        member = Member(
            "Banana",
            url=f"{REPO}/tree/main/split",
            github=GitHubData(owner="banana-org", repo="banana", tree="main/split"),
        )
        with patch("ecosystem.discovery.new_packages") as found:
            self.assertEqual([], member.discover_packages())
        found.assert_not_called()


class TestCliDiscoverPackages(TestCase):
    """`members discover_packages` writes what it found"""

    def setUp(self):
        self.path = Path(tempfile.mkdtemp())
        (self.path / "members").mkdir()
        self.cli = CliMembers(root_path=str(Path(__file__).parent.parent))
        self.cli.dao = DAO(str(self.path))
        for name, status in (("banana", None), ("old-banana", "Alumni")):
            self.cli.dao.write(
                Member(
                    name,
                    url=f"https://github.com/banana-org/{name}",
                    github=GitHubData(owner="banana-org", repo=name),
                    status=status,
                )
            )

    def tearDown(self):
        shutil.rmtree(self.path)

    def run_cli(self, **kwargs):
        """the command, with the index and the registries stubbed out"""
        with (
            patch(
                "ecosystem.discovery.lookup",
                side_effect=FakeIndex(
                    package("pkg:pypi/banana"),
                    package(
                        "pkg:pypi/old-banana",
                        "https://github.com/banana-org/old-banana",
                    ),
                ),
            ),
            patch.object(PyPIData, "update_json"),
            patch.object(PyPIData, "all_qiskit_versions"),
        ):
            self.cli.discover_packages(**kwargs)
        return {member.name: member for member in self.cli.dao.get_all()}

    def test_a_found_package_is_declared_and_gets_its_section(self):
        """what `upsert_sections` makes of the URL"""
        member = self.run_cli()["banana"]
        self.assertEqual(
            ["https://pypi.org/project/banana/"], [str(u) for u in member.packages]
        )
        self.assertEqual(["banana"], [p.package_name for p in member.pypi])
        self.assertEqual("pkg:pypi/banana", member.to_dict()["pypi"][0]["purl"])

    def test_a_package_another_member_publishes_is_not_proposed(self):
        """`quantuminspire` declares the repository of `qiskit-quantuminspire`"""
        split = Member(
            "split",
            url="https://github.com/banana-org/split",
            github=GitHubData(owner="banana-org", repo="split"),
            pypi=[PyPIData("banana")],
        )
        self.cli.dao.write(split)
        members = self.run_cli()
        self.assertEqual([], members["banana"].packages)
        self.assertEqual(["banana"], [p.package_name for p in members["split"].pypi])

    def test_excluded_statuses_are_left_alone(self):
        """`-e alumni`, as the weekly workflow runs it"""
        members = self.run_cli(exclude="alumni")
        self.assertEqual([], members["old-banana"].packages)
        self.assertEqual(1, len(members["banana"].packages))

    def test_a_member_without_new_packages_writes_no_ignored_packages_line(self):
        """`ignored_packages` is None until a reviewer adds one"""
        self.assertNotIn("ignored_packages", self.run_cli()["banana"].to_dict())
