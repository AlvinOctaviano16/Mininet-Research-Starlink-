"""test_determinism.py — Run harness identik (trace+window+algo+seed) HARUS
menghasilkan metrics.csv identik SETELAH kolom solve_ms dibuang (§13.6).

Jalankan:
  ./env/bin/python3 tests/test_determinism.py    (standalone, tanpa pytest)
  pytest tests/test_determinism.py                (bila pytest terpasang)
"""

import csv
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import constellation         # noqa: E402
constellation.N_SAT = 15     # trace smoke berukuran 15 slot
import replay_harness as rh  # noqa: E402

TRACE = os.path.join(ROOT, 'traces', 'smoke.jsonl')


def _read_csv_drop_solve_ms(csv_path):
    with open(csv_path, newline='') as f:
        rows = list(csv.reader(f))
    header = rows[0]
    idx = header.index('solve_ms')
    return [[c for j, c in enumerate(r) if j != idx] for r in rows]


def test_csv_identical_minus_solve_ms():
    assert os.path.exists(TRACE), f"trace fixture hilang: {TRACE}"
    tmp = tempfile.mkdtemp(prefix='dettest_')
    # run_id SAMA (agar kolom run_id identik), out_dir BEDA (agar tak saling timpa)
    fixed_run_id = 'DETTEST_greedy_00000000'
    d1 = rh.run_harness(TRACE, start_tick=0, num_ticks=20, algo='greedy',
                        seed=42, out_dir=os.path.join(tmp, 'a'),
                        run_id=fixed_run_id)
    d2 = rh.run_harness(TRACE, start_tick=0, num_ticks=20, algo='greedy',
                        seed=42, out_dir=os.path.join(tmp, 'b'),
                        run_id=fixed_run_id)
    c1 = _read_csv_drop_solve_ms(os.path.join(d1, 'metrics.csv'))
    c2 = _read_csv_drop_solve_ms(os.path.join(d2, 'metrics.csv'))
    assert c1 == c2, "CSV berbeda (minus solve_ms) — TIDAK deterministik!"
    assert len(c1) == 21, f"harusnya 1 header + 20 data, dapat {len(c1)}"


def _main():
    tests = [test_csv_identical_minus_solve_ms]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(_main())
