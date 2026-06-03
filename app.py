import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import re
import urllib.request
import json
import os

import qrcode
from PIL import Image, ImageTk


# ─── NBS IPS helpers ────────────────────────────────────────────────────────

def acc(s):
    s = s.strip()
    parts = s.split("-")
    if len(parts) == 3:
        bank, num, ctrl = parts
        return bank + num.zfill(13) + ctrl
    return s.replace("-", "")


def build_qr_string(f):
    parts = ["K:PR", "V:01", "C:1", f"R:{acc(f['racun'])}"]
    name = f["naziv"].strip()
    if f["adresa"].strip():
        name += "\r\n" + f["adresa"].strip()
    parts.append(f"N:{name}")
    iznos = re.sub(r'(?i)^rsd\s*', '', f["iznos"].strip()).strip()
    if ',' not in iznos and '.' not in iznos:
        iznos += ',00'
    parts.append(f"I:RSD{iznos}")
    if f["sifra"].strip():
        parts.append(f"SF:{f['sifra'].strip()}")
    if f["svrha"].strip():
        parts.append(f"S:{f['svrha'].strip()}")
    if f["poziv"].strip():
        parts.append(f"RO:{f['model'].strip()}{f['poziv'].strip()}")
    return "|".join(parts)


def validate_qr(qr_string):
    url = "https://nbs.rs/QRcode/api/qr/v1/validate"
    try:
        req = urllib.request.Request(url, data=qr_string.encode("utf-8"), method="POST")
        req.add_header("Content-Type", "text/plain; charset=utf-8")
        with urllib.request.urlopen(req, timeout=10) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
            code = parsed.get("s", {}).get("code", -1)
            errors = parsed.get("e", [])
            return code == 0, errors
    except Exception as ex:
        return None, [str(ex)]


def make_qr_image(qr_string):
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=4)
    qr.add_data(qr_string)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")


# ─── PDF parser ─────────────────────────────────────────────────────────────

def is_cyrillic(text):
    return sum(1 for c in text if 'Ѐ' <= c <= 'ӿ') > len(text) * 0.4


def clean_cyrillic_suffix(line):
    """Remove trailing Cyrillic label appended by pdfplumber column merge."""
    return re.sub(r'\s+[а-яА-ЯЀ-ӿ].*$', '', line).strip()


ACCOUNT_RE = re.compile(r'^\d{3}-\d{8,14}-\d{2}$')
CREDIT_REF_RE = re.compile(r'^(\d{2})\s+(\d{15,22})$')
AMOUNT_RE = re.compile(r'(\d{3})\s+RSD\s*=\s*([\d\.]+,\d{2})')


def parse_order_block(lines):
    """Parse one payment order from a block of PDF lines."""
    sifra, iznos = '', ''
    recip_name, recip_account, recip_addr, recip_city = '', '', '', ''
    purpose_lines = []
    model, credit_ref = '', ''

    for i, line in enumerate(lines):
        # Amount + payment code (embedded somewhere in a line)
        m = AMOUNT_RE.search(line)
        if m and not sifra:
            sifra = m.group(1)
            iznos = m.group(2).replace('.', '')  # remove thousands sep → 37653,28

        # Credit reference: "97 4891000000062883479"
        m = CREDIT_REF_RE.match(line)
        if m:
            model, credit_ref = m.group(1), m.group(2)

        # Purpose: lines that follow "сврха плаћања"
        if line == 'сврха плаћања':
            for j in range(i + 1, min(i + 6, len(lines))):
                nxt = lines[j]
                if is_cyrillic(nxt):
                    break
                if ACCOUNT_RE.match(nxt):
                    continue  # payer account slipped in, skip
                cleaned = clean_cyrillic_suffix(nxt)
                if cleaned and not CREDIT_REF_RE.match(cleaned):
                    purpose_lines.append(cleaned)

        # Recipient name: first non-Cyrillic line after "прималац"
        if line == 'прималац' and not recip_name:
            for j in range(i + 1, min(i + 8, len(lines))):
                nxt = lines[j]
                if is_cyrillic(nxt):
                    continue
                if ACCOUNT_RE.match(nxt):
                    continue
                recip_name = nxt.strip()
                break

        # Recipient account: first account line after "рачун примаоца"
        if line == 'рачун примаоца' and not recip_account:
            for j in range(i + 1, min(i + 8, len(lines))):
                nxt = lines[j].strip()
                if ACCOUNT_RE.match(nxt):
                    recip_account = nxt
                    # Address = next lines, clean Cyrillic suffix first then check
                    for k in range(j + 1, min(j + 5, len(lines))):
                        addr_line = clean_cyrillic_suffix(lines[k])
                        if not addr_line or ACCOUNT_RE.match(addr_line):
                            continue
                        if CREDIT_REF_RE.match(addr_line) or is_cyrillic(addr_line):
                            break
                        if not recip_addr:
                            recip_addr = addr_line
                        elif not recip_city:
                            recip_city = addr_line
                            break
                    break

    if not sifra:
        return None

    svrha = ' '.join(purpose_lines).strip()

    addr_parts = [p for p in [recip_addr, recip_city] if p]

    return {
        'naziv': recip_name,
        'adresa': ', '.join(addr_parts),
        'iznos': iznos,
        'sifra': sifra,
        'svrha': svrha,
        'racun': recip_account,
        'model': model,
        'poziv': credit_ref,
    }


