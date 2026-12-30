"""Resolve and verify immutable Hermes and Catalog inputs for native acceptance."""

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

UPSTREAM = "NousResearch/hermes-agent"
API = "https://api.github.com/"
PREFIX = f"repos/{UPSTREAM}/"
CATALOG_URL = "https://hermes-assets.nousresearch.com/api/plugin-catalog.json"
PLUGIN_REPO = "https://github.com/cnkang/hermes-plugin-qdrant-memory"
MINIMUM_VERSION = "v1.0.1"
MINIMUM = "1432f26bd6df5474ce36fb3c77acf4555de283c7"
STABLE_FLOOR_VERSION = "v1.1.2"
STABLE_FLOOR = "d8778557d325ba4ad5c7da02ec9717c7e7b72e66"
STABLE_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
CANARY_TAG = re.compile(
    r"canary\.([0-9]{8}T[0-9]{6}Z)-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
)
SHA = re.compile(r"[0-9a-f]{40}")
TRANSIENT = {429, 500, 502, 503, 504}


class ResolutionError(RuntimeError):
    """Report an input that cannot be trusted for native acceptance."""


def require(condition, message):
    """Fail closed when a verification condition is not satisfied."""
    if not condition:
        raise ResolutionError(message)


def sha(value):
    """Return a full lowercase Git commit or object identifier."""
    require(isinstance(value, str) and SHA.fullmatch(value) is not None, "invalid Git identifier")
    return value


def version(tag):
    """Parse a strict stable semantic-version tag."""
    require(isinstance(tag, str), "invalid stable release tag")
    match = STABLE_TAG.fullmatch(tag)
    require(match is not None, "invalid stable release tag")
    return tuple(int(part) for part in match.groups())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects away from the fixed metadata endpoints."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Reject every redirect instead of following another host."""
        return None


