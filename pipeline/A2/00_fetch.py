"""Acquire and verify the selected Ghana atlas input files."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
from itertools import zip_longest
import os
from pathlib import Path, PurePosixPath
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import yaml


SCRIPT_DIR = Path(__file__).resolve().parent
PIPELINE_DIR = SCRIPT_DIR.parent if SCRIPT_DIR.name == "A2" else SCRIPT_DIR
CHUNK_SIZE = 1024 * 1024
DIGEST_LENGTHS = {"md5": 32, "sha256": 64}
RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
SAFE_COMPONENT = re.compile(r"[\w.-]+", re.ASCII)


class FetchError(Exception):
    """A download response or local file failed validation."""


@dataclass(frozen=True)
class Pin:
    path: PurePosixPath
    url: str
    size: int
    algorithm: str
    digest: str


def secure_url(url):
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.hostname and parsed.username is None


class HttpsRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not secure_url(newurl):
            raise FetchError("redirect to a URL outside public HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def load_pins(catalogue, source_ids):
    document = yaml.safe_load(catalogue.read_text(encoding="utf-8"))
    if document["schema_version"] != 1:
        raise ValueError("unsupported source catalogue schema")

    selected = {
        source_id: source["files"]
        for source_id, source in document["sources"].items()
        if source["state"] == "selected"
    }
    unknown = set(source_ids) - selected.keys()
    if unknown:
        raise ValueError(f"sources are unknown or unselected: {', '.join(sorted(unknown))}")

    groups = []
    used_paths = set()
    for source_id, entries in selected.items():
        if source_ids and source_id not in source_ids:
            continue
        if not SAFE_COMPONENT.fullmatch(source_id) or source_id in {".", ".."} or not entries:
            raise ValueError(f"invalid or empty selected source: {source_id}")

        group = []
        for entry in entries:
            relative = PurePosixPath(entry["path"])
            if relative.is_absolute() or not relative.parts or any(
                not SAFE_COMPONENT.fullmatch(part) or part == ".." or part.endswith(".")
                or PurePosixPath(part).suffix.lower() == ".part"
                for part in relative.parts
            ):
                raise ValueError(f"invalid path in {source_id}: {entry['path']}")

            path = PurePosixPath(source_id) / relative
            url = entry["url"]
            size = entry["bytes"]
            algorithm = entry["checksum"]["algorithm"]
            digest = entry["checksum"]["value"].lower()
            if not secure_url(url) or type(size) is not int or size <= 0:
                raise ValueError(f"missing HTTPS URL or positive byte count for {path}")
            digest_length = DIGEST_LENGTHS.get(algorithm, 0)
            if not digest_length or len(digest) != digest_length or not re.fullmatch("[0-9a-f]+", digest):
                raise ValueError(f"invalid {algorithm} checksum for {path}")

            key = path.as_posix().casefold()
            if key in used_paths:
                raise ValueError(f"duplicate destination: {path}")
            used_paths.add(key)
            group.append(Pin(path, url, size, algorithm, digest))
        groups.append(group)

    # Take one file from each source in turn when starting worker jobs.
    pins = [pin for batch in zip_longest(*groups) for pin in batch if pin is not None]
    if not pins:
        raise ValueError("no selected files")
    return pins


def file_problem(path, pin):
    try:
        actual_size = path.stat().st_size
    except FileNotFoundError:
        return "missing"
    if actual_size != pin.size:
        return f"expected {pin.size} bytes, found {actual_size}"
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, lambda: hashlib.new(pin.algorithm, usedforsecurity=False))
    if digest.hexdigest() != pin.digest:
        return f"{pin.algorithm} mismatch (found {digest.hexdigest()})"
    return None


def response_bounds(response, offset, pin):
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding != "identity":
        raise FetchError(f"unexpected Content-Encoding {encoding!r}")

    if response.status == 200:
        start, end = 0, pin.size
    elif response.status == 206 and offset:
        value = response.headers.get("Content-Range", "")
        match = RANGE.fullmatch(value)
        if not match:
            raise FetchError(f"invalid Content-Range {value!r}")
        start, last, total = map(int, match.groups())
        if not (start == offset and start <= last < total == pin.size):
            raise FetchError(f"unexpected Content-Range {value!r} at byte {offset}")
        end = last + 1
    else:
        raise FetchError(f"unexpected HTTP status {response.status}")

    length = response.headers.get("Content-Length")
    if length is not None and length != str(end - start):
        raise FetchError(f"expected Content-Length {end - start}, received {length!r}")
    return start, end


def transfer(pin, partial, timeout):
    offset = partial.stat().st_size if partial.exists() else 0
    headers = {"Accept-Encoding": "identity", "User-Agent": "Ghana-Resource-Atlas/1.0"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = Request(pin.url, headers=headers)
    opener = build_opener(HttpsRedirectHandler())
    with opener.open(request, timeout=timeout) as response:
        start, end = response_bounds(response, offset, pin)
        position = start
        with partial.open("ab" if start else "wb") as output:
            while block := response.read(CHUNK_SIZE):
                position += len(block)
                if position > end:
                    raise FetchError(f"response exceeded its ending byte {end - 1}")
                output.write(block)
        if position != end:
            raise FetchError(f"response ended after {position} bytes, expected {end}")
    if end != pin.size:
        raise FetchError(f"response only reached byte {end - 1}; continuing from byte {end}")


def resolved_path(path):
    resolved = path.resolve()
    if os.name != "nt":
        return resolved

    # Windows realpath may retain the extended prefix for a missing file if
    # another thread creates its parent directory during resolution.
    value = str(resolved)
    if value.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + value.removeprefix("\\\\?\\UNC\\"))
    if re.match(r"\\\\\?\\[A-Za-z]:\\", value):
        return Path(value.removeprefix("\\\\?\\"))
    return resolved


def fetch(pin, raw_dir, *, verify_only, attempts, timeout):
    path = raw_dir.joinpath(*pin.path.parts)
    partial = path.with_name(f"{path.name}.part")
    if any(not resolved_path(item).is_relative_to(raw_dir) for item in (path, partial)):
        raise FetchError("destination escapes the raw directory")

    problem = file_problem(path, pin)
    if problem is None:
        return "verified"
    if verify_only:
        raise FetchError(problem)
    if problem != "missing":
        path.unlink()
        print(f"REPLACE {pin.path} ({problem})", flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)

    for attempt in range(1, attempts + 1):
        try:
            if not partial.exists() or partial.stat().st_size < pin.size:
                transfer(pin, partial, timeout)
            problem = file_problem(partial, pin)
            if problem is not None:
                partial.unlink()
                raise FetchError(problem)
            partial.replace(path)
            return "downloaded"
        except HTTPError as exc:
            exc.close()
            if exc.code == 416 and partial.exists():
                partial.unlink()
            elif exc.code not in {408, 429} and exc.code < 500:
                raise FetchError(f"HTTP {exc.code} {exc.reason}") from exc
            problem = f"HTTP {exc.code} {exc.reason}"
        except (FetchError, URLError, HTTPException, OSError) as exc:
            problem = str(exc)

        if attempt < attempts:
            print(f"RETRY {pin.path} ({attempt}/{attempts}: {problem})", flush=True)
            time.sleep(min(2 ** (attempt - 1), 30))
    raise FetchError(problem)


@contextmanager
def acquisition_lock(raw_dir):
    """Protect resumable files from concurrent writers, including after an interruption."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    with (raw_dir / ".fetch.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise FetchError(f"cannot lock {raw_dir}: {exc}") from exc
        yield


