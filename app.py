"""Aplikasi web.

Komputer sendiri:  python app.py   ->  buka http://127.0.0.1:5000
Render (cloud):    gunicorn app:app (lihat render.yaml)

Server hanya MEMPROSES PDF. Buka & Save dibuat oleh pelayar (Edge / Chrome) melalui
File System Access API: fail dibuka dari komputer pengguna dan Save menulis terus ke fail
asal (macam Nitro). History & backup disimpan dalam pelayar setiap pengguna, bukan di server.

Pembolehubah persekitaran (pilihan):
  APP_PASSWORD  - jika ditetapkan, pengguna perlu masukkan kata laluan ini dahulu
  SECRET_KEY    - kunci sesi log masuk (Render menjananya sendiri)
  SOURCE_URL    - pautan kod sumber yang ditunjuk di bawah halaman
"""
import hmac
import io
import json
import os
import threading
import time
import uuid
from pathlib import Path

import pymupdf as fitz
from flask import (Flask, abort, jsonify, redirect, render_template, request, send_file,
                   session, url_for)

import cropper

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB setiap fail
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("RENDER"))  # https di Render
app.config["PERMANENT_SESSION_LIFETIME"] = 30 * 24 * 3600

PASSWORD = os.environ.get("APP_PASSWORD", "")
SOURCE_URL = os.environ.get("SOURCE_URL", "")

DOCS = {}           # id -> {"name", "bytes", "t"}   (dalam memori sahaja, sementara)
MAX_DOCS = 30       # fail lama dibuang dari memori bila lebih
MAX_BYTES = int(os.environ.get("MAX_DOC_MB", "120")) * 1024 * 1024  # jumlah saiz fail dalam memori
DOC_TTL = 3 * 3600  # fail yang tidak disentuh 3 jam dibuang dari memori
_lock = threading.Lock()
# Server kecil (Render percuma: 0.1 CPU, 512 MB): satu kerja berat (kesan / bersih) pada satu
# masa supaya memori tidak melimpah. Gambar halaman (ringan) tetap boleh dihantar serentak.
_heavy = threading.BoundedSemaphore(int(os.environ.get("HEAVY_JOBS", "1")))


def _is_pdf(data):
    return data[:5] == b"%PDF-"


def _out_name(name):
    """Nama fail hasil = nama asal fail yang dimasukkan."""
    return Path(name or "document.pdf").name


# ---- Kata laluan (pilihan) ---------------------------------------------------------
@app.before_request
def _need_login():
    if not PASSWORD or request.endpoint in ("login", "static", "health"):
        return None
    if session.get("ok"):
        return None
    if request.path.startswith("/api/"):
        return jsonify(error="Please sign in again (reload the page)."), 401
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if not PASSWORD:
        return redirect(url_for("index"))
    bad = False
    if request.method == "POST":
        if hmac.compare_digest(request.form.get("password", "").encode(), PASSWORD.encode()):
            session.permanent = True
            session["ok"] = True
            return redirect(url_for("index"))
        bad = True
        time.sleep(1)  # perlahankan cubaan meneka
    return render_template("login.html", bad=bad), (401 if bad else 200)


@app.get("/healthz")
def health():
    return "ok"


# ---- Dokumen (sementara dalam memori) ---------------------------------------------
def _cleanup(incoming=0):
    """Buang fail lama dari memori: tamat masa, terlalu banyak, atau jumlah saiz terlalu besar.
    Pelayar menghantar semula fail itu sendiri jika ia masih diperlukan."""
    now = time.time()
    for k in [k for k, d in DOCS.items() if now - d["t"] > DOC_TTL]:
        DOCS.pop(k, None)
    while DOCS and (len(DOCS) >= MAX_DOCS
                    or sum(len(d["bytes"]) for d in DOCS.values()) + incoming > MAX_BYTES):
        DOCS.pop(min(DOCS, key=lambda k: DOCS[k]["t"]))


def _register(name, data):
    with _lock:
        _cleanup(len(data))
        doc_id = uuid.uuid4().hex
        DOCS[doc_id] = {"name": name, "bytes": data, "t": time.time()}
    return doc_id


def _get(doc_id):
    d = DOCS.get(doc_id)
    if d:
        d["t"] = time.time()
    return d


@app.get("/")
def index():
    resp = app.make_response(render_template("index.html", source_url=SOURCE_URL,
                                             signed_in=bool(PASSWORD)))
    resp.headers["Cache-Control"] = "no-store"  # sentiasa muat versi terbaru halaman
    return resp


