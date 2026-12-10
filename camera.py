"""Rust+ camera snapshots: decode AppCameraRays ray data into a PNG.

Targets the camera protocol of Rust server build 27096015+ (Dec 2026): subscribe with view
version 1; ray data is either stored (3 bytes/ray) or adaptive-range-coded, laid out on a
4x5 tile sampling cycle. Decoder ported from HandyS11/RustPlusApi (MIT licence):
RayDataDecoder.cs, SamplePattern.cs, CameraRenderer.cs (colours from liamcottle/rustplus.js).
"""
from __future__ import annotations

import io

from PIL import Image, ImageDraw

VIEW_VERSION = 1  # rays (+trees); version 0 is rejected with "update_app"

COLOURS = [
    (0.5, 0.5, 0.5), (0.8, 0.7, 0.7), (0.3, 0.7, 1.0), (0.6, 0.6, 0.6),
    (0.7, 0.7, 0.7), (0.8, 0.6, 0.4), (1.0, 0.4, 0.4), (1.0, 0.1, 0.1),
]
SKY_COLOUR = (208, 230, 252)
NO_DATA = (20, 20, 20)

# AppCameraInfo.controlFlags
CONTROL_MOVEMENT, CONTROL_MOUSE, CONTROL_FIRE, CONTROL_CROSSHAIR = 1, 2, 8, 32

SKY = 1023 << 16
MAX_DISTANCE, MAX_ALIGNMENT, MAX_GAMMA_BITS = 1023, 63, 10
CLASS_SKY, CLASS_ESCAPE, CLASS_NONE = 8, 9, 10
COPY_UP = 242
CLASS_CTX = 363
DIST_ZERO = 2299
DIST_SIGN = 2619
DIST_GAMMAS = 2699
DIST_DIRECT_GAMMAS = 5259
ALIGN_ZERO = 6059
ALIGN_SIGN = 6079
ALIGN_GAMMAS = 6089
ALIGN_TREES = 6889
PROB_COUNT = 7593
GAMMA_SIZE = 80


class CameraDataError(Exception):
    pass


