from garmin_train.repositories import files


def preferences(root):
    path = root / "preferences.json"
    return files.read_json(path) if path.is_file() else {}


def sync_status(root):
    path = root / "sync-status.json"
    return files.read_json(path) if path.is_file() else {}


def save_preferences(root, options):
    files.write_json(root / "preferences.json", options)


def save_sync_status(root, status):
    files.write_json(root / "sync-status.json", status)


def clear_sync_status(root):
    (root / "sync-status.json").unlink(missing_ok=True)
