"""Logika inti — dipindahkan dari notebook Colab "MultiLink v3" (perilaku sama):

  * baca info video (yt-dlp), unduh MP4 H.264+AAC resolusi tertinggi
  * jalur langsung Bilibili (ganti host CDN saat 403/567), preview singkat
  * deteksi gambar pada video slideshow, potong border hitam, ZIP berurutan
"""
import glob
import io
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import time
import zipfile
from urllib.parse import urlsplit, urlunsplit

import numpy as np
import requests
from PIL import Image

try:
    import yt_dlp
    from yt_dlp.utils import download_range_func
except ImportError:  # dicek saat dipakai
    yt_dlp = None
    download_range_func = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COOKIES = os.environ.get("COOKIES_FILE") or os.path.join(ROOT, "cookies.txt")   # opsional (akun login)
PROXY = os.environ.get("PROXY", "")
MAX_DURATION = int(os.environ.get("MAX_DURATION_SEC", "7200"))
ALLOW_PRIVATE = os.environ.get("ALLOW_PRIVATE_URLS") == "1"

# H.264 (avc1) + AAC (mp4a) = MP4 yang bisa diputar di hampir semua pemutar. AV1/HEVC sengaja dihindari.
PREVIEW_FORMAT = "wv*[vcodec^=avc1]+wa/b[vcodec^=avc1]/wv*+wa/w/bv*+ba/b"
H264_BEST = "bv*[vcodec^=avc1]+ba[acodec^=mp4a]/bv*[vcodec^=avc1]+ba/b[vcodec^=avc1]"
ANY_BEST = "bv*+ba/b/best"

UPOS_MIRRORS = [
    "upos-sz-mirrorcos.bilivideo.com", "upos-sz-mirrorcosb.bilivideo.com",
    "upos-sz-mirrorbos.bilivideo.com", "upos-sz-mirrorhw.bilivideo.com",
    "upos-sz-mirrorhwb.bilivideo.com", "upos-sz-upcdnbda2.bilivideo.com",
    "upos-sz-upcdnws.bilivideo.com", "upos-hz-mirrorakam.akamaized.net",
    "upos-sz-mirrorali.bilivideo.com", "upos-sz-mirroraliov.bilivideo.com",
    "upos-sz-mirror08h.bilivideo.com", "upos-sz-mirroralib.bilivideo.com",
    "upos-sz-mirror08c.bilivideo.com",
]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


class UserError(Exception):
    """Pesannya aman & berguna untuk ditampilkan ke pengguna."""


class Ctx:
    def __init__(self, log=None, progress=None):
        self.log = log or (lambda m: None)
        self.progress = progress or (lambda p: None)


