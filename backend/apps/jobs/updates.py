"""The update check: the installed packages that have security advisories or newer versions,
and when the main parts of the stack stop getting security fixes.

check_updates runs it daily and saves what it finds as an UpdateCheck. The admin's Updates
page lists the newest check's findings by priority, and every admin page shows a line while
one is important (updates_page.py).

Its sources are public and keyless, and are sent package names and versions only:
- OSV (api.osv.dev), for advisories: the Python packages installed where it runs, the venv's
  sub-dependencies included, and the frontend's npm packages as the repository's
  package-lock.json lists them;
- PyPI and the npm registry, for the newest version of each package the requirements pin or
  package.json lists;
- endoflife.date, for when the Python, Django, PostgreSQL, Next.js and Ubuntu releases in use
  lose security support, and for the newest release in each one's line.

Priorities:
- important: an advisory with a fixed version newer than the one installed, in a package the
  site runs, or one OSV lists as a malicious package; a newer release in a Django line that
  gets security and data-loss fixes only (SECURITY_ONLY_LINES), whether or not OSV lists its
  advisories yet; security support that has ended or ends within IMPORTANT_WITHIN;
- plan: an advisory with no fix yet, or in a frontend package only the build uses, listed
  in package.json's devDependencies alone; security support that ends within PLAN_WITHIN;
- optional: a newer version of a pinned or listed package that has no advisory.
An advisory marked "Doesn't apply" on the page counts as none of them.
"""

import json
import platform
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from importlib import metadata
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

import django
import httpx
from django.conf import settings
from django.db import connection

PYPI = "PyPI"
NPM = "npm"

IMPORTANT = "important"
PLAN = "plan"
OPTIONAL = "optional"

# Security support ending sooner than this is important; sooner than PLAN_WITHIN, to plan.
IMPORTANT_WITHIN = timedelta(days=60)
PLAN_WITHIN = timedelta(days=183)

# The products whose lines past active support get security and data-loss fixes only, with the
# PyPI package that installs each: a newer release in the line in use is important even before
# OSV lists its advisories, which can take days. Not Next.js: OSV has its advisories on release.
SECURITY_ONLY_LINES = {"django": "Django"}

# OSV's severities for GitHub's advisories, the gravest first.
SEVERITIES = ("CRITICAL", "HIGH", "MODERATE", "LOW")

# What the server installs, and where the frontend's packages are listed.
REQUIREMENTS = settings.BASE_DIR / "requirements" / "production.txt"
PACKAGE_LOCK = settings.BASE_DIR.parent / "frontend" / "package-lock.json"

OSV_BATCH_URL = "https://api.osv.dev/v1/querybatch"
OSV_ADVISORY_URL = "https://api.osv.dev/v1/vulns/{}"
OSV_PAGE_URL = "https://osv.dev/vulnerability/{}"
PYPI_URL = "https://pypi.org/pypi/{}/json"
NPM_URL = "https://registry.npmjs.org/{}/latest"
ENDOFLIFE_URL = "https://endoflife.date/api/v1/products/{}/"

# OSV takes up to 1,000 packages a call; the other lookups go this many at a time.
OSV_BATCH = 1000
WORKERS = 8


class Package(NamedTuple):
    ecosystem: str
    name: str
    version: str
    # Listed in package.json's devDependencies alone: only the build and the deploy use it.
    build_only: bool = False


class Product(NamedTuple):
    """A part of the stack whose releases lose security support on a date."""

    slug: str
    name: str
    version: str
    # Its release line, as endoflife.date names it: "6.0" of Django 6.0.10.
    cycle: str
    # The system whose own updates patch it in place, so the newest release in its line doesn't
    # apply: Ubuntu keeps its Python at 3.12.3 and backports the fixes.
    patched_by: str = ""


def package_key(ecosystem: str, name: str) -> str:
    """A package's name as both sides spell it: PyPI ignores case and treats -, _ and . alike."""
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == PYPI else name


