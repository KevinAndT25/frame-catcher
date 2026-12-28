"""Server Flask: API + halaman web satu halaman (folder ../frontend).

Satu "sesi" = satu kali klik Detect (berisi 1..N link). Browser hanya perlu polling GET /api/session/<sid>.
"""
import os
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

from . import core

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
DATA_DIR = Path(os.environ.get("DATA_DIR") or Path(tempfile.gettempdir()) / "bili-frame-ui")
TTL = int(os.environ.get("SESSION_TTL_SEC", "21600"))          # sesi & file dihapus setelah 6 jam
MAX_LINKS = int(os.environ.get("MAX_LINKS", "30"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=None)
SESS = {}
LOCK = threading.RLock()
SLOTS = threading.BoundedSemaphore(int(os.environ.get("MAX_CONCURRENT_JOBS", "2")))


def new_media():
    return {"state": "none", "progress": 0.0, "log": [], "error": None}


class Session:
    def __init__(self, urls):
        self.id = uuid.uuid4().hex[:16]
        self.dir = DATA_DIR / self.id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.created = time.time()
        self.items = [{"idx": i, "url": u, "state": "queued", "error": None, "info": None, "raw": None,
                       "video": new_media(), "preview": new_media(), "photos": []}
                      for i, u in enumerate(urls, 1)]
        self.photos = dict(new_media(), zip=None, total=0)

    def item(self, idx):
        for it in self.items:
            if it["idx"] == idx:
                return it
        abort(404)

    def channel(self):
        for it in self.items:
            if it["info"]:
                return core.clean_name(it["info"]["uploader"], "hasil", 100)
        return "hasil"

    def video_path(self, idx):
        return self.dir / f"video_{idx}.mp4"

    def public(self):
        with LOCK:
            items = []
            for it in self.items:
                items.append({
                    "idx": it["idx"], "url": it["url"], "state": it["state"], "error": it["error"],
                    "info": it["info"],
                    "video": {**it["video"], "log": it["video"]["log"][-4:]},
                    "preview": {k: v for k, v in it["preview"].items() if k not in ("log", "file")},
                    "photos": [{"name": p["name"], "w": p["w"], "h": p["h"], "size": p["size"], "at": p["at"]}
                               for p in it["photos"]],
                })
            z = self.photos.get("zip")
            ph = {**self.photos, "log": self.photos["log"][-4:],
                  "zip": {"name": z["name"], "size": z["size"]} if z else None}
            return {"id": self.id, "items": items, "photos": ph}


def media_log(m):
    def f(msg):
        with LOCK:
            m["log"] = (m["log"] + [str(msg)])[-60:]
    return f


def media_ctx(m):
    def prog(p):
        m["progress"] = max(0.0, min(float(p), 1.0))
    return core.Ctx(media_log(m), prog)


def get_session(sid):
    s = SESS.get(sid)
    if not s:
        abort(404)
    return s


def busy(s):
    return (s.photos["state"] == "running" or
            any(it["video"]["state"] == "running" for it in s.items))


# ------------------------------------------------------------------ worker
def _detect_worker(s):
    for it in s.items:
        it["state"] = "reading"
        try:
            it["info"], it["raw"] = core.fetch_info(it["url"])
            it["state"] = "ready"
        except core.UserError as e:
            it["state"], it["error"] = "error", str(e)
        except Exception as e:
            it["state"], it["error"] = "error", f"Terjadi kesalahan: {core.err_text(e)[:160]}"
        time.sleep(0.5)


def _preview_worker(s, it, secs):
    m = it["preview"]
    with SLOTS:
        m["state"] = "running"
        try:
            path = core.build_preview(it["url"], it["raw"], str(s.dir / f"pv_{it['idx']}"), secs, media_ctx(m))
            m["file"] = path
            m["state"] = "done"
        except core.UserError as e:
            m["state"], m["error"] = "error", str(e)
        except Exception as e:
            m["state"], m["error"] = "error", f"Preview gagal: {core.err_text(e)[:120]}"


def _video_job(s, it, mode):
    """Unduh video 1 link ke video_<idx>.mp4 (dipakai tombol per-link dan pembuat ZIP foto)."""
    m = it["video"]
    m.update(state="running", progress=0.0, error=None, log=[])
    try:
        res = core.download_video(it["url"], it["raw"], mode, str(s.dir / f"work_{it['idx']}"),
                                  str(s.video_path(it["idx"])), media_ctx(m))
        m.update(res)
        m["state"] = "done"
    except core.UserError as e:
        m["state"], m["error"] = "error", str(e)
    except Exception as e:
        m["state"], m["error"] = "error", f"Terjadi kesalahan: {core.err_text(e)[:160]}"
    return m["state"] == "done"


def _video_worker(s, it, mode):
    with SLOTS:
        _video_job(s, it, mode)


def _photos_worker(s, fmt, tol):
    m = s.photos
    with SLOTS:
        m.update(state="running", progress=0.0, error=None, log=[], zip=None, total=0)
        log = media_log(m)
        try:
            ready = [it for it in s.items if it["state"] == "ready"]
            steps = len(ready) * 2
            done = 0
            for it in ready:
                it["photos"] = []
                if not s.video_path(it["idx"]).exists() or it["video"]["state"] != "done":
                    log(f"Link {it['idx']}: mengunduh video…")
                    if not _video_job(s, it, "h264"):
                        log(f"Link {it['idx']}: dilewati ({it['video']['error']})")
                        done += 2
                        m["progress"] = done / steps
                        continue
                done += 1
                m["progress"] = done / steps
            prefixes = {it["idx"]: core.clean_name(it["info"]["title"], "gambar") for it in ready}
            count = {}
            for p in prefixes.values():
                count[p] = count.get(p, 0) + 1
            for idx in prefixes:
                if count[prefixes[idx]] > 1:                    # caption kembar -> tambah nomor link
                    prefixes[idx] += f"_link{idx}"
            for it in ready:
                if it["video"]["state"] != "done":
                    continue
                log(f"Link {it['idx']}: mendeteksi gambar…")
                try:
                    it["photos"] = core.detect_images(str(s.video_path(it["idx"])), str(s.dir / f"photos_{it['idx']}"),
                                                      prefixes[it["idx"]], T=tol, fmt=fmt, crop=True, log=log)
                except Exception as e:
                    log(f"Link {it['idx']}: gagal ({core.err_text(e)[:100]})")
                done += 1
                m["progress"] = min(done / steps, 0.98)
            entries = [(p["path"], p["name"]) for it in ready for p in it["photos"]]
            m["total"] = len(entries)
            if not entries:
                raise core.UserError("Tidak ada gambar yang terdeteksi. Video ini mungkin bukan slideshow, "
                                     "atau coba naikkan toleransi di Pengaturan.")
            base = s.channel() + "_photo"
            zpath = core.zip_files(entries, str(s.dir / "photos.zip"), top=base)
            m["zip"] = {"name": base + ".zip", "path": zpath, "size": os.path.getsize(zpath)}
            m["progress"], m["state"] = 1.0, "done"
        except core.UserError as e:
            m["state"], m["error"] = "error", str(e)
        except Exception as e:
            m["state"], m["error"] = "error", f"Terjadi kesalahan: {core.err_text(e)[:160]}"


def _cleanup_loop():
    while True:
        time.sleep(600)
        with LOCK:
            old = [s for s in SESS.values() if s.created < time.time() - TTL and not busy(s)]
            for s in old:
                SESS.pop(s.id, None)
        for s in old:
            shutil.rmtree(s.dir, ignore_errors=True)


threading.Thread(target=_cleanup_loop, daemon=True).start()


# ------------------------------------------------------------------ API
@app.get("/api/health")
def health():
    return jsonify(ok=True, ffmpeg=bool(core.ffmpeg_exe()), yt_dlp=core.yt_dlp is not None,
                   cookies=os.path.exists(core.COOKIES))


@app.post("/api/detect")
def detect():
    body = request.get_json(silent=True) or {}
    urls = core.parse_urls(body.get("text", ""))
    if not urls:
        return jsonify(error="Masukkan minimal satu link (diawali http:// atau https://)."), 400
    if len(urls) > MAX_LINKS:
        return jsonify(error=f"Maksimal {MAX_LINKS} link sekali proses."), 400
    prev = SESS.get(str(body.get("prev") or ""))
    if prev and not busy(prev):
        with LOCK:
            SESS.pop(prev.id, None)
        shutil.rmtree(prev.dir, ignore_errors=True)
    s = Session(urls)
    with LOCK:
        SESS[s.id] = s
    threading.Thread(target=_detect_worker, args=(s,), daemon=True).start()
    return jsonify(sid=s.id), 202


@app.get("/api/session/<sid>")
def session_state(sid):
    return jsonify(get_session(sid).public())


@app.post("/api/session/<sid>/items/<int:idx>/preview")
def start_preview(sid, idx):
    s = get_session(sid)
    it = s.item(idx)
    if it["state"] != "ready":
        return jsonify(error="Link belum siap."), 409
    if it["preview"]["state"] in ("running", "done"):
        return jsonify(ok=True)
    secs = 60 if len(s.items) == 1 else 20
    it["preview"] = new_media()
    it["preview"]["state"] = "running"
    threading.Thread(target=_preview_worker, args=(s, it, secs), daemon=True).start()
    return jsonify(ok=True), 202


@app.post("/api/session/<sid>/items/<int:idx>/download")
def start_download(sid, idx):
    s = get_session(sid)
    it = s.item(idx)
    mode = (request.get_json(silent=True) or {}).get("mode", "h264")
    if mode not in ("h264", "any"):
        return jsonify(error="Format tidak valid."), 400
    if it["state"] != "ready":
        return jsonify(error="Link belum siap."), 409
    if busy(s):
        return jsonify(error="Masih ada proses yang berjalan. Tunggu sebentar."), 409
    it["video"]["state"] = "running"
    threading.Thread(target=_video_worker, args=(s, it, mode), daemon=True).start()
    return jsonify(ok=True), 202


@app.post("/api/session/<sid>/photos")
def start_photos(sid):
    s = get_session(sid)
    body = request.get_json(silent=True) or {}
    fmt = body.get("format", "png")
    try:
        tol = float(body.get("tol", 6))
    except (TypeError, ValueError):
        tol = 6.0
    if fmt not in core.IMG_FORMATS or not 1 <= tol <= 30:
        return jsonify(error="Pengaturan tidak valid."), 400
    if not any(it["state"] == "ready" for it in s.items):
        return jsonify(error="Belum ada link yang siap."), 409
    if busy(s):
        return jsonify(error="Masih ada proses yang berjalan. Tunggu sebentar."), 409
    s.photos["state"] = "running"
    threading.Thread(target=_photos_worker, args=(s, fmt, tol), daemon=True).start()
    return jsonify(ok=True), 202


def _file(path, **kw):
    if not path or not os.path.isfile(path):
        abort(404)
    return send_file(path, conditional=True, **kw)


@app.get("/api/session/<sid>/items/<int:idx>/preview.mp4")
def preview_file(sid, idx):
    it = get_session(sid).item(idx)
    return _file(it["preview"].get("file") if it["preview"]["state"] == "done" else None, mimetype="video/mp4")


@app.get("/api/session/<sid>/items/<int:idx>/video")
def video_file(sid, idx):
    s = get_session(sid)
    it = s.item(idx)
    if it["video"]["state"] != "done":
        abort(404)
    name = f"{core.clean_name((it['info'] or {}).get('title'), 'video')}_{idx}.mp4"
    return _file(str(s.video_path(idx)), mimetype="video/mp4",
                 as_attachment=request.args.get("download") == "1", download_name=name)


@app.get("/api/session/<sid>/photos.zip")
def photos_zip(sid):
    s = get_session(sid)
    z = s.photos.get("zip") if s.photos["state"] == "done" else None
    if not z:
        abort(404)
    return _file(z["path"], mimetype="application/zip", as_attachment=True, download_name=z["name"])


@app.get("/api/session/<sid>/photo/<int:idx>/<name>")
def photo_file(sid, idx, name):
    s = get_session(sid)
    it = s.item(idx)
    hit = next((p for p in it["photos"] if p["name"] == name), None)     # nama dicocokkan dengan daftar, bukan path bebas
    if not hit:
        abort(404)
    if request.args.get("thumb") == "1":
        return _file(os.path.join(os.path.dirname(hit["path"]), "_thumbs", hit["name"] + ".jpg"), mimetype="image/jpeg")
    return _file(hit["path"], as_attachment=request.args.get("download") == "1", download_name=hit["name"])


# ------------------------------------------------------------------ halaman
@app.get("/")
def index():
    return send_from_directory(FRONTEND, "index.html")


@app.get("/<path:filename>")
def static_files(filename):
    if filename.startswith("api/"):
        abort(404)
    return send_from_directory(FRONTEND, filename)
