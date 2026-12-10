"""
Automatically removes stamps / headers from court case PDFs.

What is detected & removed:
  1. eFILING case stamp (blue, top) -> "BA-A52NCvC-313-10/2025", "Kand. 35", "14/07/2026 11:36:54"
  2. eFILING footer (bottom)        -> QR code, "S/N xxxx", "**Note : Serial number will be used ..."
  3. CLJ / LNS header (top)         -> CLJ Law logo, "[2017] 5 LNS 14", "Legal Network Series", line
  4. Page number (bottom)           -> "19"  (normal text OR inside a scanned PDF)

All other content (judgment text, signatures, etc.) is kept.
Content is permanently removed (redaction), not just covered with a white box.
After removal, the text before & after is compared: if any other word was
also removed, a warning is shown.

Command line usage:
    python cropper.py input.pdf                     # -> output/input.pdf (same name)
    python cropper.py input_folder/ output_folder/  # file names stay the same
"""
import math
import re
import statistics
import sys
from pathlib import Path

import pymupdf as fitz

try:  # untuk kesan nombor muka surat dalam PDF hasil scan
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = None

# --- Corak teks (dipadan pada SATU BARIS PENUH, bukan sebahagian ayat) --------
# No. kes mahkamah, cth: BA-A52NCvC-313-10/2025, WA-22NCC-123-01/2024
# Nombor kes pada cop eFILING, cth:
#   BA-A52NCvC-313-10/2025   PB-83JS-17-05/2024      (Mahkamah Tinggi / Sesyen)
#   J-05-72-02/2026          B-06B-26-08/2025        (Mahkamah Rayuan - satu huruf)
#   W-02(NCvC)(W)-1234-07/2024                       (Mahkamah Rayuan - ada kurungan)
#   02(f)-20-04/2025(B)                              (Mahkamah Persekutuan)
CASE_NO_RE = re.compile(
    r"^(?:[A-Z]{1,3}-[A-Za-z0-9()]+(?:-[A-Za-z0-9()]+)*-\d+-\d{1,2}/\d{4}"
    r"|\d{2}\([a-zA-Z]\)-\d+-\d{1,2}/\d{4})"
    r"(?:\s*\([A-Z]{1,3}\))?$")
STAMP_BLUE = 0x0000FF  # cop eFILING: tulisan Courier warna biru
KAND_RE = re.compile(r"^(Kand|Encl)\.?\s*\d+$", re.I)
DATETIME_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}(:\d{2})?$")
SERIAL_RE = re.compile(r"^S/N\s+\S+$", re.I)
NOTE_RE = re.compile(r"^\**\s*Note\s*:.*serial\s+number\s+will\s+be\s+used", re.I)
# Nota kaki (footnote) judgment: "1 Page 11 & 19 of Common Bundle of Documents",
# "12 Pages 28-31 of ...". Nombor 1-3 digit diikuti teks. JANGAN DIBUANG.
FOOTNOTE_RE = re.compile(r"^\d{1,3}\s*[^\d\s\-–.)/]")
# Permulaan perenggan judgment: "[12] The ...", "5. Saya ...", "(a) the ..." (bukan "[2026] 3 BLJ")
PARA_START_RE = re.compile(r"^(\[\d{1,3}\]|\d{1,3}\.|\([a-zA-Z0-9]{1,4}\))\s+[A-Za-z]")
PAGE_NO_RE = re.compile(r"^(-\s*)?\d{1,4}(\s*-)?$")  # "19" atau "- 19 -"
# Header laporan undang-undang: "[2017] 5 LNS 14", "[2020] 1 CLJ 234", "[2019] MELRU 2942",
# "[2026] MLRHU 2664", "[2024] SLRAU 16"
CITATION_RE = re.compile(r"^\[\d{4}\]\s*\d*\s*[A-Z]{2,6}(\s*\([A-Za-z]+\))?\s*\d+$")
PG_RE = re.compile(r"^pg\.?\s*\d+$", re.I)  # "pg 12" dalam header MELRU / MLRHU / SLRAU
CLJ_SERIES_RE = re.compile(r"^(Legal Network Series|Current Law Journal|Malayan Law Journal)$", re.I)

TOP_ZONE = 0.12     # 12% atas = zon cop eFILING
CLJ_ZONE = 0.16     # 16% atas = zon header CLJ (header CLJ lebih rendah sedikit)
BOTTOM_ZONE = 0.12  # 12% bawah = zon footer QR & nombor muka surat
PAD = 1.0           # margin kecil (point) sekeliling setiap item
CORNER = 80         # tanda potong: dalam 80pt dari penjuru muka surat


_TEXT_FLAGS = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES  # teks sahaja, gambar tak di-decode


def _cache(page):
    """Cache setiap muka (dalam dokumen itu sendiri) supaya teks & senarai gambar diekstrak
    sekali sahaja. Dikosongkan oleh _clear_cache() bila PDF diubah."""
    doc = page.parent
    c = getattr(doc, "_autocrop_cache", None)
    if c is None:
        c = doc._autocrop_cache = {}
    return c.setdefault(page.number, {})


def _clear_cache(doc):
    doc._autocrop_cache = {}


def _free_store(page=None):
    """Kosongkan cache gambar dalaman MuPDF (boleh mencecah ratusan MB untuk PDF scan).
    Penting di server kecil (Render percuma: 512 MB) supaya tidak kehabisan memori.
    Jika `page` diberi: hanya bila muka itu ada gambar besar (scan) - muka teks biasa
    dibiarkan supaya font tidak perlu dimuat semula setiap muka (lebih laju)."""
    if page is not None and not any(im[2] * im[3] > 1_000_000 for im in page.get_images(full=True)):
        return
    fitz.TOOLS.store_shrink(100)