# ------------------------------------------------------------------ util
def ffmpeg_exe():
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def parse_urls(text):
    """Semua URL dalam teks (dipisah spasi / Enter / koma), urutan input dipertahankan, tanpa duplikat."""
    seen, out = set(), []
    for u in re.findall(r"https?://[^\s,;]+", text or ""):
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def validate_url(url):
    p = urlsplit((url or "").strip())
    if p.scheme not in ("http", "https") or not p.hostname:
        raise UserError("Link tidak valid (harus diawali http:// atau https://).")
    if not ALLOW_PRIVATE:
        try:
            infos = socket.getaddrinfo(p.hostname, None)
        except socket.gaierror:
            raise UserError("Alamat tidak ditemukan (DNS gagal).")
        for i in infos:
            ip = ipaddress.ip_address(i[4][0].split("%")[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise UserError("Alamat jaringan internal/privat tidak diizinkan.")
    return url.strip()


class QLogger:
    """Menyimpan pesan yt-dlp supaya kode error (403/567/dll.) bisa dibaca."""

    def __init__(self):
        self.lines = []

    def _add(self, m):
        self.lines = (self.lines + [str(m)])[-40:]

    def debug(self, m): self._add(m)
    def info(self, m): self._add(m)
    def warning(self, m): self._add(m)
    def error(self, m): self._add(m)


def err_text(e, q=None):
    blob = " ".join(q.lines if q else []) + " " + str(e)
    codes = re.findall(r"HTTP Error (\d+)", blob)
    if codes:
        return f"HTTP Error {codes[-1]}"
    return " ".join(str(e).split()) or repr(e)


def is_retryable(e, q=None):
    m = err_text(e, q) + " " + str(e)
    return any(k in m for k in ("403", "567", "Forbidden", "not available", "unable to download", "ffmpeg exited"))


def clean_name(t, default="hasil", maxlen=80):
    t = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", t or "").strip(" ._")[:maxlen].strip(" ._")
    return t or default


def clear_dir(path):
    for f in glob.glob(os.path.join(path, "*")):
        try:
            os.remove(f) if os.path.isfile(f) else shutil.rmtree(f)
        except Exception:
            pass


def video_formats(info):
    return [f for f in info.get("formats", []) if f.get("vcodec") not in (None, "none") and f.get("height")]


def is_h264(f):
    return str(f.get("vcodec") or "").startswith(("avc1", "h264"))


def is_bili(info):
    return any("bilivideo" in str(f.get("url") or "") for f in video_formats(info)[:3])


def probe_stream(path):
    """(codec, lebar, tinggi) stream video pertama; None bila file tidak punya video."""
    exe = ffmpeg_exe()
    if not exe:
        return None
    p = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True, text=True, errors="replace")
    m = re.search(r"Video: (\w+)[^\n]*?[ ,](\d{2,5})x(\d{2,5})(?=[ ,\[]|$)", p.stderr, re.M)
    return (m.group(1), int(m.group(2)), int(m.group(3))) if m else None


def fmt_dur(sec):
    sec = int(sec or 0)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ------------------------------------------------------------------ info
def base_opts(q):
    o = {"quiet": True, "no_warnings": False, "noplaylist": True, "logger": q,
         "socket_timeout": 30, "sleep_interval_requests": 1}
    exe = ffmpeg_exe()
    if exe:
        o["ffmpeg_location"] = exe
    if os.path.exists(COOKIES):
        o["cookiefile"] = COOKIES
    if PROXY:
        o["proxy"] = PROXY
    return o


def fetch_info(url):
    """-> (ringkasan untuk UI, info mentah yt-dlp)."""
    if yt_dlp is None:
        raise UserError("yt-dlp belum terpasang. Jalankan: pip install -r requirements.txt")
    url = validate_url(url)
    q = QLogger()
    try:
        with yt_dlp.YoutubeDL(base_opts(q)) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        raise UserError(f"Link tidak bisa dibaca: {err_text(e, q)[:160]}")
    if info.get("is_live"):
        raise UserError("Ini siaran langsung (live). Tunggu sampai selesai agar bisa diunduh.")
    if MAX_DURATION and (info.get("duration") or 0) > MAX_DURATION:
        raise UserError(f"Video terlalu panjang (batas {MAX_DURATION // 60} menit).")
    vf = video_formats(info)
    avc = [f for f in vf if is_h264(f)]
    top = max(vf, key=lambda f: (f["height"], f.get("fps") or 0), default=None)
    top_avc = max(avc, key=lambda f: (f["height"], f.get("tbr") or 0), default=None)
    miss = re.findall(r"Format\(s\) (.+?) (?:are|is) missing", " ".join(q.lines))
    summary = {
        "title": info.get("title") or "(tanpa judul)",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": info.get("duration") or 0,
        "duration_text": fmt_dur(info.get("duration")),
        "thumbnail": info.get("thumbnail") or "",
        "max": {"w": top.get("width"), "h": top["height"]} if top else None,
        "max_h264": {"w": top_avc.get("width"), "h": top_avc["height"]} if top_avc else None,
        "vertical": bool(top and top.get("width") and top["height"] > top["width"]),
        "hidden_formats": miss[-1] if miss else None,
        "bilibili": is_bili(info),
    }
    return summary, info


# ------------------------------------------------------------------ unduh langsung (requests) + ganti host CDN
def req_session():
    s = requests.Session()
    if PROXY:
        s.proxies = {"http": PROXY, "https": PROXY}
    if os.path.exists(COOKIES):
        try:
            from http.cookiejar import MozillaCookieJar
            cj = MozillaCookieJar(COOKIES)
            cj.load(ignore_discard=True, ignore_expires=True)
            s.cookies.update(cj)
        except Exception:
            pass
    return s


def bili_headers(fmt=None):
    h = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
    if fmt and fmt.get("http_headers"):
        h.update(fmt["http_headers"])
    return h


def swap_host(u, host):
    p = urlsplit(u)
    return urlunsplit((p.scheme, host, p.path, p.query, p.fragment))


def probe(sess, u, headers):
    try:
        r = sess.get(u, headers={**headers, "Range": "bytes=0-1"}, timeout=15, stream=True)
        code = r.status_code
        r.close()
        return code
    except Exception:
        return "err"


def fetch_file(sess, u, headers, dest, max_bytes=None, chunk=4 << 20, on_progress=None):
    """Unduh per potongan memakai header Range (seperti pemutar web)."""
    start, total = 0, None
    with open(dest, "wb") as f:
        while True:
            end = start + chunk - 1
            if max_bytes:
                end = min(end, max_bytes - 1)
            r = sess.get(u, headers={**headers, "Range": f"bytes={start}-{end}"}, stream=True, timeout=30)
            code = r.status_code
            if code == 416:
                break
            if code not in (200, 206):
                r.close()
                raise RuntimeError(f"HTTP Error {code}")
            if code == 200:                       # server mengabaikan Range
                f.seek(0)
                f.truncate()
                got = 0
                for part in r.iter_content(1 << 20):
                    f.write(part)
                    got += len(part)
                    if max_bytes and got >= max_bytes:
                        break
                r.close()
                break
            cr = r.headers.get("Content-Range") or ""
            if "/" in cr and cr.split("/")[-1].isdigit():
                total = int(cr.split("/")[-1])
            data = r.content
            f.write(data)
            start += len(data)
            if on_progress and total:
                on_progress(min(start / total, 1.0))
            if not data or (total and start >= total) or (max_bytes and start >= max_bytes):
                break
    return dest


def merge_mp4(vpath, apath, out_path, seconds=None):
    cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-err_detect", "ignore_err", "-i", vpath, "-i", apath]
    if seconds:
        cmd += ["-t", str(seconds), "-shortest"]
    cmd += ["-c", "copy", "-movflags", "+faststart", out_path]
    subprocess.run(cmd, check=True)


def mirror_download(info, cand_v, out_dir, ctx, max_bytes=None, clip=None, quiet=False, low_audio=False):
    """Unduh stream video+audio langsung; bila host asli menolak (403/567) coba host mirror CDN lain."""
    say = (lambda m: None) if quiet else ctx.log
    os.makedirs(out_dir, exist_ok=True)
    sess = req_session()
    afs = [f for f in info.get("formats", [])
           if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none") and f.get("url")]
    afs.sort(key=lambda f: (str(f.get("acodec") or "").startswith("mp4a"), f.get("abr") or f.get("tbr") or 0),
             reverse=True)
    if low_audio:
        afs.sort(key=lambda f: f.get("abr") or f.get("tbr") or 0)
    afs = afs[:3]
    if not afs:
        return None
    cand_v = sorted([f for f in cand_v if f.get("url")],
                    key=lambda f: (f.get("height") or 0, f.get("tbr") or 0), reverse=True)[:4]
    for vf in cand_v:
        vurl = vf["url"]
        orig = urlsplit(vurl).netloc
        say(f"Jalur langsung {vf.get('width')}x{vf.get('height')} ({str(vf.get('vcodec'))[:4]})")
        for host in [orig] + [h for h in UPOS_MIRRORS if h != orig]:
            vu = vurl if host == orig else swap_host(vurl, host)
            cv = probe(sess, vu, bili_headers(vf))
            short = host.split(".")[0]
            if cv not in (200, 206):
                say(f"  · {short}: video {cv}")
                time.sleep(0.4)
                continue
            chosen, ca = None, None
            for af in afs:
                au = af["url"] if host == orig else swap_host(af["url"], host)
                ca = probe(sess, au, bili_headers(af))
                if ca in (200, 206):
                    chosen = (af, au)
                    break
            if not chosen:
                say(f"  · {short}: video {cv}, audio {ca}")
                time.sleep(0.4)
                continue
            say(f"  ✔ {short}: mengunduh…")
            try:
                clear_dir(out_dir)
                vpath = fetch_file(sess, vu, bili_headers(vf), os.path.join(out_dir, "_v.mp4"), max_bytes,
                                   on_progress=lambda p: ctx.progress(p * 0.85))
                apath = fetch_file(sess, chosen[1], bili_headers(chosen[0]), os.path.join(out_dir, "_a.m4a"),
                                   min(max_bytes, 2 << 20) if max_bytes else None,
                                   on_progress=lambda p: ctx.progress(0.85 + p * 0.1))
                outp = os.path.join(out_dir, "hasil.mp4")
                merge_mp4(vpath, apath, outp, seconds=clip)
                for p in (vpath, apath):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
                return {"path": outp, "width": vf.get("width"), "height": vf.get("height")}
            except Exception as e:
                say(f"  ✖ gagal di tengah unduhan ({err_text(e)[:80]}), coba host berikutnya")
    return None


# ------------------------------------------------------------------ yt-dlp
def newest_output(d):
    c = [p for p in glob.glob(os.path.join(d, "*"))
         if not p.endswith((".part", ".ytdl", ".temp")) and os.path.isfile(p)]
    mp4 = [p for p in c if p.endswith(".mp4")]
    c = mp4 or c
    return max(c, key=os.path.getsize) if c else None


def ytdlp_download(url, selector, sort, out_dir, q, ctx, ext_dl=None):
    os.makedirs(out_dir, exist_ok=True)
    clear_dir(out_dir)
    q.lines.clear()

    def hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                ctx.progress(min(d["downloaded_bytes"] / total, 1.0) * 0.95)

    opts = base_opts(q)
    opts.update({"outtmpl": os.path.join(out_dir, "%(id)s.%(ext)s"), "format": selector, "format_sort": sort,
                 "merge_output_format": "mp4", "concurrent_fragment_downloads": 1, "retries": 1,
                 "fragment_retries": 1, "retry_sleep_functions": {"http": lambda n: 2, "fragment": lambda n: 2},
                 "progress_hooks": [hook]})
    if ext_dl:
        opts["external_downloader"] = {"default": ext_dl}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=True)


def make_preview(url, out_dir, secs, q):
    os.makedirs(out_dir, exist_ok=True)
    opts = base_opts(q)
    opts.update({"format": PREVIEW_FORMAT, "outtmpl": os.path.join(out_dir, "preview.%(ext)s"),
                 "merge_output_format": "mp4", "download_ranges": download_range_func(None, [(0, secs)])})
    last_err = None
    for drop in (False, True):
        o = dict(opts)
        if drop:
            o.pop("download_ranges", None)
        clear_dir(out_dir)
        try:
            with yt_dlp.YoutubeDL(o) as ydl:
                ydl.download([url])
            last_err = None
            break
        except Exception as e:
            last_err = e
            if re.search(r"HTTP Error (403|567)", err_text(e, q)):
                break
            time.sleep(1)
    if last_err is not None:
        raise last_err
    found = glob.glob(os.path.join(out_dir, "preview.*"))
    return found[0] if found else None


def build_preview(url, info, out_dir, secs, ctx):
    """Preview singkat H.264 kualitas rendah. Mengembalikan path file, atau melempar UserError."""
    avc = [f for f in video_formats(info) if is_h264(f)]
    path = None
    if avc and is_bili(info):
        lowest = min(avc, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0))
        r = mirror_download(info, [lowest], out_dir, ctx, max_bytes=8 << 20, clip=secs, quiet=True, low_audio=True)
        path = r["path"] if r else None
    if not path:
        q = QLogger()
        try:
            path = make_preview(url, out_dir, secs, q)
        except Exception as e:
            raise UserError(f"Preview tidak bisa dibuat ({err_text(e, q)[:100]}). Download tetap bisa dicoba.")
    if not path or not probe_stream(path):
        raise UserError("Preview tidak berisi video.")
    return path


