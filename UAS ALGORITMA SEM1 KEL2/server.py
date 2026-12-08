"""Jembatan web <-> Python. Jalankan:  python server.py
lalu buka http://127.0.0.1:5000  (JANGAN buka index.html langsung dari folder)
File halaman (index.html, style.css, app.js) boleh di folder web/ ATAU
di folder yang sama dengan server.py. Perhitungan ada di otak.py.
"""
import os
import re
import socket
import threading
import uuid
import webbrowser
from datetime import date
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

from otak import (ALERGEN_TAGS, FOODS, FOOD_BY_ID, WAKTU_MAKAN, aman, baca_log,
                  bmi_info, jumlahkan, lock, nutrisi, parse_alergi, susun_menu,
                  tulis_log)

BASE = Path(__file__).resolve().parent
WEB = BASE / "web" if (BASE / "web" / "index.html").exists() else BASE
HALAMAN = {"index.html", "style.css", "app.js"}  # hanya file ini yang disajikan
TGL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

app = Flask(__name__)


@app.after_request
def no_cache(resp):
    """Cegah browser memakai app.js/index.html versi lama."""
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.get("/favicon.ico")
def favicon():
    return "", 204


@app.get("/<path:nama>")
def statis(nama):
    if nama not in HALAMAN:
        return jsonify(error="Tidak ditemukan."), 404
    return send_from_directory(WEB, nama)


@app.errorhandler(Exception)
def semua_error(e):
    """Selalu balas JSON supaya app.js tidak gagal membaca respons."""
    if isinstance(e, HTTPException):
        return jsonify(error=e.description), e.code
    app.logger.exception("Error server")
    return jsonify(error="Terjadi kesalahan di server."), 500


def to_int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return default


def to_float(v, default=0.0):
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return x if x == x and abs(x) != float("inf") else default  # tolak NaN/inf


def body():
    d = request.get_json(force=True, silent=True)
    return d if isinstance(d, dict) else {}


@app.get("/api/ping")
def ping():
    return jsonify(ok=True, python=True)


@app.get("/api/makanan")
def api_makanan():
    tags, free = parse_alergi(request.args.get("alergi", ""))
    aman_list = [f for f in FOODS if aman(f, tags, free)]
    return jsonify(makanan=aman_list, tersembunyi=len(FOODS) - len(aman_list), alergen=ALERGEN_TAGS)


@app.post("/api/bmi")
def api_bmi():
    d = body()
    berat, tinggi, usia = to_float(d.get("berat"), -1), to_float(d.get("tinggi"), -1), to_float(d.get("usia"), -1)
    if not (20 <= berat <= 300 and 100 <= tinggi <= 250 and 10 <= usia <= 100):
        return jsonify(error="Isi berat (20-300 kg), tinggi (100-250 cm), dan usia (10-100) dengan benar."), 400
    jk = d.get("jk") if d.get("jk") in ("L", "P") else "L"
    return jsonify(bmi_info(berat, tinggi, int(usia), jk, d.get("aktivitas"), d.get("tujuan")))


@app.post("/api/nutrisi")
def api_nutrisi():
    d = body()
    items = []
    daftar = d.get("items", [])
    for it in daftar if isinstance(daftar, list) else []:
        if not isinstance(it, dict):
            continue
        f = FOOD_BY_ID.get(to_int(it.get("id")))
        gram = to_float(it.get("gram"))
        if f and 0 < gram <= 5000:
            items.append({**nutrisi(f, gram), "id": f["id"], "nama": f["nama"], "gram": gram})
    return jsonify(items=items, total=jumlahkan(items))


@app.get("/api/log")
def api_log_get():
    tgl = request.args.get("tanggal", "")
    if not TGL_RE.match(tgl):
        tgl = date.today().isoformat()
    with lock:
        entri = [e for e in baca_log() if e.get("tanggal") == tgl]
    return jsonify(entri=entri, total=jumlahkan(entri))


@app.post("/api/log")
def api_log_add():
    d = body()
    f = FOOD_BY_ID.get(to_int(d.get("food_id")))
    gram = to_float(d.get("gram"))
    if not f or not (0 < gram <= 5000):
        return jsonify(error="Pilih makanan dan isi gram dengan benar."), 400
    tgl = d.get("tanggal")
    if not isinstance(tgl, str) or not TGL_RE.match(tgl):
        tgl = date.today().isoformat()
    waktu = d.get("waktu") if d.get("waktu") in WAKTU_MAKAN else "Sarapan"
    e = {
        "id": uuid.uuid4().hex[:8], "tanggal": tgl, "waktu": waktu,
        "nama": f["nama"], "gram": gram, **nutrisi(f, gram),
    }
    with lock:
        data = baca_log()
        data.append(e)
        tulis_log(data)
    return jsonify(e)


@app.delete("/api/log/<eid>")
def api_log_del(eid):
    with lock:
        tulis_log([e for e in baca_log() if e.get("id") != eid])
    return jsonify(ok=True)


@app.post("/api/rekomendasi")
def api_rekomendasi():
    d = body()
    kalori = to_float(d.get("kalori"), 0)
    if not (800 <= kalori <= 6000):
        return jsonify(error="Target kalori tidak valid (800-6000)."), 400
    tags, free = parse_alergi(d.get("alergi", ""))
    diet = d.get("diet")
    if diet == "tanpa_daging_merah":
        free.append("daging sapi")  # jangan "sapi" saja, nanti "Susu sapi" ikut hilang
    daftar = d.get("disukai", [])
    disukai = {to_int(i) for i in daftar} if isinstance(daftar, list) else set()
    return jsonify(susun_menu(kalori, diet == "vegetarian", disukai, tags, free))


def port_kosong(awal):
    """Cari port yang belum dipakai mulai dari `awal`."""
    for p in range(awal, awal + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return awal


if __name__ == "__main__":
    port = port_kosong(int(os.environ.get("PORT", 5000)))
    url = f"http://127.0.0.1:{port}"
    print(f"Folder halaman: {WEB}")
    print(f"Buka {url}   (tekan Ctrl+C untuk berhenti)")
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)