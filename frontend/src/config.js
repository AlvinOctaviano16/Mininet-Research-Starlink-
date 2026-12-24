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

// Warna per terminal, menurut urutan. Terminal ke-7 dan seterusnya berulang.
const TERMINAL_COLORS = [
    { accent: '#ff4444', route: '#ffee00', ground: '#66ff88' },
    { accent: '#44ddff', route: '#44ddff', ground: '#44ddff' },
    { accent: '#ff66cc', route: '#ff66cc', ground: '#ff66cc' },
    { accent: '#b18cff', route: '#b18cff', ground: '#b18cff' },
    { accent: '#7dff7a', route: '#7dff7a', ground: '#7dff7a' },
    { accent: '#ffa07a', route: '#ffa07a', ground: '#ffa07a' },
];
export const terminalColors = index => TERMINAL_COLORS[index % TERMINAL_COLORS.length];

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