# How pre-releases and post-releases sort around the release they belong to.
_PHASES = (("dev", -4), ("alpha", -3), ("a", -3), ("beta", -2), ("b", -2), ("rc", -1), ("c", -1), ("post", 1))


def version_key(version: str) -> tuple:
    """A version as something that sorts: 6.0.10 after 6.0.9, 1.0 the same as 1.0.0,
    2.0.0rc1 and 2.0.0-beta.1 before 2.0.0, 1.0.post1 after 1.0. Enough for the versions
    PyPI, npm and OSV give; any other suffix sorts before its release, as npm's do."""
    match = re.match(r"v?(\d+(?:\.\d+)*)(.*)", version.strip().lower())
    if not match:
        return ((), -5, ())
    release = tuple(int(part) for part in match.group(1).split("."))
    while len(release) > 1 and release[-1] == 0:
        release = release[:-1]
    rest = re.sub(r"\+.*", "", match.group(2)).lstrip(".-_")
    if not rest:
        return (release, 0, ())
    phase = next((rank for word, rank in _PHASES if rest.startswith(word)), -1)
    parts = tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.findall(r"\d+|[a-z]+", rest))
    return (release, phase, parts)


def is_newer(version: str, than: str) -> bool:
    return version_key(version) > version_key(than)


def installed_python_packages() -> list[Package]:
    """Every distribution installed where this runs, once each: on the server, the venv's,
    sub-dependencies included."""
    found = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if name:
            found.setdefault(package_key(PYPI, name), Package(PYPI, name, dist.version))
    return [found[key] for key in sorted(found)]


_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==")


def pinned_python_packages(path: Path) -> set[str]:
    """The keys of the packages a requirements file pins, and the files it includes with -r."""
    pinned = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith(("-r ", "--requirement ")):
            pinned |= pinned_python_packages(Path(path).parent / line.split(None, 1)[1])
        elif match := _PIN.match(line):
            pinned.add(package_key(PYPI, match.group(1)))
    return pinned


def frontend_packages(path: Path) -> tuple[list[Package], dict[str, Package]]:
    """The npm packages a package-lock.json lists, each name and version once, and the ones
    its package.json lists, by name, at the version installed for them."""
    entries = json.loads(Path(path).read_text(encoding="utf-8")).get("packages") or {}
    root = entries.get("") or {}
    listed_names = {*(root.get("dependencies") or {}), *(root.get("devDependencies") or {})}
    found = {}
    listed = {}
    for where, meta in entries.items():
        if not where or meta.get("link") or not meta.get("version"):
            continue
        name = meta.get("name") or where.rsplit("node_modules/", 1)[-1]
        build_only = bool(meta.get("dev"))
        # A version some path needs at runtime is a runtime package, wherever else it's listed.
        earlier = found.get((name, meta["version"]))
        package = Package(NPM, name, meta["version"], build_only and (earlier is None or earlier.build_only))
        found[(name, meta["version"])] = package
        if where == f"node_modules/{name}" and name in listed_names:
            listed[name] = package
    listed = {name: found[(name, package.version)] for name, package in listed.items()}
    return [found[key] for key in sorted(found)], listed


def products_in_use(next_version: str | None) -> list[Product]:
    """The parts of the stack the check follows the support of, at the versions in use where
    it runs; Next.js as package-lock.json gives it, and Ubuntu only on Ubuntu."""
    try:
        system = platform.freedesktop_os_release()
    except OSError:
        system = {}
    python = platform.python_version()
    # A venv made from the system's own Python, under /usr, gets its fixes from the system.
    python_patched_by = system.get("NAME", "") if sys.base_prefix == "/usr" else ""
    products = [
        Product("python", "Python", python, ".".join(python.split(".")[:2]), python_patched_by),
        Product("django", "Django", django.get_version(), ".".join(django.get_version().split(".")[:2])),
    ]
    connection.ensure_connection()
    major, minor = divmod(connection.pg_version, 10000)
    products.append(Product("postgresql", "PostgreSQL", f"{major}.{minor}", str(major)))
    if next_version:
        products.append(Product("nextjs", "Next.js", next_version, next_version.split(".")[0]))
    if system.get("ID") == "ubuntu" and system.get("VERSION_ID"):
        line = system["VERSION_ID"]
        # VERSION names the point release, "24.04.5 LTS (Noble Numbat)"; VERSION_ID only its line.
        point = (system.get("VERSION") or "").split(" ", 1)[0]
        version = point if point == line or point.startswith(f"{line}.") else line
        products.append(Product("ubuntu", "Ubuntu", version, line))
    return products