# ---------------------------------------------------------------- sampling pattern
class SamplePattern:
    """4x5-pixel tiles; each of 20 phases visits one fixed spot in every tile, row by row."""
    TW, TH, PHASES = 4, 5, 20
    PX = [0, 2, 2, 0, 1, 3, 1, 3, 1, 3, 0, 2, 1, 3, 0, 2, 0, 1, 2, 3]
    PY = [0, 2, 0, 2, 1, 1, 3, 3, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 4, 4]

    def __init__(self, width: int, height: int):
        self.tiles_x = (width + self.TW - 1) // self.TW
        self.tiles_per_phase = self.tiles_x * ((height + self.TH - 1) // self.TH)
        pix = []
        for phase in range(self.PHASES):
            for tile in range(self.tiles_per_phase):
                x = tile % self.tiles_x * self.TW + self.PX[phase]
                y = tile // self.tiles_x * self.TH + self.PY[phase]
                pix.append(y * width + x if x < width and y < height else -1)
        self.pixels = pix
        self.cycle = len(pix)


# ---------------------------------------------------------------- range decoder
class _RangeDecoder:
    PBITS, PONE, SHIFT, TOP, MASK = 12, 1 << 12, 4, 1 << 24, 0xFFFFFFFF

    def __init__(self, data: bytes):
        self.data, self.pos = data, 1        # byte 0 is the mode byte (also coder's first output byte)
        self.prob = [self.PONE // 2] * PROB_COUNT
        self.range = 0xFFFFFFFF
        self.code = 0
        for _ in range(4):
            self.code = ((self.code << 8) | self._next()) & self.MASK

    def _next(self) -> int:
        if self.pos >= len(self.data):
            raise CameraDataError("ray data ends before its last sample")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def _normalize(self) -> None:
        while self.range < self.TOP:
            self.range = (self.range << 8) & self.MASK
            self.code = ((self.code << 8) | self._next()) & self.MASK

    def bit(self, ctx: int) -> bool:
        p = self.prob[ctx]
        bound = (self.range >> self.PBITS) * p
        if self.code < bound:
            self.range = bound
            self.prob[ctx] = p + ((self.PONE - p) >> self.SHIFT)
            one = False
        else:
            self.code -= bound
            self.range -= bound
            self.prob[ctx] = p - (p >> self.SHIFT)
            one = True
        self._normalize()
        return one

    def direct(self, bits: int) -> int:
        v = 0
        for _ in range(bits):
            self.range >>= 1
            b = 0
            if self.code >= self.range:
                self.code -= self.range
                b = 1
            v = (v << 1) | b
            self._normalize()
        return v

    def tree(self, ctx: int, bits: int) -> int:
        node = 1
        for _ in range(bits):
            node = (node << 1) | (1 if self.bit(ctx + node) else 0)
        return node - (1 << bits)

    def gamma(self, ctx: int) -> int:
        bits = 0
        while self.bit(ctx + bits):
            bits += 1
            if bits > MAX_GAMMA_BITS:
                raise CameraDataError("gamma code too long")
        group = ctx + 16 + bits * 4
        value = 1
        for k in range(bits):
            if k == 0:
                b = self.bit(group)
            elif k == 1:
                b = self.bit(group + 1 + (value & 1))
            else:
                b = self.direct(1) == 1
            value = (value << 1) | (1 if b else 0)
        return value - 1


# ---------------------------------------------------------------- ray decoding
def _pack(d: int, a: int, m: int) -> int:
    return (d << 16) | (a << 8) | m


def _dist(r: int) -> int:
    return r >> 16


def _align(r: int) -> int:
    return (r >> 8) & MAX_ALIGNMENT


def _class(r: int) -> int:
    if r == SKY:
        return CLASS_SKY
    m = r & 0xFF
    return CLASS_ESCAPE if m >= 8 else m


def _activity(diff: int) -> int:
    if diff <= 2:
        return diff
    if diff <= 4:
        return 3
    if diff <= 8:
        return 4
    if diff <= 16:
        return 5
    if diff <= 64:
        return 6
    return 7


def _median(left: int, up: int, ul: int) -> int:
    if ul >= max(left, up):
        return min(left, up)
    return max(left, up) if ul <= min(left, up) else left + up - ul


def _check(v: int, mx: int, name: str) -> None:
    if v < 0 or v > mx:
        raise CameraDataError(f"decoded {name} {v} out of range")


def _decode_ray(dec: _RangeDecoder, rays: list, left: int, up: int) -> int:
    lc = _class(rays[left]) if left >= 0 else CLASS_NONE
    uc = _class(rays[up]) if up >= 0 else CLASS_NONE
    nb = lc * 11 + uc

    if left >= 0:
        left_is_up = up >= 0 and rays[left] == rays[up]
        if dec.bit(nb * 2 + (1 if left_is_up else 0)):
            return rays[left]
        if up >= 0 and not left_is_up and dec.bit(COPY_UP + nb):
            return rays[up]

    cls = dec.tree(CLASS_CTX + nb * 16, 4)
    if cls == CLASS_ESCAPE:
        d = dec.direct(10)
        a = dec.direct(6)
        return _pack(d, a, dec.direct(8))
    if cls == CLASS_SKY:
        return SKY
    if cls > CLASS_ESCAPE:
        raise CameraDataError(f"invalid ray class {cls}")

    from_left = left >= 0 and lc == cls
    from_up = up >= 0 and uc == cls
    left_bucket = 2 if left >= 0 else 3

    # distance prediction
    if from_left and from_up:
        ld, ud = _dist(rays[left]), _dist(rays[up])
        ul = up - 1
        predicted = _median(ld, ud, _dist(rays[ul])) if ul >= 0 and _class(rays[ul]) == cls else (ld + ud) >> 1
        activity = _activity(abs(ld - ud))
    elif from_left:
        predicted, activity = _dist(rays[left]), 3
    elif from_up:
        predicted, activity = _dist(rays[up]), 1 + left_bucket
    else:
        predicted, activity = -1, 0

    if predicted < 0:
        distance = dec.gamma(DIST_DIRECT_GAMMAS + cls * GAMMA_SIZE)
    elif dec.bit(DIST_ZERO + ((cls * 8) + activity) * 4 + left_bucket):
        neg = dec.bit(DIST_SIGN + cls * 8 + activity)
        mag = dec.gamma(DIST_GAMMAS + ((activity * 4) + left_bucket) * GAMMA_SIZE) + 1
        distance = predicted - mag if neg else predicted + mag
    else:
        distance = predicted
    _check(distance, MAX_DISTANCE, "distance")

    if not from_left and not from_up:
        alignment = dec.tree(ALIGN_TREES + cls * 64, 6)
    else:
        same = left if from_left else up
        alignment = ((_align(rays[left]) + _align(rays[up]) + 1) >> 1) if (from_left and from_up) \
            else _align(rays[same])
        if dec.bit(ALIGN_ZERO + cls * 2 + (1 if distance == predicted else 0)):
            neg = dec.bit(ALIGN_SIGN + cls)
            mag = dec.gamma(ALIGN_GAMMAS + cls * GAMMA_SIZE) + 1
            alignment += -mag if neg else mag
            _check(alignment, MAX_ALIGNMENT, "alignment")

    return _pack(distance, alignment, cls)


def decode_frame(data: bytes, sample_count: int | None, start: int, pat: SamplePattern) -> list[int]:
    if not data:
        raise CameraDataError("ray data has no mode byte")
    mode = data[0]
    if mode == 1:  # stored
        count = sample_count if sample_count is not None else (len(data) - 1) // 3
        if not 0 <= count <= pat.cycle or len(data) != 1 + 3 * count:
            raise CameraDataError("stored ray data has the wrong length")
        out = []
        for k in range(count):
            hi, mid, mat = data[1 + 3 * k], data[2 + 3 * k], data[3 + 3 * k]
            out.append(_pack((hi << 2) | (mid >> 6), mid & MAX_ALIGNMENT, mat))
        return out
    if mode == 0:  # range coded
        if sample_count is None:
            raise CameraDataError("range-coded ray data needs the frame's sample count")
        if not 0 <= sample_count <= pat.cycle:
            raise CameraDataError(f"sample count {sample_count} out of range")
        dec = _RangeDecoder(data)
        rays: list[int] = [0] * sample_count
        for j in range(sample_count):
            in_phase = (start + j) % pat.cycle % pat.tiles_per_phase
            column = in_phase % pat.tiles_x
            left = j - 1 if column > 0 and j >= 1 else -1
            up = j - pat.tiles_x if in_phase >= pat.tiles_x and j >= pat.tiles_x else -1
            rays[j] = _decode_ray(dec, rays, left, up)
        return rays
    raise CameraDataError(f"unknown ray data mode {mode} (old servers used a different format)")


# ---------------------------------------------------------------- rendering
class CameraImage:
    """Accumulates frames into a pixel buffer (row 0 = bottom of the view)."""

    def __init__(self, width: int, height: int):
        if not (1 <= width <= 4096 and 1 <= height <= 4096):
            raise CameraDataError(f"bad camera size {width}x{height}")
        self.w, self.h = width, height
        self.pat = SamplePattern(width, height)
        self.rays = [-1] * (width * height)
        self.samples = 0

    def add(self, frame) -> None:
        data = bytes(frame.rayData)
        if not data:
            return
        cyc = self.pat.cycle
        start = frame.sampleOffset % cyc
        count = frame.sampleCount if frame.HasField("sampleCount") else None
        rays = decode_frame(data, count, start, self.pat)
        for j, r in enumerate(rays):
            px = self.pat.pixels[(start + j) % cyc]
            if px >= 0:
                self.rays[px] = r
        self.samples += len(rays)

    @property
    def coverage(self) -> float:
        return sum(1 for r in self.rays if r >= 0) / len(self.rays)

    def render(self, far: float = 250.0, fov: float = 65.0, cam_pos=None, cam_rot=None,
               hour: float | None = None, tags=(), scale: int = 3) -> bytes:
        """Nicer render: depth-based lighting, sky gradient, haze, natural colours, smooth upscale,
        and name tags. tags: [(name, (x, y, z), head_height)] in world space."""
        return render_hq(self, far, fov, cam_pos, cam_rot, hour, tags, scale)

    def png(self, scale: int = 5) -> bytes:
        img = Image.new("RGB", (self.w, self.h), NO_DATA)
        px = img.load()
        for i, r in enumerate(self.rays):
            if r < 0:
                continue
            if r == SKY:
                c = SKY_COLOUR
            else:
                a = ((r >> 8) & 63) / 63
                base = COLOURS[(r & 255) % len(COLOURS)]
                c = (int(a * base[0] * 255), int(a * base[1] * 255), int(a * base[2] * 255))
            px[i % self.w, self.h - 1 - i // self.w] = c
        img = img.resize((self.w * scale, self.h * scale), Image.NEAREST)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()


# ---------------------------------------------------------------- high quality render
import math  # noqa: E402

import numpy as np  # noqa: E402

from PIL import ImageFont  # noqa: E402

# Natural-looking colours per material class (the raw stream only says "which kind of surface").
NICE = {
    0: (0.44, 0.52, 0.33),   # terrain / foliage
    1: (0.63, 0.59, 0.55),   # rock
    2: (0.24, 0.45, 0.70),   # water
    3: (0.56, 0.56, 0.56),
    4: (0.68, 0.68, 0.66),
    5: (0.62, 0.45, 0.28),   # wood / deployables
    6: (0.76, 0.72, 0.66),   # building blocks
    7: (0.88, 0.24, 0.20),   # players
}
LIGHT = (0.38, 0.82, -0.43)  # sun: above, slightly left and in front (camera-yaw space)
_ln = math.sqrt(sum(c * c for c in LIGHT))
LIGHT = tuple(c / _ln for c in LIGHT)


def _basis(yaw: float, pitch: float):
    """Unity camera basis (left-handed, y up). Rotation in radians."""
    sy, cy, sp, cp = math.sin(yaw), math.cos(yaw), math.sin(pitch), math.cos(pitch)
    fwd = (sy * cp, -sp, cy * cp)
    right = (cy, 0.0, -sy)
    up = (sy * sp, cp, cy * sp)
    return fwd, right, up


def project(pos, cam_pos, cam_rot, fov: float, w: int, h: int):
    """World point -> (x, y_from_top, depth) in image pixels, or None if behind the camera."""
    if cam_pos is None or cam_rot is None:
        return None
    fwd, right, up = _basis(cam_rot[1], cam_rot[0])
    v = (pos[0] - cam_pos[0], pos[1] - cam_pos[1], pos[2] - cam_pos[2])
    z = sum(a * b for a, b in zip(v, fwd))
    if z <= 0.1:
        return None
    tan_v = math.tan(math.radians(fov) / 2)
    tan_h = tan_v * w / h
    x = sum(a * b for a, b in zip(v, right)) / z / tan_h
    y = sum(a * b for a, b in zip(v, up)) / z / tan_v
    return (x + 1) / 2 * w, (1 - y) / 2 * h, z


def _font(size: int):
    for name in ("segoeuib.ttf", "arialbd.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _box(a, r):
    """Sum over a (2r+1)^2 window, edges clipped. a: (h, w[, k])."""
    h, w = a.shape[:2]
    c = np.zeros((h + 1, w + 1) + a.shape[2:], a.dtype)
    c[1:, 1:] = a.cumsum(0).cumsum(1)
    y0 = np.clip(np.arange(h) - r, 0, h); y1 = np.clip(np.arange(h) + r + 1, 0, h)
    x0 = np.clip(np.arange(w) - r, 0, w); x1 = np.clip(np.arange(w) + r + 1, 0, w)
    return c[y1][:, x1] - c[y0][:, x1] - c[y1][:, x0] + c[y0][:, x0]


def render_hq(img: "CameraImage", far, fov, cam_pos, cam_rot, hour, tags, scale) -> bytes:
    w, h = img.w, img.h
    far = far or 250.0
    fov = fov or 65.0
    R = np.array(img.rays, dtype=np.int64).reshape(h, w)[::-1]          # row 0 = top
    valid = (R >= 0) & (R != SKY)
    mat = np.where(valid, R & 255, -1)
    align = ((R >> 8) & 63) / 63.0
    dist = np.where(valid, (R >> 16) / 1023.0 * far, 0.0)

    tan_v = math.tan(math.radians(fov) / 2)
    tan_h = tan_v * w / h
    u = ((np.arange(w) + 0.5) / w * 2 - 1) * tan_h
    v = (1 - (np.arange(h) + 0.5) / h * 2) * tan_v
    U, V = np.meshgrid(u, v)
    ln = np.sqrt(U * U + V * V + 1)
    D = np.stack([U / ln, V / ln, 1 / ln], -1)                           # unit view rays
    P = D * dist[..., None]

    # tilt direction: plane fit (PCA) over a 21x21 patch of the same material (depth is ~24cm steps,
    # so only the direction is trusted; how much a surface faces the camera comes from `alignment`)
    normals = np.zeros((h, w, 3))
    for m in np.unique(mat[mat >= 0]):
        M = (mat == m).astype(np.float64)
        cnt = _box(M, 10)
        Pm = P * M[..., None]
        s1 = _box(Pm, 10)
        outer = (Pm[..., :, None] * P[..., None, :])
        s2 = _box(outer.reshape(h, w, 9), 10).reshape(h, w, 3, 3)
        ok = (M > 0) & (cnt >= 6)
        c = cnt[ok][:, None, None]
        mean = s1[ok] / c[:, :, 0]
        cov = s2[ok] / c - mean[:, :, None] * mean[:, None, :]
        _, vec = np.linalg.eigh(cov)
        normals[ok] = vec[:, :, 0]
    flip = (normals * D).sum(-1) > 0
    normals[flip] *= -1
    has_n = np.abs(normals).sum(-1) > 0
    # rebuild: facing part from the server's alignment, tangential direction from the fit
    tang = normals[..., :2]
    tl = np.linalg.norm(tang, axis=-1, keepdims=True)
    tdir = np.where(tl > 1e-6, tang / np.maximum(tl, 1e-6), 0.0)
    # average the direction over a wide area of the same material so it can't flip between depth steps
    sm = np.zeros_like(tdir)
    for m in np.unique(mat[mat >= 0]):
        M = (mat == m).astype(np.float64)
        acc = _box(tdir * M[..., None], 14)
        sm = np.where((M > 0)[..., None], acc, sm)
    sl = np.linalg.norm(sm, axis=-1, keepdims=True)
    tdir = np.where(sl > 1e-6, sm / np.maximum(sl, 1e-6), tdir)
    face = align
    side = np.sqrt(np.clip(1 - face * face, 0, 1))
    rebuilt = np.concatenate([tdir * side[..., None], -face[..., None]], -1)
    rl = np.linalg.norm(rebuilt, axis=-1, keepdims=True)
    normals = np.where(has_n[..., None] & (rl > 1e-6), rebuilt / np.maximum(rl, 1e-6), normals)

    pitch = cam_rot[0] if cam_rot else 0.0
    cp, sp = math.cos(pitch), math.sin(pitch)

    def to_cam(vx, vy, vz):  # yaw-space vector -> camera space (undo pitch)
        return np.array([vx, vy * cp - vz * sp, vy * sp + vz * cp])

    up = to_cam(0, 1, 0)
    sun = to_cam(-0.42, 0.80, -0.43)
    sun /= np.linalg.norm(sun)
    ndu = normals @ up
    lam = np.clip(normals @ sun, 0, None)
    shade = np.where(has_n, 0.36 + 0.18 * ndu + 0.45 * lam + 0.22 * align, 0.35 + 0.5 * align)
    night = hour is not None and (hour < 6.5 or hour > 19.5)
    shade = np.clip(shade, 0.18, 1.15) * (0.45 if night else 1.0)

    # outlines at depth jumps / material changes
    edge = np.zeros((h, w), bool)
    for dy, dx in ((0, 1), (1, 0)):
        a_, b_ = (slice(0, h - dy), slice(0, w - dx)), (slice(dy, h), slice(dx, w))
        jump = (valid[a_] != valid[b_]) | (mat[a_] != mat[b_]) | \
               (np.abs(dist[a_] - dist[b_]) > 0.6 + 0.05 * np.minimum(dist[a_], dist[b_]))
        jump &= valid[a_] | valid[b_]
        edge[a_] |= jump & valid[a_]
        edge[b_] |= jump & valid[b_]
    shade = np.where(edge, shade * 0.62, shade)

    base = np.array([NICE.get(k, NICE[3]) for k in range(8)])
    col = base[np.clip(mat, 0, 7) % 8] * shade[..., None] * 255

    horizon = np.array((40, 52, 78) if night else (196, 214, 232), float)
    zenith = np.array((12, 18, 36) if night else (120, 166, 220), float)
    world_y = D[..., 1] * cp + D[..., 2] * sp       # ray elevation (approx)
    t = np.clip(world_y * 2.2 + 0.1, 0, 1)[..., None]
    sky = horizon + (zenith - horizon) * t
    fog = (np.clip(dist / far, 0, 1) ** 1.3 * 0.75)[..., None]
    col = col * (1 - fog) + horizon * fog
    out = np.where(valid[..., None], col, np.where((R < 0)[..., None], sky / 3, sky))
    small = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")
    big = small.resize((w * scale, h * scale), Image.LANCZOS)

    if tags:
        big = draw_tags(big, tags, cam_pos, cam_rot, fov, w, h, scale, valid, dist)

    buf = io.BytesIO()
    big.save(buf, "PNG")
    return buf.getvalue()


def draw_tags(big, tags, cam_pos, cam_rot, fov, w, h, scale, valid, dist):
    """Floating name tags (name + distance) over players. valid/dist: (h, w) top-down arrays."""
    draw = ImageDraw.Draw(big)
    font = _font(max(12, 5 * scale))
    th = getattr(font, "size", 12)
    for name, pos, head in tags:
        p = project((pos[0], pos[1] + head, pos[2]), cam_pos, cam_rot, fov, w, h)
        if not p:
            continue
        sx, sy, z = p[0] * scale, p[1] * scale, p[2]
        if not (0 <= sx < w * scale and 0 <= sy < h * scale):
            continue
        body = project(pos, cam_pos, cam_rot, fov, w, h)
        hidden = False
        if body and 0 <= int(body[0]) < w and 0 <= int(body[1]) < h:
            bx, by = int(body[0]), int(body[1])
            hidden = bool(valid[by, bx]) and dist[by, bx] < body[2] - 1.0
        label = f"{name} · {z:.0f}m" + (" (behind cover)" if hidden else "")
        tw = draw.textlength(label, font=font)
        bx0, by0 = sx - tw / 2 - 6, sy - th - 14
        draw.rounded_rectangle((bx0, by0, bx0 + tw + 12, by0 + th + 8), radius=5,
                               fill=(60, 60, 60) if hidden else (20, 20, 20), outline=(230, 60, 50))
        draw.polygon([(sx - 5, by0 + th + 8), (sx + 5, by0 + th + 8), (sx, by0 + th + 14)],
                     fill=(230, 60, 50))
        draw.text((bx0 + 6, by0 + 3), label, font=font, fill=(255, 255, 255))
    return big
