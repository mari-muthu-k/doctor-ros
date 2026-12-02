#!/usr/bin/env python3
"""Download Fuel models with only the Python standard library.

Usage: fetch_fuel_models.py [--destination DIR] [--owner OWNER] MODEL [MODEL ...]

Each model is fetched from https://fuel.gazebosim.org/1.0/<owner>/models/<MODEL>.zip
and extracted into DIR/<MODEL>. A model whose directory already exists is skipped.
Any failure (network error, non-success response, incomplete or invalid zip) stops
the run with a non-zero exit status and an error naming the model.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
import sys
import urllib.error
import urllib.request
import zipfile

FUEL_URL = "https://fuel.gazebosim.org/1.0/{owner}/models/{model}.zip"
TIMEOUT_SECONDS = 120


class FuelDownloadError(Exception):
    def __init__(self, model: str, cause: str) -> None:
        super().__init__(f"Fuel model {model} failed: {cause}")
        self.model = model


def download(model: str, owner: str, opener=urllib.request.urlopen) -> bytes:
    url = FUEL_URL.format(owner=owner, model=model)
    try:
        with opener(url, timeout=TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise FuelDownloadError(model, f"HTTP {status} from {url}")
            expected = response.headers.get("Content-Length") if getattr(response, "headers", None) else None
            data = response.read()
    except FuelDownloadError:
        raise
    except urllib.error.HTTPError as exc:
        raise FuelDownloadError(model, f"HTTP {exc.code} from {url}") from exc
    except Exception as exc:  # URLError, timeouts, connection resets, incomplete reads
        raise FuelDownloadError(model, f"{type(exc).__name__}: {exc}") from exc
    if expected is not None and expected.isdigit() and len(data) != int(expected):
        raise FuelDownloadError(model, f"incomplete download ({len(data)} of {expected} bytes)")
    return data


def extract(model: str, data: bytes, destination: str) -> None:
    target = os.path.join(destination, model)
    partial = target + ".partial"
    shutil.rmtree(partial, ignore_errors=True)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            bad = archive.testzip()
            if bad is not None:
                raise FuelDownloadError(model, f"corrupt file {bad} in archive")
            archive.extractall(partial)
        os.replace(partial, target)
    except FuelDownloadError:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(partial, ignore_errors=True)
        raise FuelDownloadError(model, f"could not extract archive: {exc}") from exc


def fetch_all(models: list[str], destination: str, owner: str = "OpenRobotics", opener=urllib.request.urlopen) -> None:
    os.makedirs(destination, exist_ok=True)
    for model in models:
        if os.path.isdir(os.path.join(destination, model)):
            continue
        extract(model, download(model, owner, opener), destination)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", default="fuel_models")
    parser.add_argument("--owner", default="OpenRobotics")
    parser.add_argument("models", nargs="+")
    args = parser.parse_args(argv)
    try:
        fetch_all(args.models, args.destination, args.owner)
    except FuelDownloadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