class UpdateSources:
    """The calls the check makes. transport: what answers them instead, in the tests."""

    def __init__(self, timeout=15, transport=None):
        self._client = httpx.Client(timeout=timeout, transport=transport, follow_redirects=True)

    def _json(self, url):
        response = self._client.get(url)
        response.raise_for_status()
        return response.json()

    def advisory_ids(self, packages: list[Package]) -> list[list[str]]:
        """The ids of the advisories OSV has for each package's version, in the packages' order."""
        ids = []
        for start in range(0, len(packages), OSV_BATCH):
            response = self._client.post(OSV_BATCH_URL, json={"queries": [
                {"package": {"ecosystem": package.ecosystem, "name": package.name}, "version": package.version}
                for package in packages[start:start + OSV_BATCH]
            ]})
            response.raise_for_status()
            ids += [[vuln["id"] for vuln in result.get("vulns") or []] for result in response.json()["results"]]
        if len(ids) != len(packages):
            raise ValueError(f"OSV answered for {len(ids)} of {len(packages)} packages")
        return ids

    def advisory(self, advisory_id: str) -> dict:
        return self._json(OSV_ADVISORY_URL.format(quote(advisory_id)))

    def newest_version(self, package: Package) -> str:
        if package.ecosystem == PYPI:
            return self._json(PYPI_URL.format(quote(package.name)))["info"]["version"]
        return self._json(NPM_URL.format(quote(package.name, safe="@")))["version"]

    def releases(self, product: Product) -> list[dict]:
        return self._json(ENDOFLIFE_URL.format(product.slug))["result"]["releases"]

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def check(sources, python, pinned, frontend, listed, products, today) -> tuple[list[dict], list[str]]:
    """What the check finds, and the lookups that failed, in the order the page lists them.

    python and frontend: the packages to look up advisories for; pinned, the keys of the Python
    packages the requirements pin; listed, the frontend packages package.json lists; products,
    those to look up the support of. Without OSV there's nothing to say, so its failure raises;
    any other lookup that fails is a problem, and only what it would have found is missing.
    """
    packages = [*python, *frontend]
    ids_of = sources.advisory_ids(packages)
    problems = []

    def attempt(what, lookup, *args):
        try:
            return lookup(*args)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"{what}: {type(exc).__name__}: {exc}"[:300])
            return None

    newer_candidates = [
        *(package for package in python if package_key(PYPI, package.name) in pinned),
        *listed.values(),
    ]
    advisory_ids = sorted({advisory_id for ids in ids_of for advisory_id in ids})
    with ThreadPoolExecutor(WORKERS) as pool:
        advisories = dict(zip(advisory_ids, pool.map(
            lambda advisory_id: attempt(f"OSV, {advisory_id}", sources.advisory, advisory_id), advisory_ids,
        )))
        newest = dict(zip(newer_candidates, pool.map(
            lambda package: attempt(f"{package.ecosystem}, {package.name}", sources.newest_version, package),
            newer_candidates,
        )))
        releases = dict(zip(products, pool.map(
            lambda product: attempt(f"endoflife.date, {product.name}", sources.releases, product), products,
        )))

    findings = []
    with_advisories = set()
    for package, ids in zip(packages, ids_of):
        found = [_advisory_finding(package, group) for group in _same_advisories(ids, advisories)]
        if found:
            with_advisories.add((package.ecosystem, package_key(package.ecosystem, package.name)))
            findings += found
    for product in products:
        if releases[product] is None:
            continue
        line = next((line for line in releases[product] if str(line.get("name")) == product.cycle), None)
        if line is None:
            problems.append(f"endoflife.date, {product.name}: no release line {product.cycle}")
            continue
        findings.append(_support_finding(product, line, today))
        release = _release_finding(product, line) if product.slug in SECURITY_ONLY_LINES else None
        if release is None:
            continue
        # Left out once OSV's advisories say to update to it or later: they list its fixes.
        key = package_key(PYPI, release["package"])
        fixes = [
            finding["fixed_in"] for finding in findings
            if finding["kind"] == "advisory" and finding["ecosystem"] == PYPI
            and package_key(PYPI, finding["package"]) == key and finding["fixed_in"]
        ]
        if all(is_newer(release["fixed_in"], fix) for fix in fixes):
            findings.append(release)
            # Like an advisory's fix, it says what to update to, so no newer version is offered too.
            with_advisories.add((PYPI, key))
    for package in newer_candidates:
        key = package_key(package.ecosystem, package.name)
        if newest[package] and is_newer(newest[package], package.version) and (package.ecosystem, key) not in with_advisories:
            findings.append({
                "key": f"newer:{package.ecosystem}:{key}",
                "kind": "newer",
                "priority": OPTIONAL,
                "ecosystem": package.ecosystem,
                "package": package.name,
                "installed": package.version,
                "newest": newest[package],
                "build_only": package.build_only,
            })
    return sorted(findings, key=_order), sorted(problems)


