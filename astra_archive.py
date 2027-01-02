"""Phase B step B6: backup and restore of the raw store and datasets. Free: writes ordinary ZIP files to a folder.

    python astra_archive.py backup FOLDER BACKUP_FOLDER
    python astra_archive.py restore BACKUP_FOLDER NEW_FOLDER

Each run adds only new or changed files, in parts small enough to send to Telegram by hand. Keep every part AND index.json,
and copy them OFF the machine: a backup folder on the same disk is not protection. data.db is not stored; restore rebuilds
it from the raw files and checks that it matches."""
import hashlib
import io
import json
import os
import shutil
import sys
import zipfile

import astra_collect as col
import astra_dataset as ds
import astra_store as st

INDEX = "index.json"
PART_BYTES = 19_000_000


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _index(dest):
    try:
        with open(os.path.join(dest, INDEX)) as fh:
            index = json.load(fh)
        body = {k: v for k, v in index.items() if k != "sha256"}
        if _sha(json.dumps(body, sort_keys=True).encode()) != index["sha256"]:
            raise st.StoreError("index.json has been changed")
        return index
    except (OSError, ValueError, KeyError) as exc:
        raise st.StoreError("index.json is unreadable: %s" % exc)


def _write(path, data):
    with open(path + ".tmp", "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(path + ".tmp", path)


def _datasets(root):
    base = os.path.join(root, "datasets")
    return sorted(n for n in os.listdir(base) if os.path.exists(os.path.join(base, n, "manifest.json"))) \
        if os.path.isdir(base) else []


def _files(root):
    """Relative paths that cannot be rebuilt: listed raw replies, the manifest and finished datasets."""
    names = [e["path"] for e in st._entries(root)[0]]
    names += [st.MANIFEST] if os.path.exists(os.path.join(root, st.MANIFEST)) else []
    for d in _datasets(root):
        names += ["datasets/%s/%s" % (d, f) for f in ("features.jsonl", "labels.jsonl", "manifest.json")]
    return names + col.files(root)


def _zip(chosen):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in chosen:
            z.writestr(name, data)
    return out.getvalue()


def backup(root, dest, part_bytes=PART_BYTES):
    """Returns the names of the new parts. Nothing damaged is ever backed up."""
    for d in _datasets(root):
        problems = ds.verify(os.path.join(root, "datasets", d))
        if problems:
            raise st.StoreError("dataset %s is damaged: %s" % (d, "; ".join(problems)))
    problems = col.verify(root)
    if problems:
        raise st.StoreError("live data is damaged: " + "; ".join(problems[:5]))
    database = st.rebuild(root)                                     # verifies the raw files
    os.makedirs(dest, exist_ok=True)
    index = _index(dest) if os.path.exists(os.path.join(dest, INDEX)) else {"parts": []}
    saved = {}
    for part in index["parts"]:
        saved.update(part["files"])

    groups, size = [[]], 0
    for name in _files(root):
        with open(os.path.join(root, name), "rb") as fh:
            data = fh.read()
        if saved.get(name) == _sha(data):
            continue
        cost = len(_zip([(name, data)]))                            # its size inside a ZIP, headers included
        if cost > part_bytes:
            raise st.StoreError("%s is too large for one part" % name)
        if groups[-1] and size + cost > part_bytes:
            groups.append([])
            size = 0
        groups[-1].append((name, data))
        size += cost

    new = []
    for chosen in groups:
        if not chosen:
            continue
        name = "backup-%04d.zip" % (len(index["parts"]) + 1)
        packed = _zip(chosen)
        _write(os.path.join(dest, name), packed)
        index["parts"].append({"name": name, "sha256": _sha(packed), "files": {n: _sha(d) for n, d in chosen}})
        new.append(name)
    body = {"parts": index["parts"], "database": database}
    body["sha256"] = _sha(json.dumps(body, sort_keys=True).encode())
    _write(os.path.join(dest, INDEX), json.dumps(body, sort_keys=True).encode())      # last: parts count only once listed
    return new


def restore(dest, target):
    """Restores into a folder that does not exist yet. It appears only if every check passes."""
    if os.path.exists(target):
        raise st.StoreError("%s already exists; restore never overwrites" % target)
    index, tmp = _index(dest), target.rstrip("/") + ".restoring"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        for part in index["parts"]:                                 # later parts replace earlier versions of a file
            try:
                with open(os.path.join(dest, part["name"]), "rb") as fh:
                    packed = fh.read()
            except OSError:
                raise st.StoreError("%s is missing" % part["name"])
            if _sha(packed) != part["sha256"]:
                raise st.StoreError("%s is damaged" % part["name"])
            with zipfile.ZipFile(io.BytesIO(packed)) as z:
                for name, sha in part["files"].items():
                    if name.startswith("/") or ".." in name.split("/"):
                        raise st.StoreError("unsafe path in backup: %s" % name)
                    data = z.read(name)
                    if _sha(data) != sha:
                        raise st.StoreError("%s in %s is damaged" % (name, part["name"]))
                    os.makedirs(os.path.dirname(os.path.join(tmp, name)), exist_ok=True)
                    _write(os.path.join(tmp, name), data)
        if st.rebuild(tmp) != index["database"]:
            raise st.StoreError("the rebuilt database does not match the backed-up one")
        if col.verify(tmp):
            raise st.StoreError("restored live data failed verification")
        for d in _datasets(tmp):
            if ds.verify(os.path.join(tmp, "datasets", d)):
                raise st.StoreError("restored dataset %s failed verification" % d)
        os.replace(tmp, target)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    command, first, second = sys.argv[1:4]
    if command == "backup":
        print("new parts:", backup(first, second) or "none")
    elif command == "restore":
        restore(first, second)
        print("restored and verified")
    else:
        sys.exit(__doc__)
