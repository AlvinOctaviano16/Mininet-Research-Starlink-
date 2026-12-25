// Alamat API: ?api=http://host:port di URL, lalu VITE_API_BASE, lalu bawaan.
export function apiBase(search = '', env = {}) {
    const fromUrl = new URLSearchParams(search).get('api');
    return (fromUrl || env.VITE_API_BASE || 'http://127.0.0.1:8080').replace(/\/+$/, '');
}

// Radar menulis tiap 1 detik. Poll dua kali lebih cepat agar tidak ada tick
// yang terlewat hanya karena fase poll dan fase tulis bergeser.
export const POLL_MS = 500;
// Jarak antar-frame saat gerak halus menyala (sekitar 20 fps).
export const FRAME_MS = 48;
export const FETCH_TIMEOUT_MS = 4000;

// Controller wajar tertinggal beberapa tick: pada 40 slot dengan mode TC
// per-proses, selisih 2-7 tick terus-menerus terukur di Mininet. Selisih itu ditampilkan
// di lencana tick; peringatan hanya bila jauh di atasnya.
export const LAG_WARNING_MS = 5000;
export const LAG_WARNING_TICKS = 10;

export const SPEED_OF_LIGHT_KM_S = 299792.458;
export const MIN_ELEVATION_DEG = 25;

// Satu warna per terminal untuk lokasi, sinyal, ingress, dan rutenya. Merah,
// oranye, dan kuning tidak dipakai karena berarti putus, egress, dan relay.
// Terminal ke-7 dan seterusnya berulang.
const TERMINAL_COLORS = ['#5dff8f', '#44ddff', '#ff66cc', '#b18cff', '#d8c8a8', '#7f9bff'];
export const terminalColor = index => TERMINAL_COLORS[index % TERMINAL_COLORS.length];

export const COLORS = {
    egress: '#ff8800',
    relay: '#ffee00',
    idle: '#888888',
    isl: '#44aaff',
    dead: '#ff0000',
    gateway: '#ffbb55',
    pop: '#ffffff',
};

// Lokasi untuk API lama yang belum mengirim daftar terminal (mode dua dish).
export const LEGACY_SITES = {
    dish: { 1: [-5.548, 120.196], 2: [-4.013778, 119.622667] },
    gw: { 1: [-5.172707, 119.433159] },
    pop: { 1: [-7.2575, 112.7521] },
};
export const LEGACY_NAMES = {
    dish: { 1: 'Bulukumba', 2: 'Pare-Pare', 3: 'Penang' },
    dishThree: { 1: 'Gowa', 2: 'Pare-Pare', 3: 'Penang' },
    gw: { 1: 'Makassar', 2: 'Malaysia' },
    pop: { 1: 'Surabaya', 2: 'Malaysia' },
};