def _same_advisories(ids, advisories):
    """A package's advisories, those that are one under several ids (GHSA, PYSEC and CVE)
    together, and without the withdrawn; an advisory whose details failed is just its id."""
    groups = []
    for advisory_id in ids:
        details = advisories.get(advisory_id) or {"id": advisory_id}
        if details.get("withdrawn"):
            continue
        names = {advisory_id, *(details.get("aliases") or [])}
        merged = [group for group in groups if group[0] & names]
        for group in merged:
            groups.remove(group)
        groups.append((names.union(*(group[0] for group in merged)), [
            *(member for group in merged for member in group[1]), details,
        ]))
    return [members for _, members in groups]


def _fixed_versions(members, package):
    fixed = set()
    for member in members:
        for affected in member.get("affected") or []:
            listed = affected.get("package") or {}
            if listed.get("ecosystem") != package.ecosystem:
                continue
            if package_key(package.ecosystem, listed.get("name") or "") != package_key(package.ecosystem, package.name):
                continue
            for span in affected.get("ranges") or []:
                fixed |= {event["fixed"] for event in span.get("events") or [] if event.get("fixed")}
    return fixed


def _advisory_finding(package, members):
    main = next((member for member in members if member["id"].startswith("GHSA-")), None)
    main = main or min(members, key=lambda member: member["id"])
    names = {name for member in members for name in (member["id"], *(member.get("aliases") or []))}
    cves = sorted(name for name in names if name.startswith("CVE-"))
    severity = next((
        member["database_specific"]["severity"] for member in members
        if (member.get("database_specific") or {}).get("severity") in SEVERITIES
    ), "")
    read = any("affected" in member or "summary" in member or "details" in member for member in members)
    fixed_in = min(
        (version for version in _fixed_versions(members, package) if is_newer(version, package.version)),
        key=version_key, default="",
    )
    if not read:
        summary = "OSV's details of it couldn't be read; see the problems below."
    else:
        summary = main.get("summary") or (main.get("details") or "").strip().split("\n", 1)[0]
    # A MAL- entry is a package published to do harm: there's no fixed version, only removing it.
    malicious = any(name.startswith("MAL-") for name in names)
    priority = IMPORTANT if malicious or (read and fixed_in and not package.build_only) else PLAN
    return {
        "key": f"advisory:{package.ecosystem}:{package_key(package.ecosystem, package.name)}:{main['id']}",
        "kind": "advisory",
        "priority": priority,
        "ecosystem": package.ecosystem,
        "package": package.name,
        "installed": package.version,
        "fixed_in": fixed_in,
        "build_only": package.build_only,
        "advisory": main["id"],
        "cve": cves[0] if cves else "",
        "severity": severity,
        "summary": summary[:300],
        "url": OSV_PAGE_URL.format(main["id"]),
    }


