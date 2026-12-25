# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import ssl
import tarfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
import zipfile

from .system import SetupError, Cancelled, digest, plain, replace_with_retry


def tls_context():
    context = ssl.create_default_context()
    # Keep system trust (including organisation certificates) and add the bundled
    # public CA roots. Never disable certificate or hostname verification.
    try:
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    except ImportError:
        pass
    return context


def download(url, destination: Path, expected_sha256: str, emit, cancel, *, allow_http=False):
    if urlparse(url).scheme != "https" and not allow_http:
        raise SetupError("INSECURE_DOWNLOAD", "The download address must use HTTPS.")
    if len(expected_sha256) != 64:
        raise SetupError("UNVERIFIED_DOWNLOAD", "The release does not contain a verified download digest.")
    destination = plain(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and digest(destination) == expected_sha256:
        emit("download", "Using the verified download already on this computer", 100)
        return destination
    part = destination.with_name(destination.name + ".part")
    offset = part.stat().st_size if part.exists() else 0
    if offset and digest(part) == expected_sha256:
        replace_with_retry(part, destination, seconds=60)
        emit("download", "Recovered the complete verified download", 100)
        return destination
    headers = {"User-Agent": "ProjectMemorySetup/6.3", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=30, context=tls_context()) as response:
            if response.status != 206:
                offset = 0
            elif not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                raise SetupError("DOWNLOAD_RANGE", "The download server returned an unexpected range.", "Remove this partial download from setup's cache and try again.")
            length = response.headers.get("Content-Length")
            total = offset + int(length) if length and length.isdigit() else None
            if total and total > 6 * 1024**3:
                raise SetupError("DOWNLOAD_TOO_LARGE", "This download exceeds the expected package size.")
            completed, started, last = offset, time.monotonic(), 0.0
            with part.open("ab" if offset else "wb") as stream:
                while True:
                    if cancel.is_set():
                        raise Cancelled()
                    chunk = response.read(512 * 1024)
                    if not chunk:
                        break
                    stream.write(chunk)
                    completed += len(chunk)
                    now = time.monotonic()
                    if now - last > .15:
                        speed = (completed - offset) / max(now - started, .1)
                        label = f"Downloaded {completed / 1024**2:.1f} MB"
                        if total:
                            label += f" of {total / 1024**2:.1f} MB"
                        label += f" · {speed / 1024**2:.1f} MB/s"
                        emit("download", label, min(99, int(100 * completed / total)) if total else None)
                        last = now
                stream.flush(); os.fsync(stream.fileno())
            if total is not None and completed != total:
                raise SetupError("DOWNLOAD_INTERRUPTED", "The download ended before it was complete.", "Check your internet connection and choose Retry. The downloaded portion is retained.")
    except (urllib.error.URLError, OSError) as error:
        if isinstance(getattr(error, 'reason', error), ssl.SSLCertVerificationError):
            raise SetupError("DOWNLOAD_CERTIFICATE", "The download server's certificate could not be verified.", "Check the computer's date and your organisation's proxy certificates. Keep certificate verification enabled.") from error
        raise SetupError("DOWNLOAD_FAILED", f"The download could not finish: {error}", "Check your connection, proxy or organisation download policy, then retry.") from error
    emit("download", "Verifying the downloaded package", None)
    if digest(part) != expected_sha256:
        # Only the installer's explicitly named partial file is discarded.
        part.unlink()
        raise SetupError("DOWNLOAD_INTEGRITY", "The downloaded file failed its integrity check.", "Retry the download. Nothing from this file was installed.")
    replace_with_retry(part, destination, seconds=60)
    emit("download", "Download verified", 100)
    return destination


ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def is_zstd(archive: Path) -> bool:
    """A Zstandard file (Ollama's Linux downloads), told by its first four bytes, not by its name."""
    try:
        with open(archive, "rb") as stream:
            return stream.read(4) == ZSTD_MAGIC
    except OSError:
        return False


def zstd_reader(raw):
    """A stream that unpacks Zstandard from `raw`: the zstandard package (in the built Linux Setup), else Python's own
    compression.zstd (3.14 and newer). A window of up to 2 GB, so an archive packed with a long window still opens."""
    try:
        import zstandard
    except ImportError:
        try:
            from compression import zstd
        except ImportError:
            raise SetupError("ARCHIVE_FORMAT", "This Setup cannot unpack .tar.zst archives.",
                             "Use the complete Linux package of Project Memory Setup.") from None
        return zstd.ZstdFile(raw, mode="rb", options={zstd.DecompressionParameter.window_log_max: 31})
    return zstandard.ZstdDecompressor(max_window_size=2**31).stream_reader(raw)


def extract_archive(archive: Path, destination: Path, *, max_bytes=8 * 1024**3):
    """Extract only into a new staging directory; never over an existing tree."""
    destination = plain(destination)
    destination.mkdir(parents=True, exist_ok=False)
    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as source:
                entries = source.infolist()
                if sum(e.file_size for e in entries) > max_bytes:
                    raise SetupError("ARCHIVE_TOO_LARGE", "The archive exceeds the extraction limit.")
                for entry in entries:
                    name = PurePosixPath(entry.filename.replace("\\", "/"))
                    if name.is_absolute() or ".." in name.parts or any(":" in p for p in name.parts):
                        raise SetupError("ARCHIVE_PATH", "An archive contains an unsafe file path.")
                    mode = entry.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        raise SetupError("ARCHIVE_LINK", "Symbolic links are not supported in this ZIP package.")
                    target = destination.joinpath(*name.parts)
                    if entry.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with source.open(entry) as reader, target.open("xb") as writer:
                            shutil.copyfileobj(reader, writer)
                        if os.name != "nt":
                            os.chmod(target, 0o600 | (mode & 0o111))
        elif is_zstd(archive):
            # Linux: Ollama ships its Linux builds as .tar.zst, which this Python's tarfile cannot open. One pass
            # through the stream, each entry checked by the same "data" filter, the running size kept under the
            # limit; anything wrong removes the whole new folder (below).
            with open(archive, "rb") as raw, zstd_reader(raw) as stream, tarfile.open(fileobj=stream, mode="r|") as source:
                total = 0
                for member in source:
                    total += max(0, member.size)
                    if total > max_bytes:
                        raise SetupError("ARCHIVE_TOO_LARGE", "The archive exceeds the extraction limit.")
                    source.extract(member, destination, filter="data")
        else:
            with tarfile.open(archive, "r:*") as source:
                members = source.getmembers()
                if sum(e.size for e in members) > max_bytes:
                    raise SetupError("ARCHIVE_TOO_LARGE", "The archive exceeds the extraction limit.")
                source.extractall(destination, filter="data")
    except Exception:
        # This directory was created exclusively by this invocation.
        shutil.rmtree(destination)
        raise


def ollama_request(endpoint, route, payload=None, timeout=10):
    url = endpoint.rstrip("/") + "/api/" + route
    raw = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=raw, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def pull_model(endpoint, model, emit, cancel):
    request = urllib.request.Request(endpoint.rstrip("/") + "/api/pull",
                                     data=json.dumps({"model": model, "stream": True}).encode(),
                                     headers={"Content-Type": "application/json"})
    layers, success = {}, False
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            for line in response:
                if cancel.is_set():
                    raise Cancelled()
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("error"):
                    raise SetupError("MODEL_DOWNLOAD", event["error"], "Check network access and retry. Ollama can resume model downloads.")
                if "total" in event and "digest" in event:
                    layers[event["digest"]] = (event.get("completed", 0), event["total"])
                    done,total=layers[event['digest']]
                    number=list(layers).index(event['digest'])+1
                    emit("model", f"Downloading search model · file {number}: {done / 1024**2:.1f} / {total / 1024**2:.1f} MB",
                         min(99, int(100 * done / total)) if total else None)
                else:
                    emit("model", event.get("status", "Preparing search model"), None)
                success = event.get("status") == "success"
    except (OSError, ValueError, urllib.error.URLError) as error:
        raise SetupError("MODEL_DOWNLOAD", f"Search model download interrupted: {error}", "Check your connection and choose Retry.") from error
    if not success:
        raise SetupError("MODEL_INCOMPLETE", "Ollama did not confirm a completed model download.", "Retry the model download.")
    emit("model", "Search model downloaded and verified by Ollama", 100)


# 6.6.6 (F29, F30): the same runner options and keep-alive the engine and the Cowork bridge
# send (memory_db.EMBED_OPTIONS / EMBED_KEEP_ALIVE). Ollama reloads a model whenever a request
# names different options, so Setup's check must not leave it loaded differently.
# 7.8.0: a 2,048-token context (was 4,096). Notes are far shorter (the longest seen is about 650 tokens), and the
# smaller context lets the model fit a small graphics card beside the system's own use instead of falling back to
# the processor. Every caller sends exactly these options.
EMBED_OPTIONS = {"num_ctx": 2048}
EMBED_KEEP_ALIVE = "30m"


def embed_body(model, texts):
    # 6.6.7 (F34): how long the model stays loaded follows its share of this computer's memory,
    # exactly as the engine's requests say (memory_db.keep_alive_for); unknown models 30 minutes.
    from .search_model import keep_alive_for
    return {"model": model, "input": list(texts), "options": dict(EMBED_OPTIONS), "keep_alive": keep_alive_for(model)}


def unload_body(model):
    """7.8.0: unload the model now (the picker's Measure). With the same options as every other request, so Ollama
    does not load it again with other options only to unload it."""
    return {"model": model, "input": [], "options": dict(EMBED_OPTIONS), "keep_alive": 0}


def verify_embeddings(endpoint, model):
    import math
    value = ollama_request(endpoint, "embed", embed_body(model, [
        "The red bicycle is parked beside the house.",
        "A crimson bike stands next to the home.",
        "Database transactions preserve consistent records."]), timeout=90)
    vectors = value.get("embeddings", [])
    if len(vectors) != 3 or not vectors[0] or len({len(v) for v in vectors}) != 1:
        raise SetupError("EMBEDDING_TEST", "The model did not return compatible embedding vectors.")
    if not all(math.isfinite(float(n)) for v in vectors for n in v):
        raise SetupError("EMBEDDING_TEST", "The model returned invalid numbers.")
    def cosine(a, b):
        return sum(x*y for x,y in zip(a,b)) / max(1e-20, math.sqrt(sum(x*x for x in a)*sum(y*y for y in b)))
    if cosine(vectors[0], vectors[1]) <= cosine(vectors[0], vectors[2]):
        raise SetupError("SEARCH_TEST", "The semantic similarity test did not pass.", "Check the selected embedding model and run diagnostics.")
    return {"status": "verified", "model": model, "dimensions": len(vectors[0]), "test": "local embedding and semantic similarity", "host_connection": "not_yet_verified"}