def _blocks(page):
    c = _cache(page)
    if "blocks" not in c:
        c["blocks"] = page.get_text("dict", flags=_TEXT_FLAGS)["blocks"]
    return c["blocks"]


def _lines(page):
    """(teks penuh baris, bbox baris) untuk setiap baris teks."""
    for b in _blocks(page):
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            r = fitz.Rect(spans[0]["bbox"])
            for s in spans[1:]:
                r |= fitz.Rect(s["bbox"])
            yield "".join(s["text"] for s in line["spans"]).strip(), r


def _superscript_lines(page):
    """Bbox baris yang bermula dengan superskrip (cth nombor nota kaki "¹")."""
    out = set()
    for b in _blocks(page):
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            spans = [s for s in line["spans"] if s["text"].strip()]
            if spans and spans[0]["flags"] & 1:
                r = fitz.Rect(spans[0]["bbox"])
                for s in spans[1:]:
                    r |= fitz.Rect(s["bbox"])
                out.add(tuple(round(v, 2) for v in r))
    return out


def _stamp_style_lines(page):
    """Bbox baris yang SEMUA tulisannya Courier biru (gaya cop eFILING)."""
    out = set()
    for b in _blocks(page):
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            spans = [s for s in line["spans"] if s["text"].strip()]
            if spans and all(s["color"] == STAMP_BLUE and "courier" in s["font"].lower() for s in spans):
                r = fitz.Rect(spans[0]["bbox"])
                for s in spans[1:]:
                    r |= fitz.Rect(s["bbox"])
                out.add(tuple(round(v, 2) for v in r))
    return out


def _image_rects(page):
    c = _cache(page)
    if "images" not in c:
        out = []
        for img in page.get_images(full=True):
            for r in page.get_image_rects(img[0]):
                out.append((img[0], r))
        c["images"] = out
    return list(c["images"])


def _gray_image(page, xref, img_rect):
    """Gambar scan sebagai array kelabu + fungsi tukar koordinat point <-> piksel."""
    pix = fitz.Pixmap(page.parent, xref)
    if pix.colorspace is None or pix.n - pix.alpha != 1:
        pix = fitz.Pixmap(fitz.csGRAY, pix)
    if pix.alpha:
        pix = fitz.Pixmap(pix, 0)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.stride)[:, : pix.w]
    sx, sy = pix.w / img_rect.width, pix.h / img_rect.height
    to_px = lambda x, y: (int((x - img_rect.x0) * sx), int((y - img_rect.y0) * sy))
    to_pt = lambda px, py: (img_rect.x0 + px / sx, img_rect.y0 + py / sy)
    return a, sx, sy, to_px, to_pt


def _ink_components(ink, sx, sy, to_pt, kx_pt=3.0, ky_pt=1.5):
    """Kumpulan dakwat (huruf berdekatan digabung) dalam koordinat point."""
    kx, ky = max(int(kx_pt * sx), 1), max(int(ky_pt * sy), 1)
    n, _, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(ink, np.ones((ky, kx), np.uint8)))
    out = []
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        x0, y0 = to_pt(x + kx / 2, y + ky / 2)
        x1, y1 = to_pt(x + cw - kx / 2, y + ch - ky / 2)
        r = fitz.Rect(x0, y0, x1, y1)
        if r.width < 2.5 and r.height < 2.5:
            continue  # bintik habuk
        out.append(r)
    return out


def _find_header_rule(a, h, w, sx, sy, to_px, to_pt):
    """
    Cari garisan header dalam imbasan: jalur dakwat PANJANG & NIPIS (purata tebal <= 3pt)
    di 15% atas muka surat. Imbasan buku selalunya senget / melengkung beberapa point,
    jadi garisan dicari sebagai kepingan dakwat bersambung (bukan baris piksel lurus),
    kemudian kepingan yang sebaris dicantum. Baris teks tidak lulus kerana hurufnya
    gumpalan pendek yang berasingan.
    """
    _, y_lo = to_px(0, 8)            # abaikan bayang tepi atas imbasan
    _, y_hi = to_px(0, h * 0.15)
    ink = (a[y_lo:y_hi] < 170).astype(np.uint8)
    if ink.size == 0:
        return None
    n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    pieces = []
    for i in range(1, n):
        x, y, cw, ch, area = st[i]
        if cw < 25 * sx:
            continue                  # terlalu pendek (huruf / perkataan)
        if area / cw > 3 * sy:
            continue                  # terlalu tebal -> bukan garisan
        if ch > 12 * sy:
            continue                  # terlalu tinggi
        r = fitz.Rect(*to_pt(x, y + y_lo), *to_pt(x + cw, y + y_lo + ch))
        pieces.append(r)
    if not pieces:
        return None
    # cantum kepingan sebaris (pusat menegak dalam 8pt)
    pieces.sort(key=lambda r: r.x0)
    best = None
    for p in pieces:
        group = fitz.Rect(p)
        total = p.width
        for q in pieces:
            if q is not p and abs((q.y0 + q.y1) / 2 - (p.y0 + p.y1) / 2) <= 8:
                group |= q
                total += q.width
        if total >= w * 0.6 and (best is None or group.width > best.width):
            best = group
    return best