def _support_finding(product, line, today):
    """When the release line in use loses security support, line being endoflife.date's entry
    for it; with no priority while that's further off than PLAN_WITHIN."""
    ends = line.get("eolFrom") or ""
    ends_on = date.fromisoformat(ends) if ends else None
    priority = ""
    if line.get("isEol") is True or (ends_on and ends_on - today <= IMPORTANT_WITHIN):
        priority = IMPORTANT
    elif ends_on and ends_on - today <= PLAN_WITHIN:
        priority = PLAN
    return {
        "key": f"support:{product.slug}:{product.cycle}",
        "kind": "support",
        "priority": priority,
        "product": product.name,
        "installed": product.version,
        "cycle": product.cycle,
        "ends": ends,
        "newest": "" if product.patched_by else str((line.get("latest") or {}).get("name") or ""),
        "patched_by": product.patched_by,
    }


def _release_finding(product, line):
    """The newest release in the line in use, when it's newer than the one installed and the
    line gets security and data-loss fixes only; None otherwise."""
    latest = line.get("latest") or {}
    newest = str(latest.get("name") or "")
    if line.get("isEoas") is not True or not newest or not is_newer(newest, product.version):
        return None
    package = SECURITY_ONLY_LINES[product.slug]
    return {
        "key": f"release:{PYPI}:{package_key(PYPI, package)}:{newest}",
        "kind": "release",
        "priority": IMPORTANT,
        "ecosystem": PYPI,
        "package": package,
        "installed": product.version,
        "cycle": product.cycle,
        "fixed_in": newest,
        "build_only": False,
        "advisory": f"{product.name} {newest}",
        "cve": "",
        "severity": "",
        "summary": (
            f"{product.name} {product.cycle} now gets security and data-loss fixes only, so every new "
            f"{product.cycle} release has some. The release notes list them; OSV may not yet."
        ),
        "url": latest.get("link") or f"https://pypi.org/project/{quote(package)}/{quote(newest)}/",
    }


_KINDS = ("advisory", "release", "support", "newer")
_PRIORITIES = (IMPORTANT, PLAN, OPTIONAL, "")


def severity_rank(finding) -> int:
    severity = finding.get("severity") or ""
    return SEVERITIES.index(severity) if severity in SEVERITIES else len(SEVERITIES)


def _order(finding):
    return (
        _PRIORITIES.index(finding["priority"]),
        _KINDS.index(finding["kind"]),
        severity_rank(finding),
        (finding.get("package") or finding.get("product") or "").casefold(),
        finding["key"],
    )


def gather_and_check(sources, today) -> tuple[list[dict], list[str], int, int]:
    """Reads what's installed where this runs and checks it: the findings, the problems, and
    how many Python and frontend packages were looked up."""
    problems = []
    python = installed_python_packages()
    try:
        pinned = pinned_python_packages(REQUIREMENTS)
    except OSError as exc:
        pinned = set()
        problems.append(f"{REQUIREMENTS.name} couldn't be read, so no Python package has a newest version: {exc}")
    try:
        frontend, listed = frontend_packages(PACKAGE_LOCK)
    except (OSError, ValueError) as exc:
        frontend, listed = [], {}
        problems.append(f"The frontend's package-lock.json couldn't be read, so no npm package was checked: {exc}")
    next_package = listed.get("next")
    products = products_in_use(next_package.version if next_package else None)
    findings, found_problems = check(sources, python, pinned, frontend, listed, products, today)
    return findings, sorted(problems + found_problems), len(python), len(frontend)
