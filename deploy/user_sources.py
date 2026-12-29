"""Read explicit supplemental membership sources and record their provenance."""

import base64
import hashlib
import re
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import httpx

MAX_BYTES = 2 * 1024 * 1024


def download(url):
    with httpx.Client(timeout=30) as client:
        for _ in range(6):
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.username or parsed.password:
                raise ValueError("User-list URLs must use HTTPS without embedded credentials")
            with client.stream("GET", url) as response:
                if response.is_redirect:
                    url = str(response.url.join(response.headers["location"]))
                    continue
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        raise ValueError("User-list source exceeds 2 MiB")
                return bytes(data)
    raise ValueError("Too many user-list URL redirects")


def load_source(location, fetch, get_url=download):
    """Resolve a GitHub ref once, or checksum the bytes read from a file/URL."""
    parsed = urlsplit(location)
    provenance = {"location": location}
    if parsed.scheme == "github":
        parts = parsed.path.strip("/").split("/", 1)
        owner, repo = parsed.netloc, parts[0]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
            raise ValueError("Use github://OWNER/REPO/path/to/users.yaml?ref=BRANCH")
        path = parts[1] if len(parts) > 1 else "users.yaml"
        query = parse_qs(parsed.query, keep_blank_values=True)
        if (
            set(query) - {"ref"}
            or ("ref" in query and (len(query["ref"]) != 1 or not query["ref"][0]))
            or parsed.fragment
        ):
            raise ValueError("GitHub sources accept only a single nonempty ref parameter")
        repository = f"{owner}/{repo}"
        ref = query["ref"][0] if "ref" in query else fetch(f"repos/{repository}")["default_branch"]
        commit = fetch(f"repos/{repository}/commits/{quote(ref, safe='')}")["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("Invalid GitHub source revision")
        result = fetch(f"repos/{repository}/contents/{quote(path, safe='/')}?ref={commit}")
        if result.get("encoding") != "base64":
            raise ValueError("Expected a GitHub file with base64 content")
        data = base64.b64decode("".join(result["content"].split()), validate=True)
        provenance.update(repository=repository, path=path, commit=commit)
    elif parsed.scheme == "https":
        if parsed.username or parsed.password:
            raise ValueError("Do not embed credentials in a user-list URL; use github:// for private repos")
        data = get_url(location)
    elif parsed.scheme:
        raise ValueError("Use a local path, HTTPS URL, or github:// source")
    else:
        path = Path(location).expanduser().resolve()
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        provenance["location"] = str(path)
    if len(data) > MAX_BYTES:
        raise ValueError("User-list source exceeds 2 MiB")
    provenance["sha256"] = hashlib.sha256(data).hexdigest()
    return data.decode("utf-8"), provenance