def parse_efaktura(lines):
    """Parse a Serbian SEF eFaktura PDF (sistem e-faktura)."""
    naziv, adresa, racun, iznos, svrha, model, poziv = '', '', '', '', '', '', ''

    text = '\n'.join(lines)

    # Invoice number → svrha
    m = re.search(r'eFaktura pod brojem[:\s]*([^\s|]+)', text)
    if m:
        svrha = ('Faktura ' + m.group(1))[:35]

    # Model + reference number
    m = re.search(r'pozivom na\s*\(?(\d{2})\)?\s+([\d\-]+)', text)
    if m:
        model = m.group(1)
        poziv = m.group(2).replace('-', '')

    # Amount — iterate all matches, last one is the confirmed total
    for m in re.finditer(r'Iznos za pla[ćc]anje[:\s]+([\d\.]+,\d{2})', text):
        iznos = m.group(1).replace('.', '')

    # Prodavac name: line immediately after the "Prodavac" label
    for i, line in enumerate(lines):
        if line.strip() == 'Prodavac' and i + 1 < len(lines):
            naziv = lines[i + 1].strip()
            break

    # Adresa: address before pipe, account after pipe
    m = re.search(r'Adresa:\s*(.*?)\s*\|\s*(?:RS)?(\d{3}-\d+-\d{2}|\d{15,18})', text)
    if m:
        adresa = m.group(1).strip()
        racun = m.group(2)

    if not racun or not iznos:
        return None

    return {
        'naziv': naziv, 'adresa': adresa, 'iznos': iznos,
        'sifra': '221', 'svrha': svrha, 'racun': racun,
        'model': model, 'poziv': poziv,
    }


def parse_pdf(path):
    try:
        import pdfplumber
    except ImportError:
        return None, "pdfplumber nije instaliran.\nPokrenite: py -m pip install pdfplumber"

    orders = []
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                text = page.extract_text(x_tolerance=3, y_tolerance=3) or ''
                lines = [l.strip() for l in text.split('\n') if l.strip()]

                if any('eFaktura' in l for l in lines[:3]):
                    o = parse_efaktura(lines)
                    if o:
                        orders.append(o)
                    continue

                # Split into order blocks at "НАЛОГ ЗА ПРЕНОС"
                starts = [i for i, l in enumerate(lines) if l == 'НАЛОГ ЗА ПРЕНОС']
                if not starts:
                    o = parse_order_block(lines)
                    if o:
                        orders.append(o)
                    continue

                for idx, start in enumerate(starts):
                    end = starts[idx + 1] if idx + 1 < len(starts) else len(lines)
                    block = lines[start:end]
                    o = parse_order_block(block)
                    if o:
                        orders.append(o)
    except Exception as ex:
        return None, str(ex)

    return orders, None


# ─── GUI ────────────────────────────────────────────────────────────────────

