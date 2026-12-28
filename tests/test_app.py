"""Tes tanpa jaringan: yt-dlp & CDN Bilibili disimulasikan; ffmpeg, Flask, deteksi gambar asli.
Jalankan:  python -m unittest discover -s tests -v
"""
import os, re, subprocess, sys, tempfile, time, types, unittest, warnings, zipfile, io

warnings.simplefilter("ignore", ResourceWarning)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["ALLOW_PRIVATE_URLS"] = "1"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="fc-test-")

FAKE = {}


class FakeYDL:
    def __init__(self, opts=None): self.opts = opts or {}
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def extract_info(self, url, download=False):
        if download: raise RuntimeError("HTTP Error 567: Unknown Status")
        if url not in FAKE: raise RuntimeError("Unsupported URL")
        return FAKE[url]
    def download(self, urls): raise RuntimeError("HTTP Error 567: Unknown Status")


try:
    import yt_dlp  # noqa
except ImportError:
    m = types.ModuleType("yt_dlp"); m.YoutubeDL = FakeYDL
    u = types.ModuleType("yt_dlp.utils"); u.download_range_func = lambda *a, **k: None
    m.utils = u; sys.modules["yt_dlp"], sys.modules["yt_dlp.utils"] = m, u

from backend import app as appmod, core  # noqa: E402


