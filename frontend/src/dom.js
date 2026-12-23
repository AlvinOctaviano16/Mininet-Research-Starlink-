export const $ = id => document.getElementById(id);

/** Buat elemen. Teks selalu lewat textContent, bukan innerHTML. */
export function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
        if (key === 'class') node.className = value;
        else if (key === 'vars') for (const [k, v] of Object.entries(value)) node.style.setProperty(k, v);
        else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value);
    }
    node.append(...children.filter(c => c !== null && c !== undefined));
    return node;
}

/** Tulis teks hanya bila berubah, supaya DOM tidak disentuh tanpa perlu. */
export function setText(node, text) {
    if (node.textContent !== text) node.textContent = text;
}
export function setClass(node, name) {
    if (node.className !== name) node.className = name;
}