def fetch_json(url):
    """Fetch bounded public JSON with at most two retries for transient failures."""
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "native_http_response", root / "qdrant_memory" / "http_response.py"
    )
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    opener = urllib.request.build_opener(NoRedirect())
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "qdrant-memory-native-acceptance",
        },
    )
    for attempt in range(3):
        try:
            with opener.open(request, timeout=30) as response:
                policy.require_identity(response)
                body = bytearray()
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    body.extend(chunk)
                    require(len(body) <= 32 * 1024 * 1024, "metadata too large")
                return policy.parse_json(bytes(body))
        except urllib.error.HTTPError as exc:
            if exc.code not in TRANSIENT or attempt == 2:
                raise ResolutionError(f"metadata request failed with HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise ResolutionError("metadata request failed after transient errors") from None
        time.sleep(2**attempt)
    raise ResolutionError("metadata request failed")


def fetch_gh(path):
    """Read public metadata through the runner's authenticated, read-only GitHub CLI."""
    filters = {
        "releases/latest": (
            "{id,tag_name,draft,prerelease,published_at,immutable,html_url,target_commitish}"
        )
    }
    endpoint = path.removeprefix(PREFIX)
    if endpoint.startswith("compare/"):
        selected = "{status,merge_base_commit:{sha:.merge_base_commit.sha}}"
    else:
        selected = filters.get(endpoint, ".")
    for attempt in range(3):
        result = subprocess.run(
            ["gh", "api", path, "--jq", selected],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        transient = re.search(
            r"HTTP (429|500|502|503|504)|timeout|timed out|connection reset|TLS handshake",
            result.stderr,
            re.IGNORECASE,
        )
        if not transient or attempt == 2:
            raise ResolutionError(f"GitHub metadata request failed for {endpoint}")
        time.sleep(2**attempt)
    raise ResolutionError("GitHub metadata request failed")


class Metadata:
    """Read public metadata directly or from a runner-prepared data snapshot."""

    def __init__(self, snapshot=None, *, gh=False):
        """Use only the supplied snapshot when one is present."""
        self.snapshot = snapshot
        self.gh = gh

    def api(self, endpoint):
        """Read one endpoint belonging to the official Hermes repository."""
        path = PREFIX + endpoint
        if self.gh:
            return fetch_gh(path)
        if self.snapshot is not None:
            require(path in self.snapshot, f"missing metadata for {endpoint}")
            value = self.snapshot[path]
            require(value is not None, f"unavailable metadata for {endpoint}")
            return value
        return fetch_json(API + path)

    def catalog(self):
        """Read the live published Hermes Plugin Catalog."""
        if self.snapshot is not None:
            value = self.snapshot.get("catalog")
            require(value is not None, "published Catalog metadata is unavailable")
            return value
        return fetch_json(CATALOG_URL)


def release_commit(meta, release, *, canary=False):
    """Verify a published immutable release and peel its tag to a commit."""
    require(isinstance(release, dict), "invalid release metadata")
    tag = release.get("tag_name")
    if canary:
        require(
            isinstance(tag, str) and CANARY_TAG.fullmatch(tag) is not None, "invalid canary tag"
        )
        require(release.get("prerelease") is True, "canary release is not a prerelease")
    else:
        version(tag)
        require(release.get("prerelease") is False, "stable release is marked as prerelease")
    require(release.get("draft") is False, "release is a draft")
    require(bool(release.get("published_at")), "release is not published")
    require(release.get("immutable") is True, "release is not immutable")
    require(
        release.get("html_url") == f"https://github.com/{UPSTREAM}/releases/tag/{tag}",
        "release does not belong to the official Hermes repository",
    )
    require(isinstance(release.get("id"), int), "release identifier is missing")

    ref = meta.api(f"git/ref/tags/{tag}")
    require(isinstance(ref, dict) and ref.get("ref") == f"refs/tags/{tag}", "tag ref mismatch")
    obj = ref.get("object")
    for _ in range(4):
        require(isinstance(obj, dict), "invalid tag object")
        identifier = sha(obj.get("sha"))
        if obj.get("type") == "commit":
            break
        require(obj.get("type") == "tag", "release tag does not point to a commit")
        annotated = meta.api(f"git/tags/{identifier}")
        require(
            isinstance(annotated, dict)
            and annotated.get("sha") == identifier
            and annotated.get("tag") == tag,
            "annotated tag mismatch",
        )
        obj = annotated.get("object")
        message = annotated.get("message", "")
        try:
            details = json.loads(message)
        except (TypeError, ValueError):
            details = None
        if isinstance(details, dict):
            if "commit" in details:
                require(
                    isinstance(obj, dict) and details["commit"] == obj.get("sha"),
                    "annotated tag records a different commit",
                )
            if not canary and "version" in details:
                require(details["version"] == tag[1:], "annotated tag records a different version")
            if "releaseId" in details:
                require(details["releaseId"] == release["id"], "annotated tag release mismatch")
    else:
        raise ResolutionError("release tag nesting is too deep")

    target = release.get("target_commitish")
    if isinstance(target, str) and SHA.fullmatch(target):
        require(target == identifier, "release target differs from its tag")
    return {
        "version": tag,
        "sha": identifier,
        "release_id": release["id"],
        "published_at": release["published_at"],
    }


def require_ancestor(meta, base, head):
    """Require the later Hermes revision to contain the earlier trusted revision."""
    if base == head:
        return
    comparison = meta.api(f"compare/{sha(base)}...{sha(head)}?per_page=1")
    require(isinstance(comparison, dict), "invalid Hermes comparison")
    merge_base = comparison.get("merge_base_commit") or {}
    require(
        comparison.get("status") == "ahead" and merge_base.get("sha") == base,
        "Hermes revision does not descend from the expected base",
    )


def catalog_entry(payload):
    """Extract and validate the published Qdrant Memory Catalog entry."""
    require(
        isinstance(payload, dict) and isinstance(payload.get("entries"), list), "invalid Catalog"
    )
    removed = payload.get("removed", [])
    require(isinstance(removed, list), "invalid Catalog removal list")
    require(
        not any(isinstance(item, dict) and item.get("name") == "qdrant-memory" for item in removed),
        "Qdrant Memory was removed from the Catalog",
    )
    matches = [
        item
        for item in payload["entries"]
        if isinstance(item, dict) and item.get("name") == "qdrant-memory"
    ]
    require(len(matches) == 1, "Catalog must contain exactly one Qdrant Memory entry")
    entry = matches[0]
    require(entry.get("repo") == PLUGIN_REPO, "Catalog entry names a different repository")
    plugin_version = entry.get("version")
    require(
        isinstance(plugin_version, str)
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", plugin_version) is not None,
        "invalid Catalog plugin version",
    )
    return {
        "sha": sha(entry.get("sha")),
        "version": plugin_version,
        "source": CATALOG_URL,
    }


def resolve(meta, *, canary=False, hosts_only=False):
    """Resolve all host lanes once so every job uses the same recorded inputs."""
    main_ref = meta.api("git/ref/heads/main")
    require(
        isinstance(main_ref, dict) and main_ref.get("ref") == "refs/heads/main",
        "Hermes main ref mismatch",
    )
    main = sha((main_ref.get("object") or {}).get("sha"))
    hosts = {"minimum": {"version": MINIMUM_VERSION, "sha": MINIMUM}}

    stable = release_commit(meta, meta.api("releases/latest"))
    selected = version(stable["version"])
    floor = version(STABLE_FLOOR_VERSION)
    require(selected >= floor, "latest stable Hermes is older than the reviewed floor")
    if selected == floor:
        require(stable["sha"] == STABLE_FLOOR, "reviewed stable Hermes tag changed commit")
    require_ancestor(meta, MINIMUM, stable["sha"])
    require_ancestor(meta, stable["sha"], main)
    hosts["latest-stable"] = stable
    hosts["latest-main"] = {"version": "main", "sha": main}

    result = {"hosts": hosts, "errors": {}}
    if not hosts_only:
        result["catalog"] = catalog_entry(meta.catalog())
    if canary:
        try:
            releases = meta.api("releases?per_page=100")
            require(isinstance(releases, list), "invalid release list")
            candidates = [
                item
                for item in releases
                if isinstance(item, dict)
                and item.get("draft") is False
                and item.get("prerelease") is True
                and isinstance(item.get("tag_name"), str)
                and CANARY_TAG.fullmatch(item["tag_name"])
                and item.get("published_at")
            ]
            require(bool(candidates), "no published Hermes canary release found")
            newest = max(candidates, key=lambda item: CANARY_TAG.fullmatch(item["tag_name"])[1])
            hosts["canary"] = release_commit(meta, newest, canary=True)
        except (ResolutionError, KeyError, TypeError, ValueError) as exc:
            result["errors"]["canary"] = str(exc)
    return result


def main():
    """Write resolved inputs and print an audit record."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--canary", action="store_true")
    parser.add_argument("--gh", action="store_true")
    parser.add_argument("--hosts-only", action="store_true")
    args = parser.parse_args()
    if args.gh and args.snapshot:
        parser.error("--gh and --snapshot are mutually exclusive")
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8")) if args.snapshot else None
    result = resolve(Metadata(snapshot, gh=args.gh), canary=args.canary, hosts_only=args.hosts_only)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (ResolutionError, subprocess.SubprocessError) as error:
        sys.exit(f"Hermes input resolution failed: {error}")