class SelectOrderDialog(tk.Toplevel):
    def __init__(self, parent, orders):
        super().__init__(parent)
        self.title("Izaberi nalog")
        self.resizable(False, False)
        self.grab_set()
        self.result = None

        ttk.Label(self, text="Pronađeno više naloga. Izaberi koji da popuniš:").pack(padx=16, pady=(12, 6))

        for i, o in enumerate(orders):
            label = f"Nalog {i+1}:  {o['recip_label']}  —  {o['iznos']} RSD"
            ttk.Button(self, text=label, width=60,
                       command=lambda idx=i: self._pick(idx)).pack(padx=16, pady=3)

        ttk.Button(self, text="Otkaži", command=self.destroy).pack(pady=(6, 12))

    def _pick(self, idx):
        self.result = idx
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("NBS IPS QR Generator")
        self.resizable(False, False)
        self._qr_img = None
        self._pil_img = None
        self._build_ui()

    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # ── PDF row ──
        pdf_frame = ttk.Frame(self)
        pdf_frame.grid(row=0, column=0, padx=12, pady=(10, 0), sticky="w")
        ttk.Button(pdf_frame, text="📂  Učitaj PDF nalog",  command=self._load_pdf).pack(side="left")
        ttk.Button(pdf_frame, text="📄  Učitaj eFakturu",   command=self._load_efaktura).pack(side="left", padx=(8, 0))
        self.pdf_lbl = ttk.Label(pdf_frame, text="", foreground="gray")
        self.pdf_lbl.pack(side="left", padx=8)

        # ── Form ──
        lf = ttk.LabelFrame(self, text="Podaci o nalogu", padding=10)
        lf.grid(row=1, column=0, padx=12, pady=8, sticky="nsew")

        fields = [
            ("Račun primaoca *",      "racun",  "",        30),
            ("Naziv primaoca *",       "naziv",  "",        44),
            ("Adresa primaoca",        "adresa", "",        44),
            ("Iznos (RSD) *",          "iznos",  "",        15),
            ("Šifra plaćanja",         "sifra",  "",         6),
            ("Svrha  (max 35 kar.)",   "svrha",  "",        38),
            ("Model",                  "model",  "",         5),
            ("Poziv na broj",          "poziv",  "",        30),
        ]

        self.vars = {}
        for row, (label, key, default, width) in enumerate(fields):
            ttk.Label(lf, text=label, anchor="w", width=22).grid(row=row, column=0, sticky="w", **pad)
            var = tk.StringVar(value=default)
            self.vars[key] = var
            entry = ttk.Entry(lf, textvariable=var, width=width)
            entry.grid(row=row, column=1, sticky="w", **pad)
            if key == "svrha":
                var.trace_add("write", self._update_char_count)
                self.char_lbl = ttk.Label(lf, text="0/35", foreground="gray", width=6)
                self.char_lbl.grid(row=row, column=2, sticky="w")

        # ── Buttons ──
        btn_frame = ttk.Frame(self)
        btn_frame.grid(row=2, column=0, pady=4)
        ttk.Button(btn_frame, text="Generiši i validiraj", command=self._generate).pack(side="left", padx=6)
        ttk.Button(btn_frame, text="Sačuvaj QR sliku",     command=self._save).pack(side="left", padx=6)
        ttk.Button(btn_frame, text="Obriši polja",         command=self._clear).pack(side="left", padx=6)

        # ── Status + preview ──
        self.status_var = tk.StringVar()
        self.status_lbl = ttk.Label(self, textvariable=self.status_var, wraplength=520, justify="left")
        self.status_lbl.grid(row=3, column=0, padx=12, pady=2, sticky="w")
        self.qr_lbl = ttk.Label(self)
        self.qr_lbl.grid(row=4, column=0, pady=8)

    # ── helpers ──

    def _update_char_count(self, *_):
        n = len(self.vars["svrha"].get())
        self.char_lbl.config(text=f"{n}/35", foreground="red" if n > 35 else "gray")

    def _fill_form(self, order):
        mapping = {
            'racun': 'racun', 'naziv': 'naziv', 'adresa': 'adresa',
            'iznos': 'iznos', 'sifra': 'sifra', 'svrha':  'svrha',
            'model': 'model', 'poziv': 'poziv',
        }
        for key, var_key in mapping.items():
            self.vars[var_key].set(order.get(key, ''))

    # ── actions ──

    def _load_pdf(self):
        path = filedialog.askopenfilename(
            title="Otvori PDF nalog za prenos",
            filetypes=[("PDF fajlovi", "*.pdf"), ("Svi fajlovi", "*.*")],
        )
        self._do_load(path, efaktura=False)

    def _load_efaktura(self):
        path = filedialog.askopenfilename(
            title="Otvori eFakturu",
            filetypes=[("PDF fajlovi", "*.pdf"), ("Svi fajlovi", "*.*")],
        )
        self._do_load(path, efaktura=True)

    def _do_load(self, path, efaktura=False):
        if not path:
            return

        # Verify format when loaded via eFaktura button
        if efaktura:
            try:
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    text = pdf.pages[0].extract_text(x_tolerance=3, y_tolerance=3) or ''
                    lines = [l.strip() for l in text.split('\n') if l.strip()]
                if not any('eFaktura' in l for l in lines[:3]):
                    messagebox.showwarning("Nije eFaktura",
                                           "Ovaj PDF nije u SEF eFaktura formatu.\n"
                                           "Koristite 'Učitaj PDF nalog' za naloge za prenos.")
                    return
            except Exception as ex:
                messagebox.showerror("Greška", str(ex))
                return

        self.pdf_lbl.config(text="Čitam PDF…", foreground="gray")
        self.update()

        orders, err = parse_pdf(path)

        if err:
            self.pdf_lbl.config(text="")
            messagebox.showerror("Greška pri čitanju PDF-a", err)
            return

        if not orders:
            self.pdf_lbl.config(text="")
            if efaktura:
                messagebox.showwarning("Nije pronađeno",
                                       "eFaktura je prepoznata ali podaci o plaćanju nisu pronađeni.\n"
                                       "Moguće da ovaj tip fakture nije podržan.")
            else:
                messagebox.showwarning("Ništa nije pronađeno",
                                       "Nisu pronađeni nalozi za prenos u ovom PDF-u.")
            return

        fname = os.path.basename(path)

        if len(orders) == 1:
            self._fill_form(orders[0])
            self.pdf_lbl.config(text=f"✓ {fname}", foreground="green")
        else:
            for o in orders:
                o['recip_label'] = o['naziv'] or '?'
            dlg = SelectOrderDialog(self, orders)
            self.wait_window(dlg)
            if dlg.result is not None:
                self._fill_form(orders[dlg.result])
                self.pdf_lbl.config(
                    text=f"✓ {fname}  (nalog {dlg.result+1}/{len(orders)})",
                    foreground="green"
                )
            else:
                self.pdf_lbl.config(text=f"{fname}  ({len(orders)} naloga)", foreground="gray")

    def _generate(self):
        f = {k: v.get() for k, v in self.vars.items()}
        if not f["racun"] or not f["naziv"] or not f["iznos"]:
            messagebox.showwarning("Nedostaju podaci", "Popunite: Račun, Naziv, Iznos.")
            return
        if len(f["svrha"]) > 35:
            messagebox.showwarning("Svrha predugačka",
                                   f"Svrha ima {len(f['svrha'])} karaktera. Maksimum je 35.")
            return

        qr_str = build_qr_string(f)
        ok, errors = validate_qr(qr_str)

        if ok is None:
            self.status_var.set(f"⚠ Validacija nije uspela (nema interneta?): {errors[0]}")
            self.status_lbl.config(foreground="orange")
        elif ok:
            self.status_var.set("✓ NBS validacija OK — QR kod je ispravan.")
            self.status_lbl.config(foreground="green")
        else:
            self.status_var.set("✗ NBS validacija NIJE PROŠLA:\n" + "\n".join(errors))
            self.status_lbl.config(foreground="red")

        pil = make_qr_image(qr_str)
        self._pil_img = pil
        preview = pil.resize((220, 220), Image.NEAREST)
        self._qr_img = ImageTk.PhotoImage(preview)
        self.qr_lbl.config(image=self._qr_img)

    def _save(self):
        if self._pil_img is None:
            messagebox.showinfo("Nema QR koda", "Prvo generiši QR kod.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".png",
            filetypes=[("PNG slika", "*.png"), ("Svi fajlovi", "*.*")],
            initialdir=os.path.expanduser("~/Downloads"),
            initialfile="qr_nalog.png",
        )
        if path:
            self._pil_img.save(path)
            messagebox.showinfo("Sačuvano", f"QR slika sačuvana:\n{path}")

    def _clear(self):
        for var in self.vars.values():
            var.set("")
        self.pdf_lbl.config(text="")
        self.status_var.set("")
        self.qr_lbl.config(image='')
        self._pil_img = None


if __name__ == "__main__":
    app = App()
    app.mainloop()
