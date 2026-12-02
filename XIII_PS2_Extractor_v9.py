#!/usr/bin/env python3
r"""
XIII (PS2 Prototype) Sound Extractor v9
- Exaktes 4-Byte-ID-Pairing zwischen CPS2WaveFileIdObj und CPS2WavResData (ignoriert cue/LIST Lip-Sync Chunks beliebiger Laenge)
- UAX-GUID-Datenbank aus ..\Sounds\*.uax
- Automatische Stereo-Interleave-Erkennung fuer PS2 ADPCM
- Direkter WAV-Export ueber vgmstream-cli.exe oder nativer VAG/SS2-Export
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import threading
import struct
import subprocess
import tempfile
import os
import re
from collections import Counter

# =============================================================================
# UAX GUID-Datenbank (liest GUID -> Event-Name aus .uax Dateien)
# =============================================================================

def parse_uax_guids(uax_path):
    """Extrahiert alle Namen und UHX-GUIDs (z. B. 519220FA-FCFC-D06D) aus einer .uax Datei."""
    if not uax_path or not os.path.isfile(uax_path):
        return {}
    try:
        with open(uax_path, 'rb') as f:
            d = f.read()
    except OSError:
        return {}

    if len(d) < 0x20 or int.from_bytes(d[0:4], 'little') != 0x9E2A83C1:
        return {}

    name_cnt = int.from_bytes(d[0x0C:0x10], 'little')
    name_off = int.from_bytes(d[0x10:0x14], 'little')

    names = []
    pos = name_off
    for _ in range(name_cnt):
        if pos >= len(d):
            break
        slen = d[pos]
        pos += 1
        if slen == 0:
            names.append('')
            continue
        names.append(d[pos:pos+slen-1].decode('latin-1', errors='replace'))
        pos += slen + 4

    skip = {'None', 'Package', 'Class', 'Engine', 'Core', 'Sound', 'UHX'}
    clean_names = [
        re.sub(r'^Play_', '', n, flags=re.IGNORECASE)
        for n in names
        if n and n not in skip and not n.lower().startswith('stop_') and not n.lower().endswith('voices')
    ]

    guid_pattern = re.compile(rb'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}')
    found_guids = [m.group(0).decode('ascii').upper() for m in guid_pattern.finditer(d)]

    guid_map = {}
    for g, n in zip(found_guids, clean_names):
        if g not in guid_map:
            guid_map[g] = n
    return guid_map


def collect_uax_guid_db(sounds_dir):
    """Durchsucht sounds_dir, parent_dir und ..\Sounds nach .uax Dateien."""
    parent_dir = os.path.dirname(sounds_dir)
    search_dirs = [
        sounds_dir,
        parent_dir,
        os.path.join(parent_dir, "Sounds"),
        os.path.join(parent_dir, "SOUNDS"),
        os.path.join(sounds_dir, "Sounds"),
    ]
    seen_dirs = []
    for d in search_dirs:
        norm = os.path.normcase(os.path.abspath(d))
        if os.path.isdir(d) and norm not in seen_dirs:
            seen_dirs.append(norm)

    global_guids = {}
    uax_by_base = {}
    for d in seen_dirs:
        try:
            for fn in os.listdir(d):
                if fn.lower().endswith('.uax'):
                    full_p = os.path.join(d, fn)
                    base = os.path.splitext(fn)[0].lower()
                    if base not in uax_by_base:
                        uax_by_base[base] = full_p
                    global_guids.update(parse_uax_guids(full_p))
        except OSError:
            pass
    return global_guids, uax_by_base


# =============================================================================
# Automatische Stereo-Interleave-Erkennung fuer PS2 ADPCM
# =============================================================================

def detect_ps2_interleave(arc_path, data_offset, byte_size, channels):
    if channels != 2:
        return 0
    try:
        read_len = min(byte_size, 0x30000)
        with open(arc_path, 'rb') as f:
            f.seek(data_offset)
            buf = f.read(read_len)
    except OSError:
        return 0x10

    if len(buf) < 0x40:
        return 0x10

    zero_frame = b'\x00' * 16
    for cand in (0x8000, 0x4000, 0x2000, 0x1000, 0x800, 0x400):
        if len(buf) >= cand + 16:
            if buf[0:16] == zero_frame and buf[cand:cand+16] == zero_frame:
                return cand

    # Standard-Frame-Interleave der PS2-DARE-Engine
    return 0x10


# =============================================================================
# HX2 Parser fuer XIII PS2 (Exaktes 4-Byte-ID-Pairing)
# =============================================================================

def _extract_res_data_names(data):
    """
    Sammelt alle CPS2WavResData- und CPS2StreamResData-Bloecke in der HX2-Datei
    und mappt deren 4-Byte-Objekt-ID -> Asset-Name.
    """
    id_to_name = {}
    for tag in (b'CPS2WavResData', b'CPS2StreamResData', b'CStreamResData'):
        pos = 0
        tlen = len(tag)
        while True:
            idx = data.find(tag, pos)
            if idx == -1:
                break
            pos = idx + tlen
            # Direkt nach dem Tag folgen 4 Bytes Objekt-ID (z. B. D7 21 E4 5C)
            if idx + tlen + 16 > len(data):
                continue
            obj_id = data[idx + tlen:idx + tlen + 4]
            name_len = struct.unpack('<I', data[idx + tlen + 12:idx + tlen + 16])[0]
            if 0 < name_len < 160 and idx + tlen + 16 + name_len <= len(data):
                raw = data[idx + tlen + 16:idx + tlen + 16 + name_len]
                clean = raw.split(b'\x00')[0].decode('ascii', 'ignore')
                clean = re.sub(r'[\x00-\x1f\\/*?:"<>|]', "_", clean).strip()
                if clean:
                    id_to_name[obj_id] = clean
    return id_to_name


def parse_hx2(hx2_path, sounds_dir, global_guids):
    with open(hx2_path, 'rb') as f:
        data = f.read()

    # 1. Alle ResData-Namen ueber ihre 4-Byte-ID vorab indizieren
    id_to_name = _extract_res_data_names(data)

    arc_lookup = {}
    for fn in os.listdir(sounds_dir):
        if fn.upper() in ('DATA.HOS', 'DATA.HST'):
            arc_lookup[fn.upper()] = os.path.join(sounds_dir, fn)

    guid_re = re.compile(rb'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}')
    tracks = []
    pos = 0
    idx = 0

    while True:
        riff_pos = data.find(b'RIFF', pos)
        if riff_pos == -1:
            break
        pos = riff_pos + 4

        if data[riff_pos + 8:riff_pos + 16] != b'WAVEfmt ':
            continue
        if data[riff_pos + 36:riff_pos + 40] != b'datx':
            continue

        pre_chunk = data[max(0, riff_pos - 20):riff_pos].lower()
        if b'data.hos' in pre_chunk:
            arc_name = 'DATA.HOS'
        elif b'data.hst' in pre_chunk:
            arc_name = 'DATA.HST'
        else:
            continue

        arc_path = arc_lookup.get(arc_name)
        if not arc_path:
            continue

        channels    = struct.unpack('<H', data[riff_pos + 22:riff_pos + 24])[0] or 1
        sample_rate = struct.unpack('<I', data[riff_pos + 24:riff_pos + 28])[0] or 22050
        byte_size   = struct.unpack('<I', data[riff_pos + 44:riff_pos + 48])[0]
        data_offset = struct.unpack('<I', data[riff_pos + 48:riff_pos + 52])[0]

        if byte_size == 0:
            continue

        sound_name = ""

        # Methode A: Exaktes 4-Byte-ID-Pairing ueber CPS2WaveFileIdObj vor RIFF
        id_obj_pos = data.rfind(b'CPS2WaveFileIdObj', max(0, riff_pos - 64), riff_pos)
        if id_obj_pos != -1:
            obj_id = data[id_obj_pos + 17:id_obj_pos + 21]
            sound_name = id_to_name.get(obj_id, "")

        # Methode B: Falls kein ID-Match, direkt nach CPS2WavResData im erweiterten Bereich (+512 Bytes wegen cue/LIST) suchen
        if not sound_name:
            tail = data[riff_pos + 52:riff_pos + 512]
            for tag in (b'CPS2WavResData', b'CPS2StreamResData'):
                rpos = tail.find(tag)
                if rpos != -1 and rpos + len(tag) + 16 <= len(tail):
                    nlen = struct.unpack('<I', tail[rpos + len(tag) + 12:rpos + len(tag) + 16])[0]
                    if 0 < nlen < 160:
                        raw = tail[rpos + len(tag) + 16:rpos + len(tag) + 16 + nlen]
                        sound_name = raw.split(b'\x00')[0].decode('ascii', 'ignore')
                        break

        # Methode C: UHX-GUID-Abgleich mit .uax Dateien
        if not sound_name and global_guids:
            win = data[max(0, riff_pos - 120):riff_pos + 240]
            gm = guid_re.search(win)
            if gm:
                g_str = gm.group(0).decode('ascii').upper()
                sound_name = global_guids.get(g_str, g_str)

        safe_name = re.sub(r'[\x00-\x1f\\/*?:"<>|]', "_", sound_name).strip()
        is_stream = (arc_name == 'DATA.HST')
        auto_il = detect_ps2_interleave(arc_path, data_offset, byte_size, channels)

        tracks.append({
            'type':           'hst' if is_stream else 'hos',
            'section2_idx':   idx,
            'internal_name':  f"{arc_name} @ 0x{data_offset:08X}",
            'name':           safe_name or f"Stream_{data_offset:08X}",
            'archive_path':   arc_path,
            'data_offset':    data_offset,
            'byte_size':      byte_size,
            'sample_rate':    sample_rate,
            'channels':       channels,
            'bits':           16,
            'auto_interleave': auto_il,
            'num_samples':    (byte_size // (16 * channels)) * 28,
        })
        idx += 1

    name_count = Counter(t['name'] for t in tracks)
    name_seen = {}
    for t in tracks:
        n = t['name']
        if name_count[n] > 1:
            name_seen[n] = name_seen.get(n, 0) + 1
            t['name'] = f"{n}_{name_seen[n]}"

    return tracks


# =============================================================================
# PS2 VAG / SS2 Container & Export
# =============================================================================

def _create_vag_header(data_size, sample_rate, name):
    h = bytearray(48)
    h[0:4] = b'VAGp'
    struct.pack_into('>I', h, 4, 3)
    struct.pack_into('>I', h, 12, data_size)
    struct.pack_into('>I', h, 16, sample_rate)
    clean = name.encode('ascii', 'ignore')[:16]
    h[32:32+len(clean)] = clean
    return h


def _create_ss2_header(data_size, sample_rate, channels, interleave=0x10):
    h = bytearray(40)
    h[0:4] = b'SShd'
    struct.pack_into('<I', h, 4, 24)
    struct.pack_into('<I', h, 8, 2)
    struct.pack_into('<I', h, 12, sample_rate)
    struct.pack_into('<I', h, 16, channels)
    struct.pack_into('<I', h, 20, interleave)
    struct.pack_into('<I', h, 24, 0xFFFFFFFF)
    struct.pack_into('<I', h, 28, 0xFFFFFFFF)
    h[32:36] = b'SSbd'
    struct.pack_into('<I', h, 36, data_size)
    return h


def _find_vgmstream():
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ('vgmstream-cli.exe', 'vgmstream-cli', 'vgmstream_cli.exe', 'test.exe'):
        p = os.path.join(here, name)
        if os.path.isfile(p):
            return p
    return None


def export_ps2_track(track, out_wav_path, interleave_override=None, native_only=False):
    with open(track['archive_path'], 'rb') as f:
        f.seek(track['data_offset'])
        raw = f.read(track['byte_size'])

    ch = track['channels']
    sr = track['sample_rate']
    il = interleave_override if interleave_override is not None else track['auto_interleave']

    if ch == 2:
        hdr = _create_ss2_header(len(raw), sr, ch, il or 0x10)
        ext = '.ss2'
    else:
        hdr = _create_vag_header(len(raw), sr, track['name'])
        ext = '.vag'

    if native_only:
        raw_out = os.path.splitext(out_wav_path)[0] + ext
        with open(raw_out, 'wb') as f:
            f.write(hdr)
            f.write(raw)
        return

    vgm = _find_vgmstream()
    if not vgm:
        raise FileNotFoundError("vgmstream-cli.exe nicht im Skript-Ordner gefunden!")

    fd, tmp_path = tempfile.mkstemp(suffix=ext)
    try:
        with os.fdopen(fd, 'wb') as tmp_f:
            tmp_f.write(hdr)
            tmp_f.write(raw)
        res = subprocess.run([vgm, '-o', out_wav_path, tmp_path], capture_output=True, timeout=60)
        if res.returncode != 0 or not os.path.isfile(out_wav_path):
            raise RuntimeError(res.stderr.decode(errors='replace')[:300])
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# =============================================================================
# Scanner & GUI
# =============================================================================

def scan_xiii_folder(folder):
    global_guids, uax_by_base = collect_uax_guid_db(folder)
    categories = []
    for fn in sorted(os.listdir(folder)):
        if fn.lower().endswith('.hx2'):
            hx2_path = os.path.join(folder, fn)
            base = os.path.splitext(fn)[0].lower()
            local_uax = uax_by_base.get(base)
            merged_guids = dict(global_guids)
            if local_uax:
                merged_guids.update(parse_uax_guids(local_uax))

            tracks = parse_hx2(hx2_path, folder, merged_guids)
            if tracks:
                for t in tracks:
                    t['_hx2_path'] = hx2_path
                uax_label = f"  [UAX: {os.path.basename(local_uax)}]" if local_uax else ""
                categories.append({
                    'name': fn + uax_label,
                    'tracks': tracks
                })
    return categories, len(global_guids)


class XIIIPS2Extractor:
    def __init__(self, root):
        self.root = root
        self.root.title("XIII PS2 Sound Extractor v9")
        self.root.geometry("1080x700")
        self.categories = []
        self.check_vars = {}
        self._build_ui()

    def _build_ui(self):
        tb = tk.Frame(self.root, pady=4, padx=6)
        tb.pack(fill='x')
        tk.Button(tb, text="Ordner waehlen...", command=self._choose_folder, width=16).pack(side='left', padx=2)
        tk.Button(tb, text="Alle", command=lambda: self._set_all(True), width=8).pack(side='left', padx=2)
        tk.Button(tb, text="Keine", command=lambda: self._set_all(False), width=8).pack(side='left', padx=2)
        tk.Button(tb, text="Exportieren", command=self._export, width=12, bg='#2E7D32', fg='white').pack(side='left', padx=8)

        tk.Label(tb, text="Format:").pack(side='left', padx=(6, 2))
        self.format_var = tk.StringVar(value="WAV (via vgmstream)")
        ttk.Combobox(
            tb,
            textvariable=self.format_var,
            values=["WAV (via vgmstream)", "VAG / SS2 (Nativ)"],
            width=20,
            state="readonly"
        ).pack(side='left')

        tk.Label(tb, text="Interleave:").pack(side='left', padx=(8, 2))
        self.interleave_var = tk.StringVar(value="Auto")
        ttk.Combobox(
            tb,
            textvariable=self.interleave_var,
            values=["Auto", "0x10", "0x800", "0x1000", "0x2000", "0x4000", "0x8000"],
            width=8,
            state="readonly"
        ).pack(side='left')

        vgm_ok = _find_vgmstream() is not None
        lbl_vgm = tk.Label(
            tb,
            text="vgmstream: OK" if vgm_ok else "vgmstream-cli.exe fehlt!",
            fg='#2E7D32' if vgm_ok else '#C62828',
            font=('Segoe UI', 9, 'bold')
        )
        lbl_vgm.pack(side='right', padx=6)

        fbar = tk.Frame(self.root, padx=6, pady=2)
        fbar.pack(fill='x')
        tk.Label(fbar, text="Filter:").pack(side='left')
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add('write', lambda *_: self._apply_filter())
        tk.Entry(fbar, textvariable=self.filter_var, width=30).pack(side='left', padx=4)

        self.lbl_folder = tk.Label(fbar, text="Kein Ordner gewaehlt", fg='gray', anchor='w')
        self.lbl_folder.pack(side='left', fill='x', expand=True, padx=8)

        frame = tk.Frame(self.root)
        frame.pack(fill='both', expand=True, padx=6, pady=4)
        cols = ('sel', 'typ', 'name', 'dauer', 'hz', 'ch', 'il')
        self.tree = ttk.Treeview(frame, columns=cols, show='tree headings', selectmode='none')
        self.tree.heading('#0',    text='  Bank / Offset')
        self.tree.heading('sel',   text='✓')
        self.tree.heading('typ',   text='Archiv')
        self.tree.heading('name',  text='Asset-Name')
        self.tree.heading('dauer', text='Dauer')
        self.tree.heading('hz',    text='Hz')
        self.tree.heading('ch',    text='Ch')
        self.tree.heading('il',    text='Interleave')
        self.tree.column('#0',    width=250, stretch=True)
        self.tree.column('sel',   width=28,  stretch=False, anchor='c')
        self.tree.column('typ',   width=60,  stretch=False)
        self.tree.column('name',  width=300, stretch=True)
        self.tree.column('dauer', width=65,  stretch=False, anchor='e')
        self.tree.column('hz',    width=55,  stretch=False, anchor='e')
        self.tree.column('ch',    width=35,  stretch=False, anchor='c')
        self.tree.column('il',    width=75,  stretch=False, anchor='c')

        vsb = ttk.Scrollbar(frame, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        vsb.grid(row=0, column=1, sticky='ns')
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.tree.bind('<Button-1>', self._on_click)

        self.status = tk.Label(self.root, text=r"Bereit (SOUNDS\PS2 Ordner waehlen).", anchor='w', relief='sunken', padx=4)
        self.status.pack(fill='x', side='bottom')
        self.progress = ttk.Progressbar(self.root, mode='determinate')

    def _choose_folder(self):
        folder = filedialog.askdirectory(title=r"SOUNDS\PS2 Ordner waehlen")
        if not folder:
            return
        self.lbl_folder.config(text=folder, fg='black')
        self.categories, uax_cnt = scan_xiii_folder(folder)
        self._apply_filter()
        self.status.config(text=f"{sum(len(c['tracks']) for c in self.categories)} Tracks in {len(self.categories)} HX2-Dateien gefunden ({uax_cnt} UAX-GUIDs geladen).")

    def _apply_filter(self):
        txt = self.filter_var.get().lower()
        self.tree.delete(*self.tree.get_children())
        self.check_vars.clear()
        for cat in self.categories:
            filtered = [t for t in cat['tracks'] if not txt or txt in t['name'].lower() or txt in cat['name'].lower()]
            if not filtered:
                continue
            cat_var = tk.BooleanVar(value=False)
            cat_iid = self.tree.insert('', 'end', text=f"{cat['name']} ({len(filtered)} Tracks)", values=('', '', '', '', '', '', ''), tags=('cat',))
            self.check_vars[cat_iid] = (cat_var, 'cat', cat)
            for t in filtered:
                t_var = tk.BooleanVar(value=False)
                secs = t['num_samples'] / t['sample_rate'] if t['sample_rate'] else 0
                dur = f"{int(secs)//60}m{int(secs)%60:02d}s" if secs >= 60 else f"{secs:.1f}s"
                il_str = hex(t['auto_interleave']) if t['channels'] == 2 else "-"
                t_iid = self.tree.insert(
                    cat_iid, 'end',
                    text=f"  {t['internal_name']}",
                    values=('', t['type'].upper(), t['name'], dur, t['sample_rate'], t['channels'], il_str)
                )
                self.check_vars[t_iid] = (t_var, 'track', t)
        self.tree.tag_configure('cat', background='#E8EAF6')
        for iid in self.tree.get_children():
            self.tree.item(iid, open=True)

    def _on_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid or iid not in self.check_vars:
            return
        var, kind, _ = self.check_vars[iid]
        new_val = not var.get()
        var.set(new_val)
        self._set_sel(iid, new_val)
        if kind == 'cat':
            for child in self.tree.get_children(iid):
                if child in self.check_vars:
                    self.check_vars[child][0].set(new_val)
                    self._set_sel(child, new_val)
        sel = sum(1 for _, (v, k, _) in self.check_vars.items() if k == 'track' and v.get())
        self.status.config(text=f"{sel} Tracks ausgewaehlt.")

    def _set_sel(self, iid, val):
        vals = list(self.tree.item(iid, 'values'))
        if vals:
            vals[0] = '✓' if val else ''
        self.tree.item(iid, values=vals)

    def _set_all(self, val):
        for iid, (v, _, _) in self.check_vars.items():
            v.set(val)
            self._set_sel(iid, val)

    def _export(self):
        selected = [obj for _, (v, k, obj) in self.check_vars.items() if k == 'track' and v.get()]
        if not selected:
            messagebox.showinfo("Export", "Keine Tracks ausgewaehlt.")
            return
        native_only = self.format_var.get().startswith("VAG")
        if not native_only and not _find_vgmstream():
            messagebox.showerror(
                "vgmstream-cli.exe nicht gefunden",
                "Bitte lege vgmstream-cli.exe in denselben Ordner wie dieses Skript\n"
                "oder waehle oben bei Format 'VAG / SS2 (Nativ)'."
            )
            return
        out_dir = filedialog.askdirectory(title="Ausgabeordner waehlen")
        if not out_dir:
            return
        il_choice = self.interleave_var.get()
        il_override = None if il_choice == "Auto" else int(il_choice, 16)

        self.progress['maximum'] = len(selected)
        self.progress['value'] = 0
        self.progress.pack(fill='x', side='bottom', before=self.status)
        threading.Thread(
            target=self._export_thread,
            args=(selected, out_dir, il_override, native_only),
            daemon=True
        ).start()

    def _export_thread(self, selected, out_dir, il_override, native_only):
        ok = err = 0
        for i, t in enumerate(selected):
            try:
                bank_dir = os.path.join(out_dir, os.path.splitext(os.path.basename(t['_hx2_path']))[0])
                os.makedirs(bank_dir, exist_ok=True)
                out_path = os.path.join(bank_dir, t['name'] + '.wav')
                export_ps2_track(t, out_path, il_override, native_only)
                ok += 1
            except Exception as e:
                err += 1
                print(f"Fehler {t['name']}: {e}")
            self.root.after(0, lambda v=i+1, o=ok, e=err: (
                self.progress.configure(value=v),
                self.status.configure(text=f"Exportiere... {o} OK, {e} Fehler")
            ))
        self.root.after(0, lambda: (
            self.progress.pack_forget(),
            messagebox.showinfo("Export", f"{ok} Track(s) exportiert.\n{err} Fehler.")
        ))


if __name__ == '__main__':
    root = tk.Tk()
    XIIIPS2Extractor(root)
    root.mainloop()
