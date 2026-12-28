"""Jalankan:  python run.py   → buka http://127.0.0.1:5000"""
import os
import threading
import webbrowser

from backend.app import app

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "5000"))

if __name__ == "__main__":
    url = f"http://{HOST}:{PORT}"
    if os.environ.get("NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print(f"\n  Frame Catcher berjalan di {url}   (Ctrl+C untuk berhenti)\n")
    app.run(host=HOST, port=PORT, threaded=True, debug=False)
