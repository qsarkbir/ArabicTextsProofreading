"""Per-text project folders: the original text, the setup, the proofreading work and cached OCR.

projects/<slug>/
  project.json   setup: OpenITI URI, scan source, page mapping
  original.txt   the text as downloaded (never modified)
  work.json      edits, per-page status / notes, revisions and save history
  ocr/<i>.json   latest AI reading per page; earlier ones in ocr/history/<i>/
  files/         uploaded or downloaded PDFs
  cache/scan/    Internet Archive page images (safe to delete)
"""
import calendar
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from . import openiti

ROOT = Path(os.environ.get("PROOF_DATA", Path(__file__).resolve().parent.parent / "projects"))
_lock = threading.RLock()  # re-entrant: update_project runs its change under the lock
_cache = {}


class Conflict(Exception):
    pass


class Busy(Exception):
    """A project folder cannot be moved away right now (files are open, e.g. on Windows)."""


TRASH = ".deleting-"  # a project folder being deleted: never a project, swept at startup


HISTORY_WINDOW = 300  # seconds: autosaves within this span share one history entry
HISTORY_LIMIT = 100   # entries kept per page; the original text is always restorable


def _write_json(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4, None):
        try:
            return os.replace(tmp, path)
        except PermissionError:  # Windows: another request (or a virus scanner) has the file open for a moment
            if wait is None:
                raise
            time.sleep(wait)


def _dir(slug):
    if slug in (".", "..") or (slug or "").startswith(TRASH) or not re.fullmatch(r"[A-Za-z0-9._-]+", slug or ""):
        raise KeyError(slug)
    d = ROOT / slug
    if not (d / "project.json").exists():
        raise KeyError(slug)
    return d


def slug_base(uri):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", uri)[:120] or "text"


def install(base, text, make_project, work, ocr=None):
    """Create a project folder under a free slug derived from base; make_project(slug) returns project.json. ocr: {page: {current, history}} from a backup."""
    ROOT.mkdir(parents=True, exist_ok=True)
    if base.startswith(TRASH):
        base = "p" + base
    with _lock:
        slug, n = base, 2
        while True:
            d = ROOT / slug
            try:
                d.mkdir()  # fails if the slug is taken (even by another process): only a folder made here is ever removed below
                break
            except FileExistsError:
                slug, n = f"{base}_{n}", n + 1
        try:
            project = make_project(slug)
            (d / "ocr").mkdir()
            (d / "files").mkdir()
            (d / "original.txt").write_text(text, encoding="utf-8", newline="")
            _write_json(d / "work.json", work)
            _write_ocr(d, ocr or {})
            _write_json(d / "project.json", project)  # written last: the folder is not a project until then
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)  # do not leave a half-made folder that would hold the slug
            raise
    return project


READING_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _write_ocr(d, ocr):
    """Write the readings of a backup as ocr/<i>.json (current) and ocr/history/<i>/<reading_id>.json (all earlier ones)."""
    for i, entry in ocr.items():
        if not re.fullmatch(r"0|[1-9][0-9]*", str(i)):
            raise ValueError(f"bad page index: {i}")
        if entry["history"]:
            folder = d / "ocr" / "history" / str(i)
            folder.mkdir(parents=True)
            for r in entry["history"]:
                if not READING_ID.fullmatch(r["reading_id"]):
                    raise ValueError("bad reading_id")
                _write_json(folder / f"{r['reading_id']}.json", r)
        current = entry.get("current")
        if current:
            _write_json(d / "ocr" / f"{i}.json", current)
            rid = current.get("reading_id")
            if rid and rid.lower() not in {r["reading_id"].lower() for r in entry["history"]}:
                folder = d / "ocr" / "history" / str(i)  # keep the current reading in the readings list, as the browser version does
                folder.mkdir(parents=True, exist_ok=True)
                _write_json(folder / f"{rid}.json", current)


def create(fetched):
    meta = fetched["meta"]

    def make(slug):
        return {
            "slug": slug, "uri": fetched["uri"], "raw_url": fetched.get("raw_url", ""),
            "title": openiti.title_of(meta, fetched["text"], fetched["uri"]),
            "author": openiti.author_of(meta, fetched["text"], fetched["uri"]),
            "created": time.strftime("%Y-%m-%d %H:%M"), "meta": meta, "schema_version": 2,
            "candidates": openiti.scan_links(meta), "source": None, "offset": 0, "anchors": [],
        }
    return install(slug_base(fetched["uri"]), fetched["text"], make, {"edits": {}, "status": {}})


def original_text(slug):
    with (_dir(slug) / "original.txt").open(encoding="utf-8", newline="") as f:
        return f.read()


def load(slug):
    d = _dir(slug)
    return json.loads((d / "project.json").read_text(encoding="utf-8"))


def save_project(slug, project):
    with _lock:
        _write_json(_dir(slug) / "project.json", project)


