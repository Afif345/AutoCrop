# PDF Case Stamp Auto-Crop

Automatically removes stamps / headers from court case PDFs:

- **Blue case stamp at the top** – `BA-A52NCvC-313-10/2025`, `Kand. 35`, `14/07/2026 11:36:54`.
  All court levels: High Court / Sessions (`BA-…`, `PB-…`), Court of Appeal (`J-05-72-02/2026`,
  `B-06B-26-08/2025`, `W-02(NCvC)(W)-1234-07/2024`) and Federal Court (`02(f)-20-04/2025(B)`).
  Any other line at the top written in the stamp's blue Courier type is removed too. The case
  number in the judgment's own title (e.g. "RAYUAN JENAYAH NO. B-06B-26-08/2025") is kept.
- **Verification footer** – QR code, `S/N ...`, `**Note : Serial number will be used ...`
- **CLJ / LNS header** – CLJ Law logo, `[2017] 5 LNS 14`, `Legal Network Series`, and the line below it
- **MELRU / MLRHU / SLRAU header** – `[2019] MELRU 2942`, the case name, `pg 1`, the double line
  below it, and the faded logo at the bottom centre of every page
- **Syariah journal scans** (e.g. SLRHU / Jurnal Hukum) – the header above the horizontal line
  (party names, `JH 58 BHG. 1`, `1446-1447H`) together with that line, and the margin line letters
  `a`–`h` (left on odd pages, right on even pages). Works even when the scan is slightly skewed.
- **Page number** at the bottom (e.g. `19`) – always removed, including in **scanned** PDFs and
  when it sits a little higher (e.g. page 1 of eFILING judgments). A number inside a judgment line
  (e.g. "bawah HDA 1966 dan HDR 1989.") is never taken as a page number.
- **Corner crop marks** (short lines in the four page corners of law-report PDFs).
- **Any other header / footer, whatever the format** – text, small logos/images and the line under
  the header that repeat in the same place at the very top / bottom of most pages (numbers may
  change, e.g. "pg 7", "Page 7 of 21"). Long sentences and lines starting with a paragraph number
  ("[12] The …", "5. Saya …") are never treated as a header.

