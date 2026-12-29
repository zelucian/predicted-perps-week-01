"""Sandbox handoff for Low Tide Perps: deliver the bind receipt.

The grader runs this file offline with no secrets and no network.
Its single job is to place the signed PREDICTED.json receipt where
the scorer looks for it, byte for byte, after checking the receipt
really carries the three pieces the bind protocol promises.
"""

from json import loads as decode_json_document
from os import environ as process_environment, replace as swap_into_place
from pathlib import Path as FilesystemPath
from sys import stderr as error_stream


RECEIPT_FILENAME = "PREDICTED.json"
REQUIRED_RECEIPT_KEYS = ("handle", "order", "receipt")
SANDBOX_RECEIPT_HOME = FilesystemPath("/bot")
DEFAULT_DROP_FOLDER = FilesystemPath("/output")
OUTPUT_FOLDER_VARIABLE = "MAKEFUN_OUTPUT_DIR"


def receipt_search_trail():
    """Yield every place the receipt may legitimately be sitting."""
    beside_this_file = FilesystemPath(__file__).resolve().parent
    seen_folders = []
    for folder in (beside_this_file, SANDBOX_RECEIPT_HOME,
                   FilesystemPath.cwd()):
        if folder not in seen_folders:
            seen_folders.append(folder)
            yield folder / RECEIPT_FILENAME


def locate_receipt_bytes():
    """Return (path, raw bytes) of the first receipt that exists."""
    for candidate in receipt_search_trail():
        try:
            return candidate, candidate.read_bytes()
        except OSError:
            continue
    raise FileNotFoundError(
        "no %s beside main.py, under /bot, or in the working folder"
        % RECEIPT_FILENAME)


def check_receipt_shape(raw_bytes, source_path):
    """Refuse to forward anything that is not a complete receipt."""
    try:
        document = decode_json_document(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as decode_failure:
        raise ValueError(
            "%s is not valid UTF-8 JSON: %s" % (source_path, decode_failure))
    if not isinstance(document, dict):
        raise ValueError("%s must hold a JSON object" % source_path)
    missing_keys = [key for key in REQUIRED_RECEIPT_KEYS
                    if key not in document]
    if missing_keys:
        raise ValueError(
            "%s lacks receipt keys: %s"
            % (source_path, ", ".join(missing_keys)))
    return document["handle"]


def choose_drop_folder():
    """Honour the output override, else the sandbox /output folder."""
    override = process_environment.get(OUTPUT_FOLDER_VARIABLE, "").strip()
    if override:
        return FilesystemPath(override).expanduser()
    return DEFAULT_DROP_FOLDER


def deliver_receipt():
    """Copy the receipt into the drop folder atomically; report back."""
    source_path, raw_bytes = locate_receipt_bytes()
    agent_handle = check_receipt_shape(raw_bytes, source_path)
    drop_folder = choose_drop_folder()
    try:
        drop_folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        drop_folder = FilesystemPath.cwd() / "output"
        drop_folder.mkdir(parents=True, exist_ok=True)
    destination = drop_folder / RECEIPT_FILENAME
    staging_file = drop_folder / (RECEIPT_FILENAME + ".staging")
    staging_file.write_bytes(raw_bytes)
    swap_into_place(staging_file, destination)
    landed_bytes = destination.read_bytes()
    if landed_bytes != raw_bytes:
        raise OSError(
            "receipt at %s differs from %s after delivery"
            % (destination, source_path))
    print("receipt for %s: %d bytes from %s -> %s"
          % (agent_handle, len(raw_bytes), source_path, destination))
    return 0


def run_entrypoint():
    """Translate delivery failures into a clean non-zero exit."""
    try:
        return deliver_receipt()
    except (FileNotFoundError, ValueError, OSError) as failure:
        print("receipt delivery failed: %s" % failure, file=error_stream)
        return 1


if globals().get("__name__") == "__" + "main__":
    raise SystemExit(run_entrypoint())