def update_project(slug, change):
    """Read project.json, apply change(project) and write it in one step, so that no request writes back an older setup. Nothing is written if change raises."""
    with _lock:
        project = load(slug)
        change(project)
        _write_json(_dir(slug) / "project.json", project)
        return project


def parts(slug):
    """Split original text, cached per slug since it never changes."""
    if slug not in _cache:
        _cache[slug] = openiti.split(original_text(slug))
    return _cache[slug]


def work(slug):
    return json.loads((_dir(slug) / "work.json").read_text(encoding="utf-8"))


def update_page(slug, i, text=None, done=None, note=None, revision=None, checkpoint=False):
    with _lock:
        d = _dir(slug)
        w = json.loads((d / "work.json").read_text(encoding="utf-8"))
        key = str(i)
        current_revision = w.get("revisions", {}).get(key, 0)
        if revision is not None and revision != current_revision:
            raise Conflict("別のタブで更新されています。未保存の本文をコピーしてから、最新のページを開き直してください")
        original = parts(slug)["pages"][i]["text"]
        previous = {"text": w["edits"].get(key, original), **w["status"].get(key, {})}
        changed_text = text is not None and text != previous["text"]
        if text is not None:
            if text == parts(slug)["pages"][i]["text"]:
                w["edits"].pop(key, None)
            else:
                w["edits"][key] = text
        st = w["status"].setdefault(key, {})
        if changed_text and st.get("done") and done is None:
            st["done"] = False
        if done is not None:
            st["done"] = bool(done)
        if note is not None:
            st["note"] = note
        if not st.get("done") and not st.get("note"):
            w["status"].pop(key, None)
        current = {"text": w["edits"].get(key, original), **w["status"].get(key, {})}
        if current != previous:
            _record_history(w.setdefault("history", {}).setdefault(key, []), previous, current_revision, checkpoint)
            w.setdefault("revisions", {})[key] = current_revision + 1
        w["schema_version"] = 2
        _write_json(d / "work.json", w)
        return w


def _record_history(entries, previous, revision, checkpoint):
    """Keep the state before each editing burst; a checkpoint (e.g. a restore) always gets its own entry."""
    now = time.time()
    if entries and not checkpoint:
        try:
            last = calendar.timegm(time.strptime(entries[-1]["time"], "%Y-%m-%dT%H:%M:%SZ"))
        except (KeyError, TypeError, ValueError):
            last = None
        if last is not None and 0 <= now - last < HISTORY_WINDOW:
            return
    entries.append({**previous, "revision": revision, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))})
    del entries[:-HISTORY_LIMIT]