def make_slideshow(tmp, n=3):
    exe = core.ffmpeg_exe(); srcs = ["testsrc", "smptebars", "testsrc2", "rgbtestsrc"][:n]
    args, fc = [], ""
    for i, s in enumerate(srcs):
        args += ["-f", "lavfi", "-t", "2", "-i", f"{s}=size=320x240:rate=25"]
        fc += f"[{i}:v]format=yuv420p,setsar=1[s{i}];"
    fc += "".join(f"[s{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0,pad=400:300:40:30:black,format=yuv420p[v]"
    v, a = os.path.join(tmp, "v.mp4"), os.path.join(tmp, "a.m4a")
    fl = ["-movflags", "+frag_keyframe+empty_moov+default_base_moof"]
    subprocess.run([exe, "-y", "-loglevel", "error", *args, "-filter_complex", fc, "-map", "[v]", "-c:v", "libx264", *fl, v], check=True)
    subprocess.run([exe, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=duration={2*n}", "-c:a", "aac", *fl, a], check=True)
    with open(v, "rb") as f1, open(a, "rb") as f2: return f1.read(), f2.read()


class Resp:
    def __init__(self, code, body=b"", total=None, start=0):
        self.status_code, self.content, self.headers = code, body, {}
        if code == 206: self.headers["Content-Range"] = f"bytes {start}-{start+len(body)-1}/{total}"
    def close(self): pass
    def iter_content(self, n): yield self.content


class Cdn:
    GOOD = "upos-sz-mirrorali.bilivideo.com"
    def __init__(self, vid, aud): self.vid, self.aud = vid, aud
    def get(self, u, headers=None, stream=False, timeout=0):
        host, body = u.split("/")[2], (self.aud if "/a" in u else self.vid)
        a, b = [int(x) for x in re.match(r"bytes=(\d+)-(\d+)", headers["Range"]).groups()]
        if host == "upos-hz-mirrorakam.akamaized.net": return Resp(206, body[a:b+1], len(body), a) if b - a <= 1 else Resp(403)
        if host == self.GOOD: return Resp(416) if a >= len(body) else Resp(206, body[a:b+1], len(body), a)
        return Resp(403)


def bili(title, uploader="Kanal Uji"):
    base = "https://xy1.mcdn.bilivideo.cn/"
    return {"title": title, "duration": 6, "uploader": uploader, "thumbnail": "", "formats": [
        {"format_id": "30280", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 231, "url": base + "a30280.m4s?x=1"},
        {"format_id": "30080", "vcodec": "avc1.640032", "acodec": "none", "width": 400, "height": 300, "tbr": 779, "url": base + "v30080.m4s?x=1"}]}


def wait(client, sid, pred, timeout=90):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = client.get(f"/api/session/{sid}").get_json()
        if pred(s): return s
        time.sleep(0.2)
    raise AssertionError("timeout: " + str(s)[:400])


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(); cls.vid, cls.aud = make_slideshow(cls.tmp)
        core.req_session = lambda: Cdn(cls.vid, cls.aud); core.time.sleep = lambda s: None
        cls.c = appmod.app.test_client()
        FAKE.clear(); FAKE["https://b.example/1"] = bili("Video: Satu/Dua?"); FAKE["https://b.example/2"] = bili("Video: Satu/Dua?")

    def detect(self, text):
        sid = self.c.post("/api/detect", json={"text": text}).get_json()["sid"]
        return sid, wait(self.c, sid, lambda s: all(i["state"] in ("ready", "error") for i in s["items"]))

    def test_validation(self):
        self.assertEqual(self.c.post("/api/detect", json={"text": "tidak ada link"}).status_code, 400)
        self.assertEqual(self.c.get("/api/session/nope").status_code, 404)
        self.assertEqual(self.c.get("/").status_code, 200)
        self.assertEqual(core.parse_urls("a https://x.y/1,https://x.y/2\nhttps://x.y/1"), ["https://x.y/1", "https://x.y/2"])

    def test_private_blocked(self):
        old = core.ALLOW_PRIVATE; core.ALLOW_PRIVATE = False
        try:
            _, s = self.detect("http://127.0.0.1/x")
            self.assertEqual(s["items"][0]["state"], "error"); self.assertIn("privat", s["items"][0]["error"])
        finally: core.ALLOW_PRIVATE = old

    def test_detect_mixed_and_error_isolated(self):
        _, s = self.detect("https://b.example/1 https://b.example/zzz https://b.example/2")
        self.assertEqual([i["state"] for i in s["items"]], ["ready", "error", "ready"])
        self.assertEqual(s["items"][0]["info"]["max_h264"], {"w": 400, "h": 300})
        self.assertNotIn("raw", s["items"][0])

    def test_preview_and_video_download(self):
        sid, _ = self.detect("https://b.example/1")
        self.c.post(f"/api/session/{sid}/items/1/preview")
        wait(self.c, sid, lambda s: s["items"][0]["preview"]["state"] == "done")
        self.assertEqual(self.c.get(f"/api/session/{sid}/items/1/preview.mp4").status_code, 200)
        self.assertEqual(self.c.post(f"/api/session/{sid}/items/1/download", json={"mode": "x"}).status_code, 400)
        self.assertEqual(self.c.post(f"/api/session/{sid}/items/1/download", json={"mode": "h264"}).status_code, 202)
        s = wait(self.c, sid, lambda s: s["items"][0]["video"]["state"] in ("done", "error"))
        v = s["items"][0]["video"]; self.assertEqual(v["state"], "done", v)
        self.assertEqual((v["w"], v["h"], v["codec"]), (400, 300, "h264"))
        r = self.c.get(f"/api/session/{sid}/items/1/video?download=1")
        self.assertEqual(r.status_code, 200); self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertIn("_1.mp4", r.headers["Content-Disposition"] + (r.headers.get("Content-Disposition") or ""))

    def test_photos_zip_two_links_same_caption(self):
        sid, _ = self.detect("https://b.example/1 https://b.example/2")
        self.assertEqual(self.c.post(f"/api/session/{sid}/photos", json={"format": "png", "tol": 6}).status_code, 202)
        s = wait(self.c, sid, lambda s: s["photos"]["state"] in ("done", "error"), 180)
        self.assertEqual(s["photos"]["state"], "done", s["photos"])
        self.assertEqual(s["photos"]["total"], 6)
        for it in s["items"]:
            self.assertEqual(len(it["photos"]), 3)
            self.assertTrue(all((p["w"], p["h"]) == (320, 240) for p in it["photos"]), it["photos"])   # border hitam terpotong
        z = zipfile.ZipFile(io.BytesIO(self.c.get(f"/api/session/{sid}/photos.zip").data))
        names = z.namelist()
        self.assertTrue(all(n.startswith("Kanal Uji_photo/") for n in names), names)
        self.assertIn("Kanal Uji_photo/Video_ Satu_Dua_link1_1.png", names)       # caption kembar -> _link<N>
        self.assertIn("Kanal Uji_photo/Video_ Satu_Dua_link2_3.png", names)
        self.assertEqual(len(names), 6); self.assertIsNone(z.testzip())
        p0 = s["items"][0]["photos"][0]["name"]
        self.assertEqual(self.c.get(f"/api/session/{sid}/photo/1/{p0}?thumb=1").mimetype, "image/jpeg")
        self.assertEqual(self.c.get(f"/api/session/{sid}/photo/1/..%2f..%2fetc").status_code, 404)

    def test_all_hosts_blocked(self):
        sid, _ = self.detect("https://b.example/1")
        core.req_session = lambda: Cdn.__new__(Cdn)           # tak ada data => tiap host menolak
        class Deny:
            def get(self, *a, **k): return Resp(403)
        core.req_session = lambda: Deny()
        try:
            self.c.post(f"/api/session/{sid}/items/1/download", json={"mode": "h264"})
            s = wait(self.c, sid, lambda s: s["items"][0]["video"]["state"] in ("done", "error"))
            self.assertEqual(s["items"][0]["video"]["state"], "error"); self.assertIn("cookies.txt", s["items"][0]["video"]["error"])
        finally: core.req_session = lambda: Cdn(self.vid, self.aud)


if __name__ == "__main__":
    unittest.main()
