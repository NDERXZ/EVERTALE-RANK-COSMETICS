"""Build an optimized, lossless Java resource pack zip from the Evertale repo.

usage: py -I tools/optimize_pack.py <repo_dir> <out_zip> <cache_dir> [--repair-protected]

- pack.mcmeta, pack.png, assets/, ia_overlay_*/ (same set as build-pack.ps1)
- .json/.mcmeta: whitespace outside strings removed; parsed value must equal the original
- .png: smallest of original / RGBA / RGB / LA / L / exact palette re-encodes; decoded RGBA pixels
  must equal the original. ItemsAdder "protected" PNGs (broken CRC/adler) are copied untouched,
  unless --repair-protected is given (then they are rebuilt as normal PNGs: ~90 KB smaller, but easy to rip)
- everything else copied byte for byte
- zip: deflate level 9 per entry, stored when deflate does not help
"""
import hashlib, io, json, os, struct, sys, zipfile, zlib
from PIL import Image

repo, out_zip, cache = sys.argv[1], sys.argv[2], sys.argv[3]
keep_protected = '--repair-protected' not in sys.argv[4:]
os.makedirs(cache, exist_ok=True)


def minify_json(text):
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while True:
                if text[j] == '\\':
                    j += 2
                    continue
                if text[j] == '"':
                    break
                j += 1
            out.append(text[i:j + 1])
            i = j + 1
        elif c in ' \t\r\n':
            i += 1
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def repair_png(data):
    """Rebuild a PNG with valid CRCs and a fresh zlib stream (keeps IHDR/PLTE/tRNS)."""
    pos, chunks = 8, []
    while pos + 8 <= len(data):
        ln, = struct.unpack('>I', data[pos:pos + 4])
        typ = data[pos + 4:pos + 8]
        chunks.append((typ, data[pos + 8:pos + 8 + ln]))
        pos += 12 + ln
        if typ == b'IEND':
            break
    idat = b''.join(b for t, b in chunks if t == b'IDAT')
    raw = zlib.decompressobj(-15).decompress(idat[2:])
    out = io.BytesIO()
    out.write(b'\x89PNG\r\n\x1a\n')

    def put(t, b):
        out.write(struct.pack('>I', len(b)) + t + b + struct.pack('>I', zlib.crc32(t + b) & 0xffffffff))
    done = False
    for t, b in chunks:
        if t == b'IDAT':
            if not done:
                put(b'IDAT', zlib.compress(raw, 9))
                done = True
        elif t in (b'IHDR', b'PLTE', b'tRNS', b'IEND'):
            put(t, b)
    return out.getvalue()


def png_valid(data):
    """True when every chunk CRC and the zlib stream are valid (strict decoders accept it)."""
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        return False
    pos, idat = 8, b''
    while pos + 8 <= len(data):
        ln, = struct.unpack('>I', data[pos:pos + 4])
        typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        crc, = struct.unpack('>I', data[pos + 8 + ln:pos + 12 + ln])
        if zlib.crc32(typ + body) & 0xffffffff != crc:
            return False
        if typ == b'IDAT':
            idat += body
        pos += 12 + ln
        if typ == b'IEND':
            break
    try:
        zlib.decompress(idat)
    except zlib.error:
        return False
    return True


def rgba_of(data):
    im = Image.open(io.BytesIO(data))
    im.load()
    return im.size, im.convert('RGBA').tobytes()


def encode(im, **kw):
    b = io.BytesIO()
    im.save(b, 'PNG', optimize=True, **kw)
    return b.getvalue()


def optimize_png(data):
    valid = png_valid(data)
    src = data if valid else repair_png(data)
    size, ref = rgba_of(src)
    rgba = Image.frombytes('RGBA', size, ref)
    cands = []
    if valid:
        cands.append(data)
    cands.append(encode(rgba))
    alpha = rgba.getchannel('A')
    opaque = alpha.getextrema() == (255, 255)
    if opaque:
        cands.append(encode(rgba.convert('RGB')))
    colors = rgba.getcolors(256)
    if colors is not None:
        # exact palette: every RGBA colour kept, alpha via tRNS
        pal_cols = [c for _, c in colors]
        idx = {c: i for i, c in enumerate(pal_cols)}
        p = Image.new('P', size)
        p.putdata([idx[px] for px in (rgba.get_flattened_data() if hasattr(rgba, 'get_flattened_data') else rgba.getdata())])
        flat = []
        for c in pal_cols:
            flat += c[:3]
        p.putpalette(flat)
        if not opaque:
            p.info['transparency'] = bytes(c[3] for c in pal_cols)
            cands.append(encode(p, transparency=bytes(c[3] for c in pal_cols)))
        else:
            cands.append(encode(p))
    r, g, b, a = rgba.split()
    if r.tobytes() == g.tobytes() == b.tobytes():
        cands.append(encode(Image.merge('LA', (r, a))) if not opaque else encode(r))
    best = None
    for c in sorted(cands, key=len):
        if not png_valid(c):
            continue
        if rgba_of(c) == (size, ref):
            best = c
            break
    if best is None:
        raise RuntimeError('no lossless candidate')
    return best, valid


items = ['pack.mcmeta', 'pack.png', 'assets'] + sorted(d for d in os.listdir(repo) if d.startswith('ia_overlay_') and os.path.isdir(os.path.join(repo, d)))
files = []
for it in items:
    p = os.path.join(repo, it)
    if os.path.isfile(p):
        files.append(p)
    else:
        for root, _, names in os.walk(p):
            for nm in names:
                files.append(os.path.join(root, nm))
files.sort(key=lambda f: os.path.relpath(f, repo).replace('\\', '/'))

stats = {}
repaired = []
if os.path.exists(out_zip):
    os.remove(out_zip)
with zipfile.ZipFile(out_zip, 'w') as z:
    for f in files:
        rel = os.path.relpath(f, repo).replace('\\', '/')
        data = open(f, 'rb').read()
        ext = os.path.splitext(rel)[1].lower()
        new = data
        if ext in ('.json', '.mcmeta'):
            text = data.decode('utf-8')
            m = minify_json(text)
            if json.loads(m) != json.loads(text):
                raise RuntimeError('json mismatch ' + rel)
            new = m.encode('utf-8')
        elif ext == '.png' and keep_protected and not png_valid(data):
            repaired.append(rel)  # left untouched
        elif ext == '.png':
            key = hashlib.sha1(data).hexdigest()
            cp = os.path.join(cache, key + '.png')
            if os.path.exists(cp):
                new = open(cp, 'rb').read()
                if not png_valid(data):
                    repaired.append(rel)
            else:
                new, valid = optimize_png(data)
                if not valid:
                    repaired.append(rel)
                open(cp, 'wb').write(new)
        st = stats.setdefault(ext or '(none)', [0, 0, 0])
        st[0] += 1; st[1] += len(data); st[2] += len(new)
        zi = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))
        zi.external_attr = 0o644 << 16
        deflated = zlib.compressobj(9, zlib.DEFLATED, -15)
        dl = len(deflated.compress(new) + deflated.flush())
        zi.compress_type = zipfile.ZIP_DEFLATED if dl < len(new) else zipfile.ZIP_STORED
        z.writestr(zi, new, compresslevel=9)

for ext, (n, a, b) in sorted(stats.items()):
    print(f'{ext:12} n={n:5} {a / 1024:10.1f}KB -> {b / 1024:10.1f}KB')
print(('protected PNGs kept as-is:' if keep_protected else 'repaired protected PNGs:'), len(repaired))
print('entries', len(files), 'zip bytes', os.path.getsize(out_zip))