def download_video(url, info, mode, work_dir, final_path, ctx):
    """Unduh MP4 resolusi tertinggi (mode 'h264' disarankan | 'any') -> dict hasil. Melempar UserError bila gagal."""
    os.makedirs(work_dir, exist_ok=True)
    clear_dir(work_dir)
    q = QLogger()
    vf = video_formats(info)
    avc = [f for f in vf if is_h264(f)]
    use_h264 = mode != "any" and bool(avc)
    warnings = []
    if mode != "any" and not avc:
        warnings.append("Tidak ada stream H.264; memakai codec terbaik yang tersedia.")
    selector = H264_BEST if use_h264 else ANY_BEST
    sort = (["res", "fps", "vcodec:h264", "br", "ext:mp4:m4a"] if use_h264
            else ["res", "fps", "hdr:12", "vcodec", "acodec", "br"])
    cand_v = avc if use_h264 else vf
    ctx.log("Mengunduh MP4 (" + ("H.264 + AAC" if use_h264 else "codec tertinggi") + ")…")

    path, last_err = None, None
    if is_bili(info) and cand_v:
        r = mirror_download(info, cand_v, work_dir, ctx)
        if r:
            path = r["path"]
    if path is None:
        for label, dl in (("yt-dlp", None), ("yt-dlp via ffmpeg", "ffmpeg")):
            try:
                ctx.log(f"Mencoba {label}…")
                ytdlp_download(url, selector, sort, work_dir, q, ctx, dl)
                path = newest_output(work_dir)
                if path:
                    break
            except Exception as e:
                last_err = e
                ctx.log(f"  ✖ {label} gagal: {err_text(e, q)[:100]}")
                if not is_retryable(e, q):
                    break
    if path is None:
        msg = err_text(last_err, q) if last_err else "Semua percobaan gagal"
        hint = ""
        if re.search(r"403|567", msg):
            hint = (" Server situs menolak request (bukan error program): coba lagi nanti, ganti jaringan, atau "
                    "taruh cookies.txt (akun login) di folder proyek.")
        raise UserError(f"Gagal mengunduh: {msg}.{hint}")
    st = probe_stream(path)
    if not st:
        raise UserError("File hasil tidak punya stream video (hanya audio). Coba pilih format lain.")
    os.makedirs(os.path.dirname(final_path), exist_ok=True)
    shutil.move(path, final_path)
    shutil.rmtree(work_dir, ignore_errors=True)
    codec, w, h = st
    if use_h264 and codec != "h264":
        warnings.append(f"Codec hasil {codec}, bukan H.264; sebagian pemutar mungkin tidak bisa memutar.")
    target = max((f["height"] for f in (avc if use_h264 else vf)), default=0)
    if target and h < target:
        warnings.append(f"Kualitas tertinggi yang tersedia {target}p, tetapi yang berhasil diunduh {h}p.")
    miss = re.findall(r"Format\(s\) (.+?) (?:are|is) missing", " ".join(q.lines))
    ctx.progress(1.0)
    return {"w": w, "h": h, "codec": codec, "size": os.path.getsize(final_path), "warnings": warnings,
            "at_max": not (target and h < target)}


