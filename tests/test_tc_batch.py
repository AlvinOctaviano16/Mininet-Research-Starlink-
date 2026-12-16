"""test_tc_batch.py — uji logika tc_batch.py tanpa root dan tanpa Ryu.

Jalankan:
  ./env/bin/python3 tests/test_tc_batch.py        (standalone)
  pytest tests/test_tc_batch.py                   (bila pytest terpasang)

Yang dijaga:
  1. baris batch IDENTIK dengan perintah cara lama (controller._run_tc_batch),
     artinya qdisc yang terpasang sama;
  2. parsing nomor baris gagal dari keluaran asli `tc -force -batch`;
  3. fallback change → add hanya untuk baris yang gagal;
  4. kegagalan total (timeout) dilaporkan untuk semua interface.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import tc_batch  # noqa: E402

# Bentuk argumen persis seperti controller.set_interface_metrics.
SAMPLE = [
    ('s16-eth2', ['delay', '1672us', 'rate', '20mbit', 'loss', '0.2700%']),
    ('s1-eth1',  ['delay', '1672us', 'rate', '150mbit', 'loss', '0.1100%']),
    ('s17-eth2', ['delay', '1620us', 'rate', '1000mbit']),
    ('s1-eth5',  ['delay', '1081us', 'rate', '2000mbit', 'loss', '2.4000%']),
]

# Keluaran asli iproute2 6.14 untuk 4 baris, baris 2 dan 3 gagal.
REAL_STDERR = (
    'Error: Qdisc not found. To create specify NLM_F_CREATE flag.\n'
    'Command failed -:2\n'
    'Cannot find device "nope"\n'
    'Command failed -:3\n'
)


def test_lines_identical_to_old_commands():
    """Tiap baris == argumen `tc` cara lama setelah nama program dibuang."""
    for verb in ('change', 'add'):
        lines = tc_batch.build_lines(SAMPLE, verb)
        for (iface, args), line in zip(SAMPLE, lines):
            old = [tc_batch.TC, 'qdisc', verb, 'dev', iface, 'root', 'netem'] + args
            assert line == ' '.join(old[1:]), f'beda: {line!r} vs {old!r}'
    assert len(tc_batch.build_lines(SAMPLE, 'change')) == len(SAMPLE)


def test_failed_indices_real_output():
    assert tc_batch.failed_indices(REAL_STDERR) == [1, 2]
    assert tc_batch.failed_indices('') == []


def test_each_failure_carries_only_its_own_message():
    """Regresi 16 Des: tiap interface dulu membawa SELURUH stderr (log banjir)."""
    def runner(lines):
        err = ''.join(f'Cannot find device "{l.split()[3]}"\nCommand failed -:{n}\n'
                      for n, l in enumerate(lines, 1))
        return 1, err
    res = tc_batch.apply(SAMPLE, runner=runner)
    assert res == [(i, f'Cannot find device "{i}"') for i, _ in SAMPLE], res


def test_all_ok_single_call():
    calls = []

    def runner(lines):
        calls.append(lines)
        return 0, ''
    assert tc_batch.apply(SAMPLE, runner=runner) == []
    assert len(calls) == 1 and all(l.startswith('qdisc change') for l in calls[0])


def test_fallback_add_only_failed_lines():
    calls = []

    def runner(lines):
        calls.append(lines)
        return (1, REAL_STDERR) if len(calls) == 1 else (0, '')
    assert tc_batch.apply(SAMPLE, runner=runner) == []
    assert len(calls) == 2
    assert [l.split()[3] for l in calls[1]] == ['s1-eth1', 's17-eth2']
    assert all(l.startswith('qdisc add') for l in calls[1])


def test_second_batch_failure_reported():
    def runner(lines):
        if lines[0].startswith('qdisc change'):
            return 1, REAL_STDERR
        return 1, 'Cannot find device "x"\nCommand failed -:2\n'
    res = tc_batch.apply(SAMPLE, runner=runner)
    assert [i for i, _ in res] == ['s17-eth2'], res


def test_total_failure_reports_every_interface():
    res = tc_batch.apply(SAMPLE, runner=lambda lines: (-1, 'timeout 5.0s'))
    assert [i for i, _ in res] == [i for i, _ in SAMPLE]


def test_empty_input():
    assert tc_batch.apply([], runner=lambda l: (_ for _ in ()).throw(AssertionError)) == []


def _main():
    tests = [test_lines_identical_to_old_commands, test_failed_indices_real_output,
             test_each_failure_carries_only_its_own_message,
             test_all_ok_single_call, test_fallback_add_only_failed_lines,
             test_second_batch_failure_reported, test_total_failure_reports_every_interface,
             test_empty_input]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f'PASS  {fn.__name__}')
        except AssertionError as e:
            failed += 1
            print(f'FAIL  {fn.__name__}: {e}')
    print(f'\n{len(tests) - failed}/{len(tests)} passed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(_main())