@app.post("/api/analyze")
def analyze():
    """Terima PDF dari pelayar -> kesan kotak. detect=0: fail sudah bersih (selepas Save)."""
    f = request.files.get("file")
    if not f:
        abort(400, "No file")
    data = f.read()
    if not _is_pdf(data):
        return jsonify(error="This file is not a PDF."), 400
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception:
        return jsonify(error="This PDF is damaged or cannot be read."), 400
    if doc.needs_pass:
        return jsonify(error="This PDF is password-protected."), 400
    detect = request.form.get("detect", "1") != "0"
    with _heavy:
        detected = cropper.detect_document(doc) if detect else [[] for _ in doc]
        # perkataan sedia ada di luar kotak: 0 / sedikit = muka imbasan (perlu OCR)
        words = [_count_words(p, d) for p, d in zip(doc, detected)]
    pages = [{"w": p.rect.width, "h": p.rect.height, "boxes": d, "words": n}
             for p, d, n in zip(doc, detected, words)]
    doc.close()
    doc_id = _register(f.filename, data)
    return jsonify(id=doc_id, name=f.filename, pages=pages)


def _count_words(page, boxes):
    rects = [fitz.Rect(b["rect"]) for b in boxes]
    n = sum(1 for w in page.get_text("words") if not any(fitz.Rect(w[:4]).intersects(r) for r in rects))
    return n


@app.get("/api/ocrimg/<doc_id>/<int:n>.jpg")
def ocr_image(doc_id, n):
    """Gambar muka resolusi tinggi (kelabu) untuk OCR. OCR dibuat dalam pelayar pengguna."""
    d = _get(doc_id) or abort(404)
    doc = fitz.open(stream=d["bytes"], filetype="pdf")
    if not 0 <= n < len(doc):
        abort(404)
    page = doc[n]
    dpi = min(300, 4200 * 72 / max(page.rect.width, page.rect.height, 1))  # had saiz muka besar
    jpg = page.get_pixmap(dpi=int(dpi), colorspace=fitz.csGRAY).tobytes("jpg", jpg_quality=90)
    cropper._free_store(page)
    doc.close()
    return send_file(io.BytesIO(jpg), mimetype="image/jpeg", max_age=600)


@app.get("/api/page/<doc_id>/<int:n>.png")
def page_png(doc_id, n):
    d = _get(doc_id) or abort(404)
    doc = fitz.open(stream=d["bytes"], filetype="pdf")
    if not 0 <= n < len(doc):
        abort(404)
    page = doc[n]
    png = page.get_pixmap(dpi=110).tobytes("png")
    cropper._free_store(page)
    doc.close()
    return send_file(io.BytesIO(png), mimetype="image/png", max_age=3600)


@app.post("/api/clean/<doc_id>")
def clean(doc_id):
    """Proses kotak -> pulangkan PDF hasil. Pelayar menulisnya terus ke fail asal (Save)
    atau memuat turunnya. Hasil juga didaftar sebagai dokumen baharu (X-Doc-Id) supaya
    halaman boleh tunjuk fail yang sudah disimpan."""
    d = _get(doc_id)
    if not d:
        return jsonify(error="gone"), 404
    body = request.get_json()
    boxes = body["boxes"]  # list (ikut muka) of list [x0,y0,x1,y1]
    ocr = body.get("ocr") or None  # {muka: [baris]} - teks OCR dari pelayar (pilihan)
    with _heavy:
        out, warnings = cropper.clean_bytes(d["bytes"], boxes, return_warnings=True, ocr=ocr)
    DOCS.pop(doc_id, None)  # pelayar kini guna fail hasil (X-Doc-Id); salinan lama tak perlu
    new_id = _register(d["name"], out)
    resp = send_file(io.BytesIO(out), mimetype="application/pdf",
                     as_attachment=True, download_name=_out_name(d["name"]))
    resp.headers["X-Warnings"] = json.dumps(warnings)  # ascii-escaped
    resp.headers["X-Doc-Id"] = new_id
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.errorhandler(413)
def too_big(_e):
    return jsonify(error="This file is too big (maximum 100 MB)."), 413


if __name__ == "__main__":
    # use_reloader: ubah kod -> server mula semula sendiri dengan kod baharu
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False, use_reloader=True)
