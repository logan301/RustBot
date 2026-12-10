"""Rebuild a Rust+ camera picture from premium view data (AppCameraView, view version 2).

The ray stream only gives ~24cm-quantised depth + a surface class per pixel. Premium also lists the
objects in view (prefab id, position, rotation, building grade). Building blocks have fixed sizes in
Rust (3x3m cells), so each one is fitted to the depth as either a wall or a foundation/floor and then
ray-traced exactly at full resolution, painted with a procedural texture for its grade (twig, wood,
stone, sheet metal, armoured) and lit with sun shadows. Anything else (boxes, players, terrain) keeps
the depth-based render underneath. Purely image processing of data the server sends.
"""
from __future__ import annotations

import io
import math

import numpy as np
from PIL import Image

import camera as cam

# candidate local boxes (x = thickness axis for walls, y up, z along the wall), metres, pivot-relative
SHAPES = {
    "wall": ((-0.15, 0.0, -1.5), (0.15, 3.0, 1.5)),
    "foundation": ((-1.5, -1.0, -1.5), (1.5, 0.0, 1.5)),
    "floor": ((-1.5, -0.1, -1.5), (1.5, 0.1, 1.5)),
    "low_wall": ((-0.15, 0.0, -1.5), (0.15, 1.5, 1.5)),
}
KNOWN = {2194854973: "wall", 72949757: "foundation"}
PLAYER_PREFAB = 4108440852


