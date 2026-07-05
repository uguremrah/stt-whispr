"""One-time downloader for the Parakeet TDT 0.6b-v2 model (stt-wispr primary engine).

Fetches the sherpa-onnx pre-converted int8 ONNX Parakeet model (~482 MB tarball) from the
k2-fsa release and extracts it into models/ next to this repo. Stdlib only (urllib +
tarfile handle the .tar.bz2), so a fresh clone needs nothing beyond the package deps to run
this. No network call happens anywhere else in the app -- this script is the ONLY download.

Idempotent: if the extracted model directory already contains the expected ONNX files the
download is skipped; a partially downloaded tarball is re-fetched.

Usage:
    python scripts/download_model.py            # download + extract if missing
    python scripts/download_model.py --force    # re-download even if present

No emoji anywhere in this file (project convention for .py).
"""
import argparse
import os
import sys
import tarfile
import time
import urllib.request

MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2"
)
MODEL_DIRNAME = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
# Verified in BENCHMARK.md (2026-07-05): tarball is 482,468,385 bytes. Used as a sanity
# check on the download, not a hard security guarantee.
EXPECTED_TARBALL_BYTES = 482_468_385
# Files the extracted directory MUST contain for the engine to load.
REQUIRED_FILES = (
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "joiner.int8.onnx",
    "tokens.txt",
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_DIR = os.path.join(REPO_ROOT, "models")
MODEL_DIR = os.path.join(MODELS_DIR, MODEL_DIRNAME)
TARBALL_PATH = os.path.join(MODELS_DIR, MODEL_DIRNAME + ".tar.bz2")


def _is_model_present():
    """True if every required model file is already extracted."""
    return all(os.path.isfile(os.path.join(MODEL_DIR, name)) for name in REQUIRED_FILES)


def _human(nbytes):
    mb = nbytes / (1024 * 1024)
    return "%.1f MB" % mb


def _download(url, dest):
    """Stream the tarball to dest with a simple percentage progress line."""
    print("Downloading %s" % url)
    print("        ->  %s" % dest)
    start = time.time()
    last_pct = -1

    def _hook(block_num, block_size, total_size):
        nonlocal last_pct
        downloaded = block_num * block_size
        if total_size > 0:
            pct = min(100, int(downloaded * 100 / total_size))
            if pct != last_pct:
                last_pct = pct
                elapsed = max(time.time() - start, 1e-6)
                speed = downloaded / elapsed / (1024 * 1024)
                sys.stdout.write(
                    "\r  %3d%%  %s / %s  (%.1f MB/s)"
                    % (pct, _human(min(downloaded, total_size)), _human(total_size), speed)
                )
                sys.stdout.flush()
        else:
            sys.stdout.write("\r  %s downloaded" % _human(downloaded))
            sys.stdout.flush()

    urllib.request.urlretrieve(url, dest, reporthook=_hook)
    sys.stdout.write("\n")
    sys.stdout.flush()


def _extract(tarball, into):
    print("Extracting %s ..." % os.path.basename(tarball))
    with tarfile.open(tarball, "r:bz2") as tf:
        tf.extractall(path=into)
    print("Extracted to %s" % os.path.join(into, MODEL_DIRNAME))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Download the Parakeet model for stt-wispr.")
    parser.add_argument("--force", action="store_true",
                        help="re-download and re-extract even if the model is already present")
    parser.add_argument("--keep-tarball", action="store_true",
                        help="do not delete the .tar.bz2 after a successful extract")
    args = parser.parse_args(argv)

    os.makedirs(MODELS_DIR, exist_ok=True)

    if _is_model_present() and not args.force:
        print("Model already present at %s -- nothing to do." % MODEL_DIR)
        print("(Pass --force to re-download.)")
        return 0

    # Re-use an already-complete tarball; re-fetch a partial/missing/wrong-size one.
    need_download = True
    if os.path.isfile(TARBALL_PATH) and not args.force:
        actual = os.path.getsize(TARBALL_PATH)
        if actual == EXPECTED_TARBALL_BYTES:
            print("Found complete tarball at %s -- skipping download." % TARBALL_PATH)
            need_download = False
        else:
            print("Found tarball of unexpected size (%d bytes, expected %d) -- re-downloading."
                  % (actual, EXPECTED_TARBALL_BYTES))

    if need_download:
        try:
            _download(MODEL_URL, TARBALL_PATH)
        except Exception as exc:
            print("ERROR: download failed: %s" % exc, file=sys.stderr)
            print("Check your connection and retry. The URL is:\n  %s" % MODEL_URL,
                  file=sys.stderr)
            return 1

    actual = os.path.getsize(TARBALL_PATH)
    if actual != EXPECTED_TARBALL_BYTES:
        print("WARNING: downloaded tarball is %d bytes; expected %d. Extraction will still be "
              "attempted." % (actual, EXPECTED_TARBALL_BYTES), file=sys.stderr)

    try:
        _extract(TARBALL_PATH, MODELS_DIR)
    except Exception as exc:
        print("ERROR: extraction failed: %s" % exc, file=sys.stderr)
        return 1

    if not _is_model_present():
        print("ERROR: extraction completed but required files are missing in %s." % MODEL_DIR,
              file=sys.stderr)
        return 1

    if not args.keep_tarball:
        try:
            os.remove(TARBALL_PATH)
            print("Removed tarball (pass --keep-tarball to keep it).")
        except OSError:
            pass

    print("Done. Model ready at:\n  %s" % MODEL_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
