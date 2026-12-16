"""sat_versions.py — versi satelit Starlink dan jumlah ISL yang boleh dipakai.

Versi ditentukan dari nama + international designator (tahun-nomor peluncuran).
Trace hanya menyimpan nama, jadi designator disimpan di tabel samping
satellite_versions.json {nama: versi}. Trace lama tidak perlu diubah.

Aturan (heuristik, dicocokkan dengan katalog GCAT pada 15 Des 2026):
  1. nama memuat [DTC]                        -> v2mini (direct-to-cell)
  2. peluncuran 2026-225/256 atau nomor>=40000 -> v3
  3. peluncuran <= 2021-044                   -> v1.0
  4. nomor >= 30000                           -> v2mini
  5. selain itu                               -> v1.5

Perbarui tabel dari file TLE atau CSV/OMM CelesTrak:
    ./env/bin/python3 sat_versions.py gp.php
"""

import csv
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE_PATH = os.path.join(HERE, 'satellite_versions.json')

ISL_CAP = {'v1.0': 0, 'v1.5': 3, 'v2mini': 3, 'v3': 6}
DEFAULT_CAP = 3                      # versi tak dikenal = perilaku lama
V3_LAUNCHES = {(2026, 225), (2026, 256)}
LAST_V10_LAUNCH = (2021, 44)


def _number(name):
    m = re.match(r'STARLINK-(\d+)', name)
    return int(m.group(1)) if m else None


def classify(name, intl=None):
    """intl: 'YYYY-NNNX' (OMM OBJECT_ID). -> versi atau None bila tak pasti."""
    if '[DTC]' in name:
        return 'v2mini'
    num = _number(name)
    launch = None
    if intl:
        m = re.match(r'(\d{4})-(\d{3})', intl.strip())
        if m:
            launch = (int(m.group(1)), int(m.group(2)))
    if launch in V3_LAUNCHES or (num is not None and num >= 40000):
        return 'v3'
    if launch and launch <= LAST_V10_LAUNCH:
        return 'v1.0'
    if num is not None and num >= 30000:
        return 'v2mini'
    return 'v1.5' if launch and num is not None else None


def read_elements(path):
    """-> list (nama, 'YYYY-NNNX') dari CSV/OMM atau TLE 3 baris."""
    with open(path, newline='') as f:
        text = f.read()
    if text.startswith('OBJECT_NAME'):
        return [(r['OBJECT_NAME'].strip(), r['OBJECT_ID'])
                for r in csv.DictReader(text.splitlines())]
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    out = []
    for name, l1 in zip(lines, lines[1:]):
        if l1.startswith('1 ') and not name.startswith(('1 ', '2 ')):
            d = l1[9:17].strip()                      # mis. '19074B'
            if len(d) >= 5:
                year = int(d[:2])
                year += 2000 if year < 57 else 1900
                out.append((name.strip(), f'{year}-{d[2:]}'))
    return out


def load_table(path=TABLE_PATH):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def update_table(source, path=TABLE_PATH):
    """Gabungkan versi dari file elemen ke tabel. -> jumlah entri berubah."""
    table = load_table(path)
    changed = 0
    for name, intl in read_elements(source):
        v = classify(name, intl)
        if name.startswith('STARLINK') and v and table.get(name) != v:
            table[name] = v
            changed += 1
    if changed:
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(table, f, sort_keys=True, separators=(',\n', ':'))
        os.replace(tmp, path)
    return changed


_cache = None


def _table():
    global _cache
    if _cache is None:
        _cache = load_table()
    return _cache


def version_of(name, table=None):
    table = _table() if table is None else table
    return table.get(name) or classify(name)


def cap_of(name, table=None):
    return ISL_CAP.get(version_of(name, table), DEFAULT_CAP)


def caps_for(snapshot, table=None):
    """{s_id: batas ISL} untuk satu snapshot ephemeris."""
    return {s_id: cap_of(data['name'], table)
            for s_id, data in snapshot['satellites'].items()}


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('pakai: sat_versions.py <file TLE atau CSV/OMM>')
    n = update_table(sys.argv[1])
    table = load_table()
    print(f'{n} entri diperbarui, total {len(table)}')
    for v in ISL_CAP:
        print(f'  {v:7s} {sum(1 for x in table.values() if x == v):6d}')