def run(pins, raw_dir, args):
    counts = {"verified": 0, "downloaded": 0, "failed": 0}
    verified_bytes = 0
    lock = nullcontext() if args.verify_only else acquisition_lock(raw_dir)
    with lock, ThreadPoolExecutor(max_workers=args.jobs) as executor:
        pending = {
            executor.submit(
                fetch, pin, raw_dir, verify_only=args.verify_only,
                attempts=args.attempts, timeout=args.timeout,
            ): pin
            for pin in pins
        }
        try:
            for job in as_completed(pending):
                pin = pending[job]
                try:
                    result = job.result()
                except (FetchError, OSError) as exc:
                    print(f"FAILED {pin.path}: {exc}", file=sys.stderr, flush=True)
                    counts["failed"] += 1
                else:
                    counts[result] += 1
                    verified_bytes += pin.size
                    print(f"{result.upper()} {pin.path} ({pin.size} bytes)", flush=True)
        except KeyboardInterrupt:
            executor.shutdown(wait=True, cancel_futures=True)
            raise

    print(
        f"{counts['downloaded']} downloaded, {counts['verified']} already verified, "
        f"{counts['failed']} failed; {verified_bytes} bytes match the catalogue."
    )
    return int(counts["failed"] > 0)


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalogue", type=Path, default=PIPELINE_DIR / "sources.yaml")
    parser.add_argument("--raw-dir", type=Path, default=PIPELINE_DIR / "raw")
    parser.add_argument("--source", action="append", default=[], help="Only acquire this selected source (repeatable).")
    parser.add_argument("--verify-only", action="store_true", help="Check local files without downloads or changes.")
    parser.add_argument("--jobs", type=positive_int, default=8, help="Parallel file operations (default: 8).")
    parser.add_argument("--attempts", type=positive_int, default=4, help="Attempts per file (default: 4).")
    parser.add_argument("--timeout", type=positive_int, default=45, help="Socket timeout in seconds (default: 45).")
    args = parser.parse_args()

    try:
        pins = load_pins(args.catalogue, args.source)
        return run(pins, resolved_path(args.raw_dir), args)
    except (FetchError, OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as exc:
        print(f"Fetch could not start: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Partial files are available for the next run.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