# ------------------------------------------------------------------ deteksi gambar (slideshow)
SMALL = 64
IMG_FORMATS = {
    "png": ("png", {"format": "PNG", "compress_level": 3}),
    "jpg": ("jpg", {"format": "JPEG", "quality": 100, "subsampling": 0, "optimize": True}),
    "webp": ("webp", {"format": "WEBP", "lossless": True, "quality": 100}),
}


def video_info(path):
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True, errors="replace")
    t = p.stderr
    dur = 0.0
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", t)
    if m:
        dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    st = probe_stream(path)
    cs = None
    m2 = re.search(r"Video:[^\n]*?\b(?:yuvj?\d+p\w*|gbrp\w*)\(([^)]*)\)", t)
    if m2:
        for name in ("bt709", "bt470bg", "smpte170m", "bt2020nc", "smpte240m"):
            if name in m2[1]:
                cs = name
    return {"w": st[1] if st else None, "h": st[2] if st else None, "dur": dur, "cs": cs}


def color_filter(info):
    """HD tanpa tag warna: pemutar umumnya memakai BT.709, samakan agar warna gambar akurat."""
    if info["cs"] is None and (info["h"] or 0) >= 720:
        return "scale=in_color_matrix=bt709"
    return None


def scan_samples(path, sample_sec):
    cmd = [ffmpeg_exe(), "-v", "error", "-i", path, "-an", "-vf",
           f"fps={1 / sample_sec:.5f},scale={SMALL}:{SMALL}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    size = SMALL * SMALL * 3
    n = len(raw) // size
    return np.frombuffer(raw[: n * size], np.uint8).reshape(n, SMALL, SMALL, 3)


def pdiff(a, b):
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean()) / 255 * 100


