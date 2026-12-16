"""tc_batch.py — terapkan banyak netem sekaligus lewat SATU proses `tc -batch`.

Alternatif untuk cara lama controller._run_tc_batch (satu proses `tc` per
interface). Argumen netem TIDAK dibuat di sini: tetap dari
controller.set_interface_metrics, sehingga model delay/rate/loss tidak berubah.
Yang berubah hanya cara pengirimannya ke kernel.

Modul ini murni (tanpa Ryu) agar bisa diuji tanpa controller:
  tests/test_tc_batch.py          — uji logika dengan runner palsu
  tests/check_tc_equivalence.py   — bandingkan qdisc hasil cara lama vs batch

Perilaku error meniru cara lama:
  1. kirim semua `qdisc change` dalam satu batch (`tc -force -batch -`);
  2. baris yang gagal (mis. qdisc belum ada) diulang sebagai `qdisc add`
     dalam batch kedua;
  3. yang masih gagal dikembalikan ke pemanggil untuk dicatat.
`-force` membuat tc melanjutkan setelah error dan mencetak
`Command failed -:<nomor baris>` untuk tiap baris yang gagal.
"""

import re
import subprocess

TC = '/sbin/tc'
BATCH_TIMEOUT_S = 5.0

_FAILED_RE = re.compile(r'Command failed [^\n]*?:(\d+)\s*$', re.MULTILINE)


def build_lines(iface_tuples, verb):
    """Daftar baris batch: 'qdisc <verb> dev <iface> root netem <args...>'."""
    return [f"qdisc {verb} dev {iface} root netem {' '.join(netem_args)}"
            for iface, netem_args in iface_tuples]


def failed_indices(stderr_text):
    """Indeks 0-based baris yang gagal, dari stderr `tc -force -batch`."""
    return sorted({int(m.group(1)) - 1 for m in _FAILED_RE.finditer(stderr_text)})


def failure_messages(stderr_text):
    """{indeks 0-based: pesan tc untuk baris itu saja}."""
    out, pending = {}, []
    for line in stderr_text.splitlines():
        m = _FAILED_RE.match(line)
        if m:
            out[int(m.group(1)) - 1] = ' '.join(pending) or line
            pending = []
        else:
            pending.append(line.strip())
    return out


def _default_runner(lines, tc=TC, timeout=BATCH_TIMEOUT_S):
    """Jalankan `tc -force -batch -` dengan lines via stdin → (returncode, stderr)."""
    try:
        r = subprocess.run([tc, '-force', '-batch', '-'],
                           input='\n'.join(lines) + '\n', text=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=timeout)
        return r.returncode, r.stderr
    except subprocess.TimeoutExpired:
        return -1, f'timeout {timeout}s'
    except FileNotFoundError:
        return -2, f'tc tidak ditemukan di {tc}'


def apply(iface_tuples, runner=_default_runner):
    """Terapkan netem ke semua interface. → list (iface, pesan) yang GAGAL.

    iface_tuples : [(iface, [netem args...]), ...] dari set_interface_metrics.
    runner       : callable(lines) -> (returncode, stderr); diganti saat uji.
    """
    if not iface_tuples:
        return []

    rc, err = runner(build_lines(iface_tuples, 'change'))
    if rc == 0:
        return []

    idx = failed_indices(err)
    if not idx:
        # Gagal total (timeout / tc tak ada / crash) — tak ada info per baris.
        return [(iface, err.strip() or f'rc={rc}') for iface, _ in iface_tuples]

    retry = [iface_tuples[i] for i in idx if 0 <= i < len(iface_tuples)]
    rc2, err2 = runner(build_lines(retry, 'add'))
    if rc2 == 0:
        return []

    msgs = failure_messages(err2)
    idx2 = failed_indices(err2)
    if not idx2:
        return [(iface, err2.strip() or f'rc={rc2}') for iface, _ in retry]
    return [(retry[i][0], msgs.get(i, 'gagal')) for i in idx2 if 0 <= i < len(retry)]