def _scan_journal_marks(page, xref, img_rect):
    """
    Jurnal syariah hasil scan (cth. Jurnal Hukum / SLRHU):
      - header di atas garisan mendatar (nama pihak, "JH 58 BHG. 1", "1446-1447H") + garisan itu
      - huruf margin a, b, c ... di luar ruang teks (kiri atau kanan)
    Garisan header juga menandakan lebar ruang teks penghakiman.
    """
    if cv2 is None:
        return []
    h, w = page.rect.height, page.rect.width
    a, sx, sy, to_px, to_pt = _gray_image(page, xref, img_rect)
    ink = (a < 140).astype(np.uint8)

    rule = _find_header_rule(a, h, w, sx, sy, to_px, to_pt)
    if rule is None:
        return []
    col0, col1 = rule.x0, rule.x1

    comps = _ink_components(ink, sx, sy, to_pt)
    out = []

    # 2. Header: semua dakwat di atas garisan, dalam lebar ruang teks
    header = [c for c in comps if c.y1 <= rule.y1 + 1 and c.y0 >= rule.y0 - 55
              and c.x0 >= col0 - 5 and c.x1 <= col1 + 5]
    if len([c for c in header if c.y1 < rule.y0 - 1]) >= 2:  # sekurang-kurangnya 2 baris teks atas garisan
        box = fitz.Rect(rule)
        for c in header:
            box |= c
        out.append((box, "Journal header"))

    # 3. Huruf margin: kecil, di luar ruang teks, antara header & bahagian bawah
    left, right = [], []
    for c in comps:
        if not (rule.y1 + 5 < c.y0 and c.y1 < h * 0.95 and c.width <= 25 and c.height <= 16
                and max(c.width, c.height) >= 4):
            continue
        cx = (c.x0 + c.x1) / 2
        if c.x1 <= col0 + 1 and cx < col0 - 2:
            left.append(c)
        elif c.x0 >= col1 - 1 and cx > col1 + 2:
            right.append(c)
    for side, group in (("left", left), ("right", right)):
        if len(group) < 3:  # a, b, c ... sentiasa banyak; 1-2 gumpalan = habuk
            continue
        box = fitz.Rect(group[0])
        for c in group[1:]:
            box |= c
        box = fitz.Rect(box.x0 - 1.5, box.y0 - 1.5, box.x1 + 1.5, box.y1 + 1.5)
        if side == "left":
            box.x1 = min(box.x1, col0 - 0.5)   # jangan masuk ruang teks
        else:
            box.x0 = max(box.x0, col1 + 0.5)
        out.append((box, "Margin letters"))
    return out