def find_runs(samples, T):
    """Pergantian gambar = lonjakan perbedaan antar-sampel, atau akumulasi jauh dari awal segmen (crossfade lambat)."""
    t_step, t_anchor = max(1.0, T * 0.5), T * 3
    runs, cur = [], [0]
    anchor = prev = samples[0].astype(np.int16)
    for k in range(1, len(samples)):
        s = samples[k].astype(np.int16)
        if np.abs(s - prev).mean() / 255 * 100 <= t_step and np.abs(s - anchor).mean() / 255 * 100 <= t_anchor:
            cur.append(k)
        else:
            runs.append(cur)
            cur, anchor = [k], s
        prev = s
    runs.append(cur)
    return runs


def grab_frame(path, t, vf=None):
    cmd = [ffmpeg_exe(), "-v", "error", "-ss", f"{max(t, 0):.3f}", "-i", path, "-an", "-frames:v", "1"]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-f", "image2pipe", "-c:v", "png", "-compression_level", "1", "-"]
    data = subprocess.run(cmd, capture_output=True).stdout
    return Image.open(io.BytesIO(data)).convert("RGB") if data else None


def sharpness(img):
    g = np.asarray(img.convert("L"), dtype=np.float32)
    lap = 4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return float(lap.var())


def crop_bars(img, thr=18):
    """Buang border hitam di tepi. Tidak memotong bila sisa gambar < 40% area."""
    g = np.asarray(img.convert("L"))
    m = g > thr
    rows = np.where(m.mean(axis=1) > 0.02)[0]
    cols = np.where(m.mean(axis=0) > 0.02)[0]
    if len(rows) == 0 or len(cols) == 0:
        return img
    y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    if (y1 - y0) * (x1 - x0) < 0.4 * g.shape[0] * g.shape[1]:
        return img
    return img.crop((x0, y0, x1, y1))


