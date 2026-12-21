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

"""Packages the registries attribute to a repository, as packages.ecosyste.ms indexes them.

Anonymous access, 5000 requests an hour: one per member, plus one per unpublished name the
member declares. The index lags a release by up to a day, which a weekly run absorbs.
"""

from urllib.parse import quote

from packaging.utils import canonicalize_name

from .request import request_json

LOOKUP = "https://packages.ecosyste.ms/api/v1/packages/lookup"
HEADERS = {
    "Accept": "application/json",
    "User-Agent": "github.com/Qiskit/ecosystem/",
}

# purl type -> the URL `Member.upsert_section_for` routes to that section
REGISTRY_URLS = {
    "pypi": "https://pypi.org/project/{name}/",
    "cargo": "https://crates.io/crates/{name}",
    "julia": "https://juliahub.com/ui/Packages/General/{name}",
}


def purl_key(purl):
    """`type/name` of a purl, without version, qualifiers or subpath.

    What two purls of the same package share: ecosyste.ms writes `pkg:julia/Qiskit` where a
    section stores `pkg:julia/Qiskit?uuid=...`.
    """
    base = purl.removeprefix("pkg:").split("?")[0].split("#")[0].split("@")[0]
    purl_type, _, name = base.partition("/")
    if purl_type == "pypi":
        name = canonicalize_name(name)
    return f"{purl_type}/{name}"


def github_repository(url):
    """`https://github.com/<owner>/<repo>`, lowercase, for a repository URL a registry stores.

    None for anything else. Lowercase because GitHub names are case-insensitive and
    registries store whatever case the author typed.
    """
    if not url or "github.com/" not in url.lower():
        return None
    path = url.lower().split("github.com/", 1)[1].split("#")[0].split("?")[0]
    parts = [part for part in path.removesuffix(".git").split("/") if part]
    if len(parts) < 2:
        return None
    return f"https://github.com/{parts[0]}/{parts[1].removesuffix('.git')}"


def lookup(**params):
    """The packages ecosyste.ms finds for one `repository_url=` or `purl=`"""
    query = "&".join(f"{key}={quote(value, safe='')}" for key, value in params.items())
    return (request_json(f"{LOOKUP}?{query}", headers=HEADERS) or {}).get("data", [])


def registry_url(purl):
    """The package URL a member declares in `packages`, or None for a registry without a section"""
    purl_type, _, name = purl_key(purl).partition("/")
    template = REGISTRY_URLS.get(purl_type)
    return template.format(name=name) if template else None


def new_packages(repository, known, unpublished=(), ignored=()):
    """Registry URLs of the packages that declare `repository` and are not `known` or `ignored`.

    packages.ecosyste.ms matches the repository URL a package declares as a string, so:
      - the repository is looked up under its own name and under every other name its known
        packages declare. A renamed repository redirects, but a package keeps the old name
        until its next release: 47 of the 188 known packages did, on the first survey;
      - the `unpublished` purls (crates and distributions the repository declares) are looked
        up by purl, to catch the ones published since.
    A package counts only if it declares one of those repositories, since a declared name can
    belong to someone else's package (`xtask` is on crates.io).

    All arguments but `repository` are purls.
    """
    repositories = {github_repository(repository)}
    for purl in sorted(known):
        for package in lookup(purl=purl):
            if url := github_repository(package.get("repository_url")):
                repositories.add(url)
    skip = {purl_key(purl) for purl in set(known) | set(ignored)}

    found = []
    for url in sorted(repositories):
        found += lookup(repository_url=url)
    for purl in sorted(unpublished):
        if purl_key(purl) not in skip:
            found += lookup(purl=purl)

    urls = {}
    for package in found:
        purl = package.get("purl")
        if not purl or purl_key(purl) in skip:
            continue
        if github_repository(package.get("repository_url")) not in repositories:
            continue
        if url := registry_url(purl):
            urls[purl_key(purl)] = url
    return [urls[key] for key in sorted(urls)]