def _scan_page_number(page, xref, img_rect, avoid):
    """
    PDF hasil scan: nombor muka surat ialah sebahagian gambar. Cari 'gumpalan dakwat'
    kecil yang paling bawah dalam zon bawah, terasing daripada dakwat lain.
    avoid: kotak cop yang sudah dikesan (diabaikan).
    """
    if cv2 is None:
        return None
    h, w = page.rect.height, page.rect.width
    a, sx, sy, to_px, to_pt = _gray_image(page, xref, img_rect)

    zx0, zy0 = to_px(w * 0.03, h * (1 - BOTTOM_ZONE))  # abaikan 3% tepi (bayang imbasan)
    zx1, zy1 = to_px(w * 0.97, h * 0.985)
    zx0, zy0 = max(zx0, 0), max(zy0, 0)
    zone = (a[zy0:zy1, zx0:zx1] < 140).astype(np.uint8)
    for r in avoid:  # kawasan cop yang sudah dikesan -> kosongkan
        x0, y0 = to_px(r.x0, r.y0)
        x1, y1 = to_px(r.x1, r.y1)
        zone[max(y0 - zy0, 0):max(y1 - zy0, 0), max(x0 - zx0, 0):max(x1 - zx0, 0)] = 0
    # gabung digit yang berdekatan (cth "1" + "9") jadi satu kumpulan
    kx, ky = max(int(4 * sx), 1), max(int(2 * sy), 1)
    grouped = cv2.dilate(zone, np.ones((ky, kx), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(grouped)
    comps = []
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        if area < 4:
            continue  # bintik habuk
        x0, y0 = to_pt(zx0 + x, zy0 + y)
        x1, y1 = to_pt(zx0 + x + cw, zy0 + y + ch)
        r = fitz.Rect(x0, y0, x1, y1)
        # buang lebihan dilate supaya kotak ikut saiz dakwat sebenar
        r = fitz.Rect(r.x0 + kx / 2 / sx, r.y0 + ky / 2 / sy, r.x1 - kx / 2 / sx, r.y1 - ky / 2 / sy)
        if r.width < 3 and r.height < 3:
            continue  # bintik habuk imbasan, bukan teks
        comps.append(r)
    if not comps:
        return None
    lowest = max(comps, key=lambda r: r.y1)
    others = [c for c in comps if c is not lowest]
    if not (4 <= lowest.height <= 16 and lowest.width <= 40):
        return None  # bukan saiz nombor muka surat
    if lowest.y0 <= h * (1 - BOTTOM_ZONE) + 1:
        return None  # terpotong oleh sempadan zon -> mungkin teks penghakiman
    # nombor muka surat berada di tengah (sampel: paling jauh 5% dari tengah). Perkataan
    # terakhir judgment (cth "sahaja." di hujung kiri baris akhir) bukan nombor muka.
    if abs((lowest.x0 + lowest.x1) / 2 - w / 2) > w * 0.12:
        return None
    # mesti terasing: tiada dakwat lain sebaris atau dalam 6pt di atasnya
    for c in others:
        if c.y1 > lowest.y0 - 6:
            return None
    return lowest


def detect(page, remove_page_number=True):
    """Pulangkan senarai dict {rect:[x0,y0,x1,y1], label:str} untuk satu muka surat."""
    h, w = page.rect.height, page.rect.width
    found = []
    footer_rects = []
    clj_header = []   # baris header laporan (citation / nama siri)
    unlabelled = []   # baris lain di zon atas (mungkin nama kes dalam header)
    page_no_found = False
    stamp_style = _stamp_style_lines(page)
    all_lines = list(_lines(page))
    low_numbers = []  # baris nombor sahaja di bahagian bawah, tetapi di atas zon bawah
    superscript = _superscript_lines(page)

    def alone_on_row(r):
        """Nombor muka surat bersendirian di barisnya dan bukan superskrip. Baris judgment
        yang dijajar rata (cth "bawah  HDA  1966  dan  HDR  1989.") pecah jadi beberapa
        'baris' sebaris - nombor "1966" di situ BUKAN nombor muka surat. Nombor nota kaki
        ("¹ Page 11 of ...") sebaris dengan teksnya / superskrip - juga bukan."""
        if tuple(round(v, 2) for v in r) in superscript:
            return False
        return not any(lr != r and min(lr.y1, r.y1) - max(lr.y0, r.y0) > 0.3 * min(lr.height, r.height)
                       for _, lr in all_lines)

    for t, r in all_lines:
        in_top = r.y1 <= h * TOP_ZONE
        in_clj = r.y1 <= h * CLJ_ZONE
        in_bottom = r.y0 >= h * (1 - BOTTOM_ZONE)
        label = None
        if in_top and (CASE_NO_RE.match(t) or KAND_RE.match(t) or DATETIME_RE.match(t)
                       or tuple(round(v, 2) for v in r) in stamp_style):
            label = "Case stamp"
        elif in_clj and (CITATION_RE.match(t) or CLJ_SERIES_RE.match(t)):
            label = "Report header"
            clj_header.append(r)
        elif in_bottom and SERIAL_RE.match(t):
            label = "S/N"
            footer_rects.append(r)
        elif in_bottom and NOTE_RE.match(t):
            label = "eFILING note"
            footer_rects.append(r)
        elif remove_page_number and in_bottom and PAGE_NO_RE.match(t) and alone_on_row(r):
            label = "Page number"
            page_no_found = True
        elif PAGE_NO_RE.match(t) and r.y0 >= h * 0.78 and alone_on_row(r):
            low_numbers.append(r)
        if label:
            found.append({"rect": r, "label": label})
        elif in_clj:
            unlabelled.append((t, r))

    # Nombor muka surat yang lebih tinggi sedikit (cth muka 1 eFILING pada 86%): baris
    # nombor sahaja, di tengah, dan PALING BAWAH - tiada teks lain di bawahnya kecuali
    # footer eFILING (S/N, Note).
    if remove_page_number and not page_no_found:
        footer = [f["rect"] for f in found if f["label"] in ("S/N", "eFILING note")]
        for r in sorted(low_numbers, key=lambda r: -r.y0):
            centred = abs((r.x0 + r.x1) / 2 - w / 2) <= w * 0.12
            below = [lr for _, lr in all_lines if lr.y0 > r.y1 - 1 and lr != r
                     and not any(lr.intersects(fr) for fr in footer)]
            if centred and not below:
                found.append({"rect": r, "label": "Page number"})
                page_no_found = True
                break

    # Header gaya MELRU / MLRHU / SLRAU: nama kes (2 baris) & "pg N" sebaris dengan citation.
    # Hanya baris berhuruf kecil (font header) di dalam jalur header yang diambil.
    if clj_header:
        band_y0 = min(c.y0 for c in clj_header) - 14
        band_y1 = max(c.y1 for c in clj_header) + 2
        for t, r in unlabelled:
            if band_y0 <= r.y0 and r.y1 <= band_y1 and (r.height <= 12 or PG_RE.match(t)):
                found.append({"rect": r, "label": "Report header"})
                clj_header.append(r)

    images = _image_rects(page)
    big_images = [(x, r) for x, r in images if r.width * r.height > 0.6 * w * h]

    for xref, r in images:
        # Logo CLJ: imej kecil di atas, di atas teks header CLJ
        if clj_header and r.y1 <= min(c.y0 for c in clj_header) + 2 and r.width < 200 and r.y1 <= h * CLJ_ZONE:
            found.append({"rect": r, "label": "Report logo"})
        # Logo pudar MELRU / MLRHU / SLRAU: imej kecil di tengah bahagian bawah muka surat
        elif (clj_header and r.width <= 60 and r.height <= 60 and r.y0 >= h * 0.75
              and abs((r.x0 + r.x1) / 2 - w / 2) < w * 0.1):
            found.append({"rect": r, "label": "Report logo"})
        # QR code eFILING: imej kecil segi empat di zon bawah, sebaris dengan S/N
        elif r.y0 >= h * (1 - BOTTOM_ZONE) - 20:
            square = 0.8 < (r.width / max(r.height, 1)) < 1.25
            near_sn = any(abs(fr.y0 - r.y0) < 60 for fr in footer_rects)
            if square and r.width < 120 and (near_sn or not footer_rects):
                found.append({"rect": r, "label": "QR code"})

    # Garisan mendatar bawah header (CLJ: 1 garisan, MELRU: 2 garisan)
    if clj_header:
        hb = max(c.y1 for c in clj_header)
        for d in page.get_drawings():
            dr = d["rect"]
            if dr.height <= 3 and dr.width > w * 0.4 and hb - 2 <= dr.y0 <= hb + 12:
                lw = (d.get("width") or 1) / 2 + 0.5
                found.append({"rect": fitz.Rect(dr.x0 - lw, dr.y0 - lw, dr.x1 + lw, dr.y1 + lw),
                              "label": "Header line"})

    # Tanda potong (crop marks) di 4 penjuru: garisan pendek & nipis, jauh dari teks
    for d in page.get_drawings():
        lw = (d.get("width") or 1) / 2 + 0.5
        for it in d["items"]:
            if it[0] != "l":
                continue
            p1, p2 = it[1], it[2]
            r = fitz.Rect(min(p1.x, p2.x), min(p1.y, p2.y), max(p1.x, p2.x), max(p1.y, p2.y))
            if (min(r.width, r.height) <= 1.5 and 5 <= max(r.width, r.height) <= 30
                    and (r.x1 <= CORNER or r.x0 >= w - CORNER)
                    and (r.y1 <= CORNER or r.y0 >= h - CORNER)):
                found.append({"rect": fitz.Rect(r.x0 - lw, r.y0 - lw, r.x1 + lw, r.y1 + lw),
                              "label": "Crop marks"})

    # PDF hasil scan jurnal syariah: header atas garisan & huruf margin a–h dalam gambar
    if big_images:
        xref, ir = big_images[0]
        try:
            marks = _scan_journal_marks(page, xref, ir)
        except Exception:
            marks = []
        for r, label in marks:
            found.append({"rect": r, "label": label})

    # PDF hasil scan: nombor muka surat dalam gambar
    if remove_page_number and not page_no_found and big_images:
        xref, ir = big_images[0]
        try:
            pn = _scan_page_number(page, xref, ir, [f["rect"] for f in found])
        except Exception:
            pn = None
        if pn:
            found.append({"rect": pn, "label": "Page number (scan)"})

    out = []
    for f in found:
        r = f["rect"]
        pad = 2.0 if "scan" in f["label"] else PAD
        out.append({"rect": [r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad], "label": f["label"]})
    return out


def _norm_line(t):
    """Teks baris untuk banding antara muka: nombor -> '#', ruang & huruf besar disamakan."""
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", t)).strip().lower()


def _covered(r, boxes, pad=0.5):
    return any((fitz.Rect(b["rect"]) + (-pad, -pad, pad, pad)).contains(r) for b in boxes)


def _add(boxes, r, label, pad=PAD):
    boxes.append({"rect": [r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad], "label": label})


def _repeated_marks(doc, found):
    """
    Header / footer apa-apa format: sesuatu yang BERULANG di tempat yang sama pada
    kebanyakan muka surat di bahagian paling atas / bawah ialah header / footer, bukan
    judgment. Ditambah ke `found` (list ikut muka) jika belum ditanda.
      - baris teks (nombor diabaikan, cth "[2026] MLRHU 2664 ... pg 7"), min 3 huruf
        supaya nombor perenggan "[2]" tidak terkena
      - gambar kecil yang sama (logo / QR)
      - garisan mendatar panjang tepat di bawah header berulang
    """
    n = len(doc)
    if n < 2:
        return
    need = max(2, math.ceil(0.5 * n))
    lines, images = {}, {}
    for i, page in enumerate(doc):
        w, h = page.rect.width, page.rect.height
        sup = _superscript_lines(page)
        for t, r in _lines(page):
            top, bottom = r.y1 <= h * CLJ_ZONE, r.y0 >= h * (1 - BOTTOM_ZONE)
            k = _norm_line(t)
            if not (top or bottom) or sum(c.isalpha() for c in k) < 3:
                continue
            # header = baris pendek; ayat judgment ("[12] The appellant ...", "5. Saya ...",
            # "(a) ...") tidak sekali-kali dikira header walaupun berulang
            if top and (len(k) > 80 or PARA_START_RE.match(t.strip())):
                continue
            # nota kaki di bawah ("1 Page 11 of Common Bundle ...") ialah judgment - simpan
            if bottom and (FOOTNOTE_RE.match(t.strip()) or tuple(round(v, 2) for v in r) in sup):
                continue
            lines.setdefault((k, top), []).append((i, r))
        for xref, r in _image_rects(page):
            if r.width * r.height < 0.05 * w * h and (r.y1 <= h * 0.25 or r.y0 >= h * 0.75):
                images.setdefault((xref, round(r.x0 / 4), round(r.y0 / 4)), []).append((i, r))

    header_band = {}  # muka -> (atas, bawah) header berulang (untuk garisan)
    for (k, top), occ in lines.items():
        if len({i for i, _ in occ}) < need:
            continue
        mid = statistics.median(r.y0 for _, r in occ)
        same_place = [(i, r) for i, r in occ if abs(r.y0 - mid) <= 6]   # tempat tetap
        if len({i for i, _ in same_place}) < need:
            continue
        for i, r in same_place:
            if top:
                y0, y1 = header_band.get(i, (r.y0, r.y1))
                header_band[i] = (min(y0, r.y0), max(y1, r.y1))
            if not _covered(r, found[i]):
                _add(found[i], r, "Running header" if top else "Running footer")
    for occ in images.values():
        if len({i for i, _ in occ}) >= need:
            for i, r in occ:
                if not _covered(r, found[i]):
                    _add(found[i], r, "Report logo")
    for i, (ht, hb) in header_band.items():
        page = doc[i]
        for d in page.get_drawings():
            dr = d["rect"]
            if dr.height <= 3 and dr.width > page.rect.width * 0.4 and ht - 2 <= dr.y0 <= hb + 12:
                lw = (d.get("width") or 1) / 2 + 0.5
                r = fitz.Rect(dr.x0 - lw, dr.y0 - lw, dr.x1 + lw, dr.y1 + lw)
                if not _covered(r, found[i]):
                    _add(found[i], r, "Header line", pad=0)


def detect_document(doc, remove_page_number=True):
    _clear_cache(doc)
    try:
        found = []
        for p in doc:
            found.append(detect(p, remove_page_number))
            _free_store(p)
        _repeated_marks(doc, found)
    finally:
        _clear_cache(doc)  # bebaskan memori
        _free_store()
    return found


def _nan_quantile_rows(x, q):
    """Persentil q (0-1) setiap baris x (2D), abaikan NaN - versi pantas (isih sekali gus)."""
    srt = np.sort(x, axis=1)                       # NaN diisih ke hujung
    n = np.sum(~np.isnan(x), axis=1)
    idx = np.clip(np.rint(q * (n - 1)).astype(np.int64), 0, x.shape[1] - 1)
    out = np.take_along_axis(srt, idx[:, None], axis=1)[:, 0]
    out[n == 0] = np.nan
    return out


def _sliding_median(v, win):
    """Median bergerak (abaikan NaN) - licinkan nilai tepi supaya dakwat tak buat jalur."""
    if len(v) == 0:
        return v
    half = max(win // 2, 1)
    pad = np.concatenate([np.full(half, np.nan, np.float32), v.astype(np.float32), np.full(half, np.nan, np.float32)])
    return _nan_quantile_rows(np.lib.stride_tricks.sliding_window_view(pad, 2 * half + 1), 0.5)


def _edge_values(a, mask, sl_rows, sl_cols, axis):
    """Warna kertas di satu jalur tepi: persentil ke-65 (kertas, bukan dakwat), NaN jika tiada."""
    blk = a[sl_rows, sl_cols].astype(np.float32)
    if blk.size == 0:
        return None
    blk = np.where(mask[sl_rows, sl_cols], np.nan, blk)
    v = _nan_quantile_rows(blk if axis == 1 else blk.T, 0.65)
    return v if np.isfinite(v).any() else None


def _fill_background(a, boxes_px, paper):
    """
    Isi setiap kotak (piksel) dengan warna kertas di sekelilingnya, ikut gradien (bayang
    jilid / kertas kekuningan), bukan putih tulen. Keempat-empat tepi kotak disampel dan
    diinterpolasi (Coons patch) supaya tiada sempadan kotak yang kelihatan.
    a: (h, w, n) uint8 - diubah terus.
    """
    h, w, nch = a.shape
    mask = np.zeros((h, w), bool)
    for x0, y0, x1, y1 in boxes_px:
        mask[y0:y1, x0:x1] = True
    rng = np.random.default_rng(0)
    win = 41
    for x0, y0, x1, y1 in boxes_px:
        bw, bh = x1 - x0, y1 - y0
        m = max(4, min(10, min(bw, bh) // 3 + 4))  # tebal jalur sampel
        rows, cols = slice(y0, y1), slice(x0, x1)
        for c in range(nch):
            ch = a[:, :, c]
            side = {
                "T": _edge_values(ch, mask, slice(max(y0 - m, 0), y0), cols, 0) if y0 > 0 else None,
                "B": _edge_values(ch, mask, slice(y1, min(y1 + m, h)), cols, 0) if y1 < h else None,
                "L": _edge_values(ch, mask, rows, slice(max(x0 - m, 0), x0), 1) if x0 > 0 else None,
                "R": _edge_values(ch, mask, rows, slice(x1, min(x1 + m, w)), 1) if x1 < w else None,
            }
            for k, v in side.items():
                if v is not None:
                    v = _sliding_median(v, win)
                    if not np.isfinite(v).any():
                        v = None
                    else:
                        idx = np.arange(len(v))
                        ok = np.isfinite(v)
                        v = np.interp(idx, idx[ok], v[ok]).astype(np.float32)
                side[k] = v
            T, B, L, R = side["T"], side["B"], side["L"], side["R"]
            if all(v is None for v in side.values()):
                T = B = np.full(bw, paper[c], np.float32)
                L = R = np.full(bh, paper[c], np.float32)
            # sisi yang tiada data (tepi gambar / kotak lain): ambil dari sisi bertentangan,
            # atau garis lurus antara hujung sisi bersebelahan
            def _lin(p, q, n):
                return np.linspace(p, q, n, dtype=np.float32)
            if T is None and B is None:
                T = _lin(L[0], R[0], bw); B = _lin(L[-1], R[-1], bw)
            if L is None and R is None:
                L = _lin(T[0], B[0], bh); R = _lin(T[-1], B[-1], bh)
            T = B.copy() if T is None else T
            B = T.copy() if B is None else B
            L = R.copy() if L is None else L
            R = L.copy() if R is None else R
            c00, c10 = (T[0] + L[0]) / 2, (T[-1] + R[0]) / 2
            c01, c11 = (B[0] + L[-1]) / 2, (B[-1] + R[-1]) / 2
            u = ((np.arange(bw, dtype=np.float32) + 0.5) / bw)[None, :]
            v = ((np.arange(bh, dtype=np.float32) + 0.5) / bh)[:, None]
            fill = ((1 - v) * T[None, :] + v * B[None, :] + (1 - u) * L[:, None] + u * R[:, None]
                    - ((1 - u) * (1 - v) * c00 + u * (1 - v) * c10 + (1 - u) * v * c01 + u * v * c11))
            # bintik ikut tekstur kertas di sekeliling (bukan dakwat)
            ys, xs = slice(max(y0 - m, 0), min(y1 + m, h)), slice(max(x0 - m, 0), min(x1 + m, w))
            ring = ch[ys, xs][~mask[ys, xs]].astype(np.float32)
            sd = 1.0
            if ring.size > 20:
                med = np.median(ring)
                paper_px = ring[np.abs(ring - med) < 12]
                if paper_px.size > 20:
                    sd = float(np.clip(paper_px.std(), 0.6, 4.0))
            fill = fill + rng.normal(0, sd, fill.shape)
            ch[y0:y1, x0:x1] = np.clip(np.rint(fill), 0, 255).astype(np.uint8)


def _scan_fills(page, boxes, uses):
    """
    Untuk muka surat hasil imbasan (gambar kelabu/warna 8-bit memenuhi muka): sediakan
    gambar baharu yang kawasan kotaknya diisi warna kertas sekeliling. Pulang None jika tak sesuai
    (cth. imbasan hitam-putih 1-bit - di situ putih memang betul).
    """
    if cv2 is None or page.rotation:
        return None
    doc = page.parent
    w, h = page.rect.width, page.rect.height
    for xref, r in _image_rects(page):
        if r.width * r.height <= 0.6 * w * h:
            continue
        try:
            if doc.xref_get_key(xref, "BitsPerComponent")[1] != "8":
                return None
            if uses.get(xref, 0) != 1:
                return None  # gambar sama dikongsi beberapa muka
            rects = page.get_image_rects(xref, transform=True)
            if len(rects) != 1:
                return None
            mtx = rects[0][1]
            if abs(mtx.b) > 1e-6 or abs(mtx.c) > 1e-6 or mtx.a <= 0 or mtx.d <= 0:
                return None  # gambar diputar / diterbalikkan
            pix = fitz.Pixmap(doc, xref)
            if pix.alpha or pix.n not in (1, 3):
                return None
            a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.stride)[:, : pix.w * pix.n]
            a = a.reshape(pix.h, pix.w, pix.n).copy()
        except Exception:
            return None
        sx, sy = pix.w / r.width, pix.h / r.height
        boxes_px = []
        for b in boxes:
            q = fitz.Rect(b) & r
            if q.is_empty:
                continue
            x0, y0 = int((q.x0 - r.x0) * sx), int((q.y0 - r.y0) * sy)
            x1, y1 = int(math.ceil((q.x1 - r.x0) * sx)), int(math.ceil((q.y1 - r.y0) * sy))
            x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, pix.w), min(y1, pix.h)
            if x1 > x0 and y1 > y0:
                boxes_px.append((x0, y0, x1, y1))
        if not boxes_px:
            return None
        paper = [float(np.percentile(a[:, :, c], 90)) for c in range(pix.n)]
        _fill_background(a, boxes_px, paper)
        jpeg = doc.xref_get_key(xref, "Filter")[1] == "/DCTDecode"
        if jpeg:
            img = a[:, :, 0] if pix.n == 1 else cv2.cvtColor(a, cv2.COLOR_RGB2BGR)
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if not ok:
                return None
            data = buf.tobytes()
        else:
            data = a.tobytes()  # piksel mentah, dimampatkan (Flate) semasa ditulis
        return data, pix.w, pix.h, pix.n, jpeg
    return None


def apply_boxes(doc, boxes_per_page):
    """Buang kandungan di dalam kotak. boxes_per_page: list (ikut muka) of list of [x0,y0,x1,y1]."""
    uses = {}
    for page in doc:
        for im in page.get_images(full=True):
            uses[im[0]] = uses.get(im[0], 0) + 1
    _clear_cache(doc)
    for page, boxes in zip(doc, boxes_per_page):
        if not boxes:
            continue
        scan_img = _scan_fills(page, boxes, uses)
        for b in boxes:
            page.add_redact_annot(fitz.Rect(b), fill=False if scan_img else (1, 1, 1))
        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_PIXELS,          # imej lain yang tersentuh hanya dipadam bahagian dalam kotak
            graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,  # garisan/jadual luar kotak tak terusik
        )
        _clear_cache(doc)
        _free_store(page)
        if scan_img:
            # gantikan gambar imbasan dengan versi yang kawasan kotaknya sewarna kertas
            data, iw, ih, nch, jpeg = scan_img
            for im in page.get_images(full=True):
                if im[2] == iw and im[3] == ih:
                    x = im[0]
                    doc.update_stream(x, data, compress=not jpeg)
                    if jpeg:
                        doc.xref_set_key(x, "Filter", "/DCTDecode")
                    doc.xref_set_key(x, "DecodeParms", "null")
                    doc.xref_set_key(x, "Width", str(iw))
                    doc.xref_set_key(x, "Height", str(ih))
                    doc.xref_set_key(x, "BitsPerComponent", "8")
                    doc.xref_set_key(x, "ColorSpace", "/DeviceGray" if nch == 1 else "/DeviceRGB")
                    break
            page._image_info = None
    return doc


_OCR_FONT = None


def add_ocr_layer(doc, ocr, boxes_per_page=None):
    """
    OCR (macam Nitro "Make searchable"): tambah lapisan teks HALIMUNAN di atas gambar imbasan
    supaya teks boleh dicari / disalin. Rupa halaman tidak berubah langsung.

    ocr: {indeks_muka: [ {"top": y, "base": y, "w": [[teks, x0, y0, x1, y1], ...]}, ... ]}
         koordinat dalam point, sama seperti kotak (muka seperti yang dilihat).
    Perkataan yang berada dalam kotak buang tidak dimasukkan (ia sudah dibuang).
    Pulangkan bilangan perkataan yang dimasukkan.
    """
    global _OCR_FONT
    if _OCR_FONT is None:
        _OCR_FONT = fitz.Font("helv")
    font = _OCR_FONT
    total = 0
    for key, lines in (ocr or {}).items():
        try:
            i = int(key)
        except (TypeError, ValueError):
            continue
        if not 0 <= i < len(doc) or not isinstance(lines, list):
            continue
        page = doc[i]
        rects = [fitz.Rect(b) for b in (boxes_per_page[i] if boxes_per_page and i < len(boxes_per_page) else [])]
        # muka seperti dilihat -> ruang PDF (termasuk muka yang diputar)
        to_pdf = ~(page.transformation_matrix * page.rotation_matrix)
        ops = []
        for ln in lines[:2000]:
            try:
                top, base = float(ln["top"]), float(ln["base"])
                words = ln["w"][:500]
            except (KeyError, TypeError, ValueError):
                continue
            fs = max(2.0, (base - top) / 0.72)            # tinggi huruf besar ~0.72 em
            for w in words:
                try:
                    t = str(w[0]).strip()
                    x0, y0, x1, y1 = (float(v) for v in w[1:5])
                except (TypeError, ValueError, IndexError):
                    continue
                if not t or x1 - x0 < 0.5:
                    continue
                r = fitz.Rect(x0, y0, x1, y1)
                if any(abs(r & b) > 0.3 * max(abs(r), 1e-6) for b in rects):
                    continue                              # dalam kotak buang
                raw = t.encode("cp1252", "replace")
                tl = font.text_length(raw.decode("cp1252"), 1)
                if tl <= 0:
                    continue
                m = fitz.Matrix((x1 - x0) / tl, 0, 0, -fs, x0, base) * to_pdf
                ops.append("%.4f %.4f %.4f %.4f %.2f %.2f Tm <%s> Tj" % (*m, raw.hex()))
        if not ops:
            continue
        fx = page.insert_font(fontname="helv")
        doc.xref_set_key(fx, "Encoding", "/WinAnsiEncoding")
        page.wrap_contents()                              # elak CTM kandungan asal terbawa
        stream = "q BT 3 Tr /helv 1 Tf\n" + "\n".join(ops) + "\nET Q"   # 3 Tr = halimunan
        fitz.TOOLS._insert_contents(page, stream.encode("latin-1"), 1)
        total += len(ops)
    return total


def _words(page):
    return [(w[4], fitz.Rect(w[:4])) for w in page.get_text("words")]


def check_lost_words(before_doc, after_doc, boxes_per_page):
    """
    Bandingkan teks sebelum & selepas. Pulangkan senarai amaran untuk perkataan yang
    hilang tetapi kebanyakannya BERADA DI LUAR kotak (maksudnya ikut terbuang tanpa sengaja).
    """
    warnings = []
    for i, (pb, pa, boxes) in enumerate(zip(before_doc, after_doc, boxes_per_page)):
        rects = [fitz.Rect(b) for b in boxes]
        after = {}
        for t, r in _words(pa):
            after.setdefault(t, []).append(r)
        lost = []
        for t, r in _words(pb):
            # masih ada? (perkataan sama, kedudukan beza < 1pt)
            if any(abs(r.x0 - q.x0) < 1 and abs(r.y0 - q.y0) < 1 for q in after.get(t, ())):
                continue
            inside = sum(abs(r & b) for b in rects)
            if inside < 0.5 * max(abs(r), 1e-6):
                lost.append(t)
        _free_store(pb)
        if lost:
            warnings.append(f"Page {i + 1}: {len(lost)} word(s) also removed: {' '.join(lost[:10])}")
    return warnings


def check_scan_cuts(before_doc, boxes_per_page):
    """
    PDF hasil scan: tiada teks untuk dibanding, jadi semak gambar. Tulisan (gumpalan
    dakwat) yang SEBAHAGIAN di dalam kotak & sebahagian di luar bermakna kotak memotong
    kandungan -> amaran.
    """
    if cv2 is None:
        return []
    warnings = []
    for i, (page, boxes) in enumerate(zip(before_doc, boxes_per_page)):
        if not boxes:
            continue
        h, w = page.rect.height, page.rect.width
        big = [(x, r) for x, r in _image_rects(page) if r.width * r.height > 0.6 * w * h]
        if not big:
            continue
        a, sx, sy, to_px, to_pt = _gray_image(page, *big[0])
        ink = (a < 140).astype(np.uint8)
        n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        cut = 0
        for b in boxes:
            r = fitz.Rect(b)
            x0, y0 = to_px(r.x0, r.y0)
            x1, y1 = to_px(r.x1, r.y1)
            x0, y0 = max(x0, 0), max(y0, 0)
            x1, y1 = min(x1, a.shape[1]), min(y1, a.shape[0])
            if x1 <= x0 or y1 <= y0:
                continue
            ids, counts = np.unique(lab[y0:y1, x0:x1], return_counts=True)
            for k, c_in in zip(ids, counts):
                if k == 0:
                    continue
                cx, cy, cw, ch, area = st[k]
                if ch > h * 0.5 * sy or cw > w * 0.8 * sx:
                    continue  # bayang tepi / bingkai imbasan, bukan tulisan
                c_out = area - c_in
                if c_in >= 3 and c_out >= 3:  # sebahagian dalam, sebahagian luar kotak
                    cut += 1
        del a, ink, lab
        _free_store(page)
        if cut:
            warnings.append(f"Page {i + 1}: {cut} piece(s) of scanned writing cut at a box edge")
    return warnings


def clean_bytes(pdf_bytes, boxes_per_page=None, remove_page_number=True, return_warnings=False,
                ocr=None):
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    if boxes_per_page is None:
        boxes_per_page = [[b["rect"] for b in page] for page in detect_document(doc, remove_page_number)]
    apply_boxes(doc, boxes_per_page)
    if ocr:
        add_ocr_layer(doc, ocr, boxes_per_page)
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    _free_store()
    if not return_warnings:
        return data
    before = fitz.open(stream=pdf_bytes, filetype="pdf")
    after = fitz.open(stream=data, filetype="pdf")
    warnings = check_lost_words(before, after, boxes_per_page) + check_scan_cuts(before, boxes_per_page)
    before.close(); after.close()
    _free_store()
    return data, warnings


def clean_file(src, dst, remove_page_number=True):
    data, warnings = clean_bytes(Path(src).read_bytes(), remove_page_number=remove_page_number,
                                 return_warnings=True)
    Path(dst).write_bytes(data)
    return warnings


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    src = Path(argv[1])
    if src.is_dir():
        dst = Path(argv[2]) if len(argv) > 2 else src / "output"
        dst.mkdir(parents=True, exist_ok=True)
        jobs = [(f, dst / f.name) for f in sorted(src.glob("*.pdf"))]
    else:
        dst = Path(argv[2]) if len(argv) > 2 else src.parent / "output" / src.name
        if dst.is_dir():
            dst = dst / src.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        jobs = [(src, dst)]
    for s, d in jobs:
        if s.resolve() == d.resolve():
            print("SKIPPED", s.name, "- output is the same as the original file (original not overwritten)")
            continue
        warnings = clean_file(s, d)
        print("OK", s.name, "->", d)
        for w in warnings:
            print("   WARNING:", w)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