def detect_images(path, out_dir, prefix, T=6.0, min_dur=0.5, fmt="png", dedupe=True, crop=True,
                  max_images=60, log=lambda m: None):
    """Deteksi gambar unik pada video; simpan resolusi penuh (+ thumbnail di out_dir/_thumbs)."""
    info = video_info(path)
    dur = info["dur"]
    sample_sec = max(0.1, dur / 4000) if dur else 0.1
    samples = scan_samples(path, sample_sec)
    if len(samples) == 0:
        raise UserError("Video tidak bisa dibaca (tidak ada frame yang berhasil didekode).")
    min_len = max(1, int(round(min_dur / sample_sec)))
    runs = find_runs(samples, T)
    kept = [r for r in runs if len(r) >= min_len]
    groups = []
    for r in kept:
        mid = samples[r[len(r) // 2]]
        hit = next((g for g in groups if dedupe and pdiff(g["rep"], mid) <= T), None)
        if hit:
            hit["runs"].append(r)
        else:
            groups.append({"rep": mid, "runs": [r]})
    if len(groups) > max_images:
        log(f"Terdeteksi {len(groups)} gambar (> batas {max_images}); video ini mungkin bukan slideshow.")
        groups = sorted(groups, key=lambda g: -sum(len(r) for r in g["runs"]))[:max_images]
        groups.sort(key=lambda g: g["runs"][0][0])

    ext, save_kw = IMG_FORMATS.get(fmt, IMG_FORMATS["png"])
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(os.path.join(out_dir, "_thumbs"), exist_ok=True)
    vf = color_filter(info)
    results = []
    for i, g in enumerate(groups, 1):
        run = max(g["runs"], key=len)
        L = len(run)
        mid = run[int(L * 0.2): L - int(L * 0.2)] or run
        pick = sorted({mid[int(q * (len(mid) - 1))] for q in (0.25, 0.5, 0.75)})
        best, best_s = None, -1.0
        for k in pick:                                   # pilih frame paling tajam di tengah segmen
            img = grab_frame(path, k * sample_sec, vf)
            if img is not None:
                s = sharpness(img)
                if s > best_s:
                    best, best_s = img, s
        if best is None:
            continue
        if crop:
            best = crop_bars(best)
        name = f"{prefix}_{i}.{ext}"
        out_path = os.path.join(out_dir, name)
        best.save(out_path, **save_kw)
        th = best.copy()
        th.thumbnail((420, 420))
        th.save(os.path.join(out_dir, "_thumbs", name + ".jpg"), format="JPEG", quality=85)
        results.append({"name": name, "path": out_path, "w": best.width, "h": best.height,
                        "size": os.path.getsize(out_path), "at": round(g["runs"][0][0] * sample_sec, 1)})
    return results


def zip_files(entries, zip_path, top):
    """ZIP datar <top>/<nama>. Waktu file naik 2 detik per entri, jadi urut 'Date modified' = urutan entri."""
    if os.path.exists(zip_path):
        os.remove(zip_path)
    start = time.time() - 2 * (len(entries) + 1)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for i, (src, arc) in enumerate(entries):
            zi = zipfile.ZipInfo.from_file(src, top + "/" + arc)
            zi.date_time = time.localtime(start + 2 * i)[:6]
            zi.compress_type = zipfile.ZIP_STORED
            with open(src, "rb") as fi, z.open(zi, "w", force_zip64=zi.file_size > (1 << 30)) as fo:
                shutil.copyfileobj(fi, fo, 1024 * 1024)
    return zip_path