All other content (text, judge's signature) is **kept** – including **footnotes** at the bottom of
the page (e.g. "¹ Page 11 & 19 of Common Bundle of Documents") and their separator line; a
footnote number is never taken as a page number.
Items are permanently removed from the PDF (redaction), not just covered with a white box,
so that text can no longer be copied or searched.
In **scanned** pages (grey / colour scans) the removed area is filled with the colour of the
paper around it – following the shadow near the book's spine – so no white strip shows.
Black-and-white (1-bit) scans are filled with white, which already matches.

After processing, the text before & after is compared automatically. If any judgment
words were also removed (e.g. a manual box touching a line of text), a **warning** is shown
(web app: pop-up; command line: `WARNING:` lines).

Output files keep **the same name as the original file** that was uploaded (no "_clean" added).

## Use it online (Render)
Open the app's Render link (e.g. `https://autocrop-xxxx.onrender.com`) in **Microsoft Edge or Google
Chrome**. If a password was set, enter it once. Nothing has to be installed.

On the free plan the server sleeps after 15 minutes without use; the first visit after that
takes about a minute to wake it up.

## Run it on your own computer
Requires Python 3.9+ ( https://www.python.org/downloads/ – tick "Add Python to PATH" ).
Windows: double-click `jalankan.bat` (installs what is needed and opens the app). Or:

    pip install -r requirements.txt
    python app.py

Open http://127.0.0.1:5000. While it runs, any change to the code restarts it automatically.

## How to use
Click **📂 Open PDF files** (the Windows Open window appears) or drag & drop PDF files into the page.
Up to 10 files; each opens in its own tab.
- **💾 Save** (or **Ctrl+S**) writes the result **straight into the original file** on your computer –
  same name, same folder, no download (like Nitro). **Save all** saves every file with changes.
  On a tab, ● = not saved yet, ✓ = saved. After saving, the page shows the saved file.
  The first time, the browser asks to allow saving into the file – click **Allow** / **Save changes**.
- Before each save, a copy of the original is kept **in this browser** (History → **⟲** downloads it;
  the latest 30 copies are kept).
- Save is refused (nothing is changed) if the file was changed by another program after you opened
  it, or if it is open in another program (close it in Nitro / Adobe first).
- Saving straight into the file needs **Edge or Chrome**. In other browsers (Firefox, Safari) the
  result is **downloaded** instead, with the same name.
- **Red** boxes = detected automatically. **Orange** boxes = drawn by you (drag on the page).
- Move / resize a box; ✕ removes it from **that page only**. A box you draw is on that page only.
- **⧉ Advanced Crop** (like Nitro): click a box, then click **Advanced Crop** at the top (or
  "Advanced Crop…" under the box). Choose the pages for that box – **All**, **Current page**,
  **First page**, **Last page** or **Pages** (e.g. `1-6, 8-` = every page except 7) – and
  **Even and odd / Odd only / Even only**. The box is then on exactly those pages (added where
  missing, removed where not chosen). Boxes on several pages are linked (dashed border): moving or
  resizing one moves them all; "Remove on all pages" removes the whole set; hold **Alt** while
  dragging to adjust one page only.
- **🔤 OCR** (like Nitro's OCR, next to Advanced Crop): recognises the text in scanned pages so
  the saved file can be **searched and copied**. Choose **Scanned pages** (default – pages with no
  text yet), **All**, **Current page** or **Pages**, and the language (English + Malay). OCR runs
  in the browser (Tesseract.js, downloaded once from a CDN), so the small server is not loaded.
  Pages done show an **OCR** tag; the text is written into the file as an invisible layer when
  you **Save** – the pages look exactly the same, and text inside the boxes is left out.
- Several files: click a file tab at the top to switch – edits in each file are kept.
  Any warnings are shown in a pop-up after saving.
- **History** (below the Open box): every file you opened – date & time, name, pages, number of
  boxes, status (Opened / Saved / Downloaded / Failed), with totals for all time and today.
  **Open** re-opens the file from its folder; **⬇** downloads a copy of the file as it is now;
  **⟲** downloads the copy kept before the last save. History is kept **in your browser only**
  (each person sees only their own files; up to 500 entries). "Clear history" empties the list and
  the backup copies; your PDF files are not affected.
- Privacy: the server only processes the file while you work on it and keeps it in memory, never on
  disk; it is forgotten after 3 hours (or when the server restarts).

## Publish on Render (auto-update when the code changes)
1. Put this folder in a GitHub repository (the case PDFs, `backup/` and `data/` are excluded by
   `.gitignore`).
2. On https://render.com: **New → Blueprint** → choose the repository. Render reads `render.yaml`.
3. Fill in `APP_PASSWORD` (the password users must enter; leave empty for no password) and
   `SOURCE_URL` (link to the GitHub repository, shown at the bottom of the page). Click **Apply**.
4. After that, every `git push` to the `main` branch makes Render build and publish the new version
   automatically (about 2–4 minutes).

PyMuPDF (used to edit the PDFs) is licensed under the AGPL: when the app is offered to other people
over the internet, its source code must be available to them (that is what `SOURCE_URL` is for),
unless a commercial PyMuPDF licence is bought from Artifex.

## Command line (process many files directly)

    python cropper.py case.pdf                    # -> output/case.pdf (same name)
    python cropper.py case_folder/ output_folder/ # every PDF in the folder

## Limitations
- eFILING stamps & law report headers are detected from the PDF text. For scanned PDFs, the page
  number and Syariah journal header / margin letters are detected from the image; other stamps
  that exist only inside the image need a manual box.
- For scanned PDFs the check looks for writing that is **cut at a box edge** (part inside, part
  outside a box) instead of comparing words.
- The detection patterns are at the top of `cropper.py` (`CASE_NO_RE`, `CITATION_RE`, `SERIAL_RE`, etc.) in case
  the stamp format changes.