def ocr_get(slug, i):
    p = _dir(slug) / "ocr" / f"{i}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def ocr_put(slug, i, result):
    with _lock:
        folder = _dir(slug) / "ocr" / "history" / str(i)
        folder.mkdir(parents=True, exist_ok=True)
        previous = ocr_get(slug, i)
        if previous and not previous.get("reading_id"):
            _write_json(folder / f"{uuid.uuid4().hex}.json", previous)
        result = {**result, "reading_id": uuid.uuid4().hex,
                  "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        _write_json(folder / f"{result['reading_id']}.json", result)
        _write_json(_dir(slug) / "ocr" / f"{i}.json", result)
        return result


def ocr_pages(slug):
    """Every reading of the project, for the backup: {page: {"current": reading or None, "history": [readings oldest first]}}.
    A history file written before readings had an id gets its file name as reading_id."""
    base = _dir(slug) / "ocr"
    pages = {}

    def read(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None
    for folder in sorted((base / "history").glob("*")) if (base / "history").is_dir() else []:
        if not folder.is_dir() or not re.fullmatch(r"0|[1-9][0-9]*", folder.name):
            continue
        readings = [{**r, "reading_id": r.get("reading_id") or p.stem} for p in folder.glob("*.json") if (r := read(p))]
        pages.setdefault(folder.name, {"current": None, "history": []})["history"] = sorted(
            readings, key=lambda r: (r.get("time", ""), r["reading_id"]))
    for p in base.glob("*.json"):
        if re.fullmatch(r"0|[1-9][0-9]*", p.stem) and (r := read(p)):
            pages.setdefault(p.stem, {"current": None, "history": []})["current"] = r
    return pages


def ocr_history(slug, i, image_key):
    folder = _dir(slug) / "ocr" / "history" / str(i)
    readings = [json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")]
    return sorted((r for r in readings if r.get("image_key") == image_key),
                  key=lambda r: (r.get("time", ""), r.get("reading_id", "")), reverse=True)


def file_path(slug, name):
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise KeyError(name)
    return _dir(slug) / "files" / name


APP_PDF = re.compile(r"(source|(source|upload)-[0-9a-f]{32}|ia-[A-Za-z0-9._-]+)\.pdf(\.[0-9a-f]{32}\.tmp)?")  # names this app gives; anything else in files/ is left alone
UPLOAD = re.compile(r"upload-[0-9a-f]{32}\.pdf")  # chosen in setup; one that no source uses was never confirmed


def ia_pdf_name(src):
    return f"ia-{re.sub(r'[^A-Za-z0-9._-]', '_', str(src.get('revision') or src['id']))}.pdf"


def source_files(src):
    """Names in files/ that belong to a source, including an IA PDF that is saved but detached."""
    if not src:
        return set()
    return {n for n in ((src.get("pdf_file"), ia_pdf_name(src)) if src["type"] == "ia" else (src.get("file"),)) if n}


def remove_files(slug, names):
    """Delete files that the saved source does not use. Returns the names that could not be deleted (open on Windows)."""
    failed = []
    with _lock:
        d = _dir(slug)
        used = source_files(json.loads((d / "project.json").read_text(encoding="utf-8")).get("source"))
        for name in sorted(set(names) - used):
            path = file_path(slug, name)
            for wait in (0.05, 0.1, 0.2, None):
                try:
                    if path.is_file():
                        path.unlink(missing_ok=True)
                    break
                except OSError:
                    if wait is None:
                        logging.getLogger(__name__).warning("could not remove %s", path)
                        failed.append(name)
                    else:
                        time.sleep(wait)
    return failed


def sweep_uploads(slug, keep=()):
    """Remove PDFs that were chosen in setup but never confirmed."""
    return remove_files(slug, {p.name for p in (_dir(slug) / "files").glob("*") if UPLOAD.fullmatch(p.name)} - set(keep))


def unused_pdfs(slug, keep=()):
    """PDFs made by this app that neither the source nor `keep` uses: [{name, size, time}]. `keep` also covers their partial downloads."""
    used = source_files(load(slug).get("source"))
    out = []
    for p in sorted((_dir(slug) / "files").glob("*")):
        if not APP_PDF.fullmatch(p.name) or p.name in used or any(p.name == k or p.name.startswith(f"{k}.") for k in keep):
            continue
        try:
            if p.is_file():
                st = p.stat()
                out.append({"name": p.name, "size": st.st_size, "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
        except OSError:
            continue
    return out


def scan_path(slug, name):
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise KeyError(name)
    return _dir(slug) / "cache" / "scan" / name


def ensure_dir(slug, *parts):
    """Create folder parts inside an existing project (never the project folder itself), so a request that outlives a delete cannot recreate it."""
    with _lock:
        d = _dir(slug)
        for part in parts:
            d = d / part
            d.mkdir(exist_ok=True)
        return d


def delete_project(slug):
    """Remove the whole project folder (setup, original, work, OCR, PDFs, scan cache). The folder is renamed away first (atomic), so a half-failed delete never leaves a listed project."""
    with _lock:
        d = _dir(slug)
        root = ROOT.resolve()
        if d.is_symlink() or d.resolve().parent != root:
            raise KeyError(slug)
        trash = root / f"{TRASH}{uuid.uuid4().hex}"
        try:
            os.replace(d, trash)
        except PermissionError as e:  # Windows: a file in the folder is open
            raise Busy(str(e)) from e
        _cache.pop(slug, None)
    shutil.rmtree(trash, ignore_errors=True)
    if trash.exists():
        logging.getLogger(__name__).warning("could not remove %s completely; it is swept at the next start", trash)


def sweep_trash():
    """Remove folders left by a delete that did not finish."""
    if ROOT.is_dir():
        for d in ROOT.glob(f"{TRASH}*"):
            shutil.rmtree(d, ignore_errors=True)


def sweep_all_uploads():
    """At startup nothing is waiting for confirmation, so every unconfirmed upload can go."""
    for d in ROOT.iterdir() if ROOT.is_dir() else []:
        try:
            sweep_uploads(d.name)
        except (KeyError, OSError, ValueError, TypeError, AttributeError):  # not a project, or an unreadable one: leave it alone
            continue


def list_projects():
    out = []
    if not ROOT.exists():
        return out
    for d in sorted(ROOT.iterdir()):
        if d.name.startswith(TRASH):
            continue
        try:
            p = load(d.name)
            w = work(d.name)
        except (KeyError, OSError, ValueError):
            continue
        out.append({"slug": p["slug"], "uri": p["uri"], "title": p["title"], "author": p["author"],
                    "created": p["created"], "source": bool(p["source"]), "pages": len(parts(d.name)["pages"]),
                    "done": sum(1 for s in w["status"].values() if s.get("done")), "edited": len(w["edits"])})
    return out


def image_index(project, i):
    """Scan image for text page i: the nearest anchor at or before i, else the global offset."""
    best = None
    for a_page, a_img in project.get("anchors", []):
        if a_page <= i and (best is None or a_page > best[0]):
            best = (a_page, a_img)
    return best[1] + (i - best[0]) if best else project.get("offset", 0) + i


def create_from_bundle(project, text, work, ocr=None):
    """Install a validated backup (bundle.parse) as a new project; the incoming slug is never used."""
    def make(slug):
        return {**project, "slug": slug, "created": project.get("created") or time.strftime("%Y-%m-%d %H:%M")}
    return install(slug_base(project["uri"]), text, make, work, ocr)