# ---------------------------------------------------------------- helpers
def _hash(ix, iy, seed):
    h = (ix * 374761393 + iy * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((h ^ (h >> 16)) & 0xFFFF) / 65535.0


def noise(u, v, freq=1.0, seed=0):
    """Smooth value noise in [0,1]."""
    x, y = u * freq, v * freq
    x0, y0 = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    fx, fy = x - x0, y - y0
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    a, b = _hash(x0, y0, seed), _hash(x0 + 1, y0, seed)
    c, d = _hash(x0, y0 + 1, seed), _hash(x0 + 1, y0 + 1, seed)
    return (a + (b - a) * fx) + ((c + (d - c) * fx) - (a + (b - a) * fx)) * fy


def fbm(u, v, freq, seed, octaves=3):
    tot, amp, norm = 0.0, 1.0, 0.0
    for o in range(octaves):
        tot = tot + noise(u, v, freq * 2 ** o, seed + o) * amp
        norm += amp
        amp *= 0.5
    return tot / norm


def _mix(a, b, t):
    t = np.asarray(t)[..., None]
    return a * (1 - t) + b * t


def _c(*rgb):
    return np.array(rgb, float)


# ---------------------------------------------------------------- grade textures (u, v in metres)
def tex_twig(u, v):
    base = _c(0.62, 0.52, 0.36) * (0.8 + 0.3 * fbm(u, v, 3, 11)[..., None])
    sticks = (np.abs(((u + v) * 4) % 1 - 0.5) < 0.07) | (np.abs(((u - v) * 3) % 1 - 0.5) < 0.06)
    gaps = fbm(u, v, 2.5, 12) > 0.62
    col = np.where(sticks[..., None], base * 0.6, base)
    return np.where(gaps[..., None], col * 0.35, col)


def tex_wood(u, v):
    plank_h = 0.25
    row = np.floor(v / plank_h)
    tint = 0.82 + 0.3 * _hash(row.astype(np.int64), 7, 21)
    grain = fbm(u * 0.25, v * 6, 2.0, 22)
    base = _c(0.52, 0.34, 0.19) * (tint * (0.8 + 0.35 * grain))[..., None]
    seam = (v % plank_h) < 0.02
    nails = ((np.abs((u % 1.0) - 0.1) < 0.025) & (np.abs((v % plank_h) - 0.12) < 0.025))
    col = np.where(seam[..., None], base * 0.45, base)
    return np.where(nails[..., None], _c(0.25, 0.25, 0.25), col)


def tex_stone(u, v):
    bh, bw = 0.3, 0.6
    row = np.floor(v / bh)
    uu = u + (row % 2) * bw / 2
    col_i = np.floor(uu / bw)
    tint = 0.85 + 0.25 * _hash(col_i.astype(np.int64), row.astype(np.int64), 31)
    base = _c(0.56, 0.54, 0.50) * (tint * (0.8 + 0.3 * fbm(u, v, 5, 32)))[..., None]
    mortar = ((v % bh) < 0.025) | ((uu % bw) < 0.025)
    return np.where(mortar[..., None], _c(0.30, 0.29, 0.27), base)


def tex_metal(u, v):
    base = _c(0.45, 0.44, 0.42)
    ribs = 0.86 + 0.14 * np.sin(u / 0.12 * 2 * math.pi)
    rust = np.clip((fbm(u, v * 0.6, 1.6, 41) - 0.45) * 2.4, 0, 1)
    streak = np.clip((fbm(u * 3, v * 0.25, 2.0, 42) - 0.55) * 3, 0, 1)
    col = _mix(base, _c(0.52, 0.30, 0.16), np.clip(rust + streak * 0.6, 0, 0.85))
    col = col * (ribs * (0.85 + 0.25 * fbm(u, v, 6, 43)))[..., None]
    seam = (v % 1.0) < 0.035
    rivet = ((v % 1.0) < 0.07) & (np.abs((u % 0.5) - 0.25) < 0.03)
    col = np.where(seam[..., None], col * 0.5, col)
    return np.where(rivet[..., None], _c(0.62, 0.60, 0.56), col)


def tex_armoured(u, v):
    pw, ph = 1.0, 0.75
    lu, lv = u % pw, v % ph
    base = _c(0.30, 0.33, 0.36) * (0.85 + 0.25 * fbm(u, v, 3, 51))[..., None]
    edge = np.minimum(np.minimum(lu, pw - lu), np.minimum(lv, ph - lv))
    bevel = np.clip(edge / 0.06, 0, 1)
    col = base * (0.55 + 0.45 * bevel)[..., None]
    bolt = (np.hypot(np.minimum(lu, pw - lu) - 0.1, np.minimum(lv, ph - lv) - 0.1) < 0.03)
    return np.where(bolt[..., None], _c(0.62, 0.64, 0.66), col)


TEXTURES = {0: tex_twig, 1: tex_wood, 2: tex_stone, 3: tex_metal, 4: tex_armoured}


# ---------------------------------------------------------------- geometry
def _yaw_rot(deg):
    t = math.radians(deg)
    return math.cos(t), math.sin(t)


def _trace_box(O, Dw, pos, yaw_deg, box):
    """Rays (world) vs a yaw-rotated box. Returns t (inf = miss), local hit point, local normal axis/sign."""
    c, s = _yaw_rot(yaw_deg)
    d = O - np.asarray(pos)
    # world -> local: lx = c*dx - s*dz ; lz = s*dx + c*dz
    o_l = np.array([c * d[0] - s * d[2], d[1], s * d[0] + c * d[2]])
    D_l = np.stack([c * Dw[..., 0] - s * Dw[..., 2], Dw[..., 1], s * Dw[..., 0] + c * Dw[..., 2]], -1)
    lo, hi = np.array(box[0]), np.array(box[1])
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = 1.0 / D_l
        t1 = (lo - o_l) * inv
        t2 = (hi - o_l) * inv
    tmin = np.minimum(t1, t2)
    tmax = np.maximum(t1, t2)
    tmin = np.nan_to_num(tmin, nan=-np.inf)
    tmax = np.nan_to_num(tmax, nan=np.inf)
    tn = tmin.max(-1)
    tf = tmax.min(-1)
    axis = tmin.argmax(-1)
    hit = (tn <= tf) & (tf > 0) & (tn > 0.05)
    t = np.where(hit, tn, np.inf)
    P = o_l + D_l * np.where(hit, tn, 0)[..., None]
    sign = -np.sign(np.take_along_axis(D_l, axis[..., None], -1)[..., 0])
    return t, P, axis, sign


def _cam_rays(w, h, fov, yaw, pitch):
    tan_v = math.tan(math.radians(fov) / 2)
    tan_h = tan_v * w / h
    u = ((np.arange(w) + 0.5) / w * 2 - 1) * tan_h
    v = (1 - (np.arange(h) + 0.5) / h * 2) * tan_v
    U, V = np.meshgrid(u, v)
    fwd, right, up = (np.array(x) for x in cam._basis(yaw, pitch))
    D = U[..., None] * right + V[..., None] * up + fwd
    return D / np.linalg.norm(D, axis=-1, keepdims=True)


def _sun(hour, yaw):
    hour = 13.0 if hour is None else hour
    elev = max(0.12, math.sin((hour - 6) / 12 * math.pi)) * math.radians(55)
    az = yaw + math.radians(140)     # from behind-left of the camera, so shadows fall into view
    v = np.array([math.sin(az) * math.cos(elev), math.sin(elev), math.cos(az) * math.cos(elev)])
    return v / np.linalg.norm(v), hour


# ---------------------------------------------------------------- main
def render(image: "cam.CameraImage", far: float, fov: float, cam_pos, cam_rot, hour,
           entities: dict, tags=(), scale: int = 3, debug: dict | None = None) -> bytes:
    w, h = image.w, image.h
    base_png = cam.render_hq(image, far, fov, cam_pos, cam_rot, hour, (), scale)
    if cam_pos is None or cam_rot is None:
        return cam.render_hq(image, far, fov, cam_pos, cam_rot, hour, tags, scale)
    pitch, yaw = cam_rot[0], cam_rot[1]
    O = np.array(cam_pos, float)

    # server depth (radial metres; inf = sky / no data), image rows top-down
    R = np.array(image.rays, dtype=np.int64).reshape(h, w)[::-1]
    valid = (R >= 0) & (R != cam.SKY)
    sdist = np.where(valid, (R >> 16) / 1023.0 * far, np.inf)
    smat = np.where(valid, R & 255, -1)

    # --- fit each building block's shape against the low-res depth
    D_lo = _cam_rays(w, h, fov, yaw, pitch)
    blocks = []
    for e in entities.values():
        if e.HasField("player") or e.prefabId == PLAYER_PREFAB:
            continue
        if not e.HasField("grade") and e.prefabId not in KNOWN:   # deployables: no building grade
            continue
        cands = [KNOWN[e.prefabId]] if e.prefabId in KNOWN else list(SHAPES)
        best = None
        for shape in cands:
            t, *_ = _trace_box(O, D_lo, (e.position.x, e.position.y, e.position.z), e.rotation.y, SHAPES[shape])
            seen = np.isfinite(t)
            if not seen.any():
                continue
            with np.errstate(invalid="ignore"):
                agree = seen & (np.abs(t - sdist) < 0.5 + 0.03 * t)
            contra = seen & (sdist > t + 0.8 + 0.05 * t)       # server sees through where the box would be
            score = agree.sum() - 2 * contra.sum()
            if best is None or score > best[0]:
                mats = smat[agree]
                mode = int(np.bincount(mats[mats >= 0]).argmax()) if (mats >= 0).any() else -1
                best = (score, shape, agree.sum(), seen.sum(), mode)
        if best and best[0] > 20 and best[2] > 0.35 * best[3]:
            blocks.append({"pos": (e.position.x, e.position.y, e.position.z), "yaw": e.rotation.y,
                           "shape": best[1], "grade": e.grade if e.HasField("grade") else 0,
                           "prefab": e.prefabId, "mat": best[4]})
    if debug is not None:
        debug["blocks"] = [(b["prefab"], b["shape"], b["grade"]) for b in blocks]
    if not blocks:
        return cam.render_hq(image, far, fov, cam_pos, cam_rot, hour, tags, scale)

    # --- exact ray trace at output resolution
    W, H = w * scale, h * scale
    D = _cam_rays(W, H, fov, yaw, pitch)
    best_t = np.full((H, W), np.inf)
    bidx = np.full((H, W), -1)
    Pl = np.zeros((H, W, 3))
    ax = np.zeros((H, W), int)
    sg = np.zeros((H, W))
    for i, b in enumerate(blocks):
        t, P, a, s = _trace_box(O, D, b["pos"], b["yaw"], SHAPES[b["shape"]])
        nearer = t < best_t
        best_t = np.where(nearer, t, best_t)
        bidx = np.where(nearer, i, bidx)
        Pl = np.where(nearer[..., None], P, Pl)
        ax = np.where(nearer, a, ax)
        sg = np.where(nearer, s, sg)

    # trust the trace only where the server's depth agrees (something closer = box/player in front;
    # server seeing further = doorway/window hole or a block we mis-shaped)
    yi = np.minimum((np.arange(H) / scale).astype(int), h - 1)
    xi = np.minimum((np.arange(W) / scale).astype(int), w - 1)
    sd = sdist[yi][:, xi]
    sm = smat[yi][:, xi]
    from PIL import ImageFilter
    bmat = np.array([b["mat"] for b in blocks])[np.maximum(bidx, 0)]
    same = (sm == bmat) | (sm < 0)
    with np.errstate(invalid="ignore"):
        use = np.isfinite(best_t) & same & (np.abs(sd - best_t) < 0.35 + 0.02 * best_t)
    # also allow small mismatches at silhouette edges where the 3x upsampled depth is blocky
    with np.errstate(invalid="ignore"):
        near_ok = np.isfinite(best_t) & (same | ~np.isfinite(sd)) & ~(sd < best_t - 0.4) & ~(sd > best_t + 1.5)
    use = use | (near_ok & np.array(Image.fromarray(use.astype(np.uint8) * 255).filter(
        ImageFilter.MaxFilter(2 * scale + 1))) > 0)

    # --- shading
    # local normal -> world
    nl = np.zeros((H, W, 3))
    np.put_along_axis(nl, ax[..., None], sg[..., None], -1)
    yaws = np.array([b["yaw"] for b in blocks])[np.maximum(bidx, 0)]
    c, s = np.cos(np.radians(yaws)), np.sin(np.radians(yaws))
    nw = np.stack([c * nl[..., 0] + s * nl[..., 2], nl[..., 1], -s * nl[..., 0] + c * nl[..., 2]], -1)
    sun, hr = _sun(hour, yaw)
    night = hr < 6.5 or hr > 19.5
    lam = np.clip(nw @ sun, 0, None)

    # shadows: march from hit point toward the sun against every block
    Pw = O + D * np.where(np.isfinite(best_t), best_t, 0)[..., None]
    shadow = np.zeros((H, W), bool)
    lit_mask = use & (lam > 0)
    if lit_mask.any():
        idx = np.nonzero(lit_mask)
        Ps = Pw[idx] + nw[idx] * 0.03
        Ds = np.broadcast_to(sun, Ps.shape)
        sh = np.zeros(len(Ps), bool)
        for b in blocks:
            tt, *_ = _trace_box_points(Ps, Ds, b["pos"], b["yaw"], SHAPES[b["shape"]])
            sh |= np.isfinite(tt)
        shadow[idx] = sh

    # texture coordinates: walls (u along wall, v up), tops (x/z), sides
    lx, ly, lz = Pl[..., 0], Pl[..., 1], Pl[..., 2]
    u = np.where(ax == 0, lz, lx)
    v = np.where(ax == 1, lz, ly)
    # make textures differ between blocks
    off = np.array([(_hash(int(b["pos"][0] * 10) & 0xFFFF, int(b["pos"][2] * 10) & 0xFFFF, 3) * 17)
                    for b in blocks])[np.maximum(bidx, 0)]
    u = u + off
    grades = np.array([b["grade"] for b in blocks])[np.maximum(bidx, 0)]
    col = np.zeros((H, W, 3))
    for g, fn in TEXTURES.items():
        m = use & (grades == g)
        if m.any():
            col[m] = fn(u[m], v[m])
    # foundation tops a bit lighter / dustier
    top = use & (ax == 1) & (sg > 0)
    col[top] = col[top] * 0.9 + 0.08

    up_ = np.clip(nw[..., 1], -1, 1)
    amb = 0.42 + 0.16 * up_
    # contact darkening near the bottom of walls and box edges
    lo = np.array([SHAPES[b["shape"]][0] for b in blocks])[np.maximum(bidx, 0)]
    hi = np.array([SHAPES[b["shape"]][1] for b in blocks])[np.maximum(bidx, 0)]
    dlo, dhi = Pl - lo, hi - Pl
    face_edge = np.zeros((H, W))
    for k in range(3):
        dk = np.minimum(dlo[..., k], dhi[..., k])
        face_edge = np.maximum(face_edge, (ax != k) * (dk < 0.025))
    ao = np.where((ax != 1) & (ly - lo[..., 1] < 0.4), 0.7 + 0.75 * (ly - lo[..., 1]), 1.0)
    direct = np.where(shadow, 0.0, lam) * 0.75
    shade = (amb + direct) * ao * (0.45 if night else 1.0)
    shade = np.where(face_edge > 0, shade * 0.55, shade)
    col = col * shade[..., None]

    horizon = np.array((40, 52, 78) if night else (196, 214, 232), float) / 255
    fog = (np.clip(best_t / far, 0, 1) ** 1.3 * 0.75)[..., None]
    col = np.clip(col * (1 - fog) + horizon * fog, 0, 1)

    # --- composite over the depth render; also cast block shadows onto other surfaces (floor/terrain)
    base = np.asarray(Image.open(io.BytesIO(base_png)).convert("RGB")).astype(float) / 255
    out = np.where(use[..., None], col, base)
    other = ~use & np.isfinite(sd)
    if other.any():
        idx = np.nonzero(other)
        Ps = O + D[idx] * sd[idx][..., None]
        Ps = Ps + np.array([0, 0.05, 0])
        Ds = np.broadcast_to(sun, Ps.shape)
        sh = np.zeros(len(Ps), bool)
        for b in blocks:
            tt, *_ = _trace_box_points(Ps, Ds, b["pos"], b["yaw"], SHAPES[b["shape"]])
            sh |= np.isfinite(tt)
        f = np.ones(len(Ps))
        f[sh] = 0.68
        out[idx] = out[idx] * f[..., None]

    # wooden deployables (boxes, cupboards...): plank texture, keeping the depth render's lighting
    wood = ~use & (sm == 5) & np.isfinite(sd)
    if wood.any():
        idx = np.nonzero(wood)
        Pw2 = O + D[idx] * sd[idx][..., None]
        t = tex_wood(Pw2[:, 0] + Pw2[:, 2], Pw2[:, 1])
        lum = out[idx].mean(-1, keepdims=True) / 0.42
        out[idx] = np.clip(t * lum, 0, 1)
    img = Image.fromarray((out * 255).astype(np.uint8), "RGB")
    if tags:
        img = cam.draw_tags(img, tags, cam_pos, cam_rot, fov, w, h, scale, valid, np.where(valid, sdist, 0))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _trace_box_points(O, Dw, pos, yaw_deg, box):
    """Like _trace_box but with one origin per ray (O shape (N,3))."""
    c, s = _yaw_rot(yaw_deg)
    d = O - np.asarray(pos)
    o_l = np.stack([c * d[..., 0] - s * d[..., 2], d[..., 1], s * d[..., 0] + c * d[..., 2]], -1)
    D_l = np.stack([c * Dw[..., 0] - s * Dw[..., 2], Dw[..., 1], s * Dw[..., 0] + c * Dw[..., 2]], -1)
    lo, hi = np.array(box[0]), np.array(box[1])
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = 1.0 / D_l
        t1 = (lo - o_l) * inv
        t2 = (hi - o_l) * inv
    tmin = np.nan_to_num(np.minimum(t1, t2), nan=-np.inf).max(-1)
    tmax = np.nan_to_num(np.maximum(t1, t2), nan=np.inf).min(-1)
    hit = (tmin <= tmax) & (tmax > 0.02)
    return (np.where(hit, np.maximum(tmin, 0), np.inf),)
