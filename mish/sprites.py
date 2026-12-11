"""Mascot sprites, geometry, and layered composition."""
from __future__ import annotations

import math
import random
import time
from PIL import Image, ImageChops, ImageDraw, ImageFilter
from collections import OrderedDict
from functools import lru_cache

from .eyes import EXPRESSIONS, GLYPHS, _mix, annoyance_tier, is_eye_shape_pinned
from .ui_primitives import (
    EYE_CY,
    EYE_GAP,
    EYE_PAD,
    NOTCH_BG,
    SHAPE_DIMS,
    _SS,
    _cache_put,
    _font,
    _measure,
    _runs,
    _squircle_points,
    get_theme,
)
from .win_utils import clamp, cursor_pos


def _gear_points(cx, cy, r_out, r_in, teeth=8):
    pts, step = [], 2 * math.pi / teeth
    for k in range(teeth):
        a = k * step
        for ang, rad in ((a - 0.36 * step, r_in), (a - 0.20 * step, r_out),
                         (a + 0.20 * step, r_out), (a + 0.36 * step, r_in)):
            pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    return pts


HALO_W, HALO_H = 110, 56                                          # tight inner bloom, clipped to the body


def _q(rgb):
    """Quantise a colour so sprite caches and the redraw signature stay stable while colours glide."""
    return tuple(min(255, int(round(v / 6.0)) * 6) for v in rgb)


def _mmss(secs: float) -> str:
    s = max(0, int(secs))
    return f"{s // 60:02d}:{s % 60:02d}"


class SpriteRenderer:
    """Draw mascot artwork and compose it onto the layered surface."""

    TEXT_COL, ISLAND_FONT_PX, LINE_H = (248, 250, 252), 13, 18

    _eye_cache, _body_cache = {}, {}

    _halo_cache, _status_cache, _gear_cache = OrderedDict(), OrderedDict(), OrderedDict()

    # ------------------------------------------------------------------ cached sprites
    def _eye_sprite(self, spec, rgb, scale=1.0):
        """Render one eye at the requested scale with 3x supersampling and cache the sprite."""
        key = (spec, rgb, scale)
        spr = self._eye_cache.get(key)
        if spr is not None:
            return spr
        kind, w, hb, eh, rad, top, bot, slant, px, py, side = spec
        S, pad = 3, math.ceil(EYE_PAD * scale)
        cw, chh = math.ceil(w * scale) + 2 * pad, math.ceil(hb * scale) + 2 * pad
        unit = S * scale
        W, H = cw * S, chh * S
        m = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(m)
        cx, cy, hw = W / 2.0, H / 2.0, w * unit / 2.0
        if kind == "dome":                                   # eh = dome height; flat bottom, round top
            dh = eh * unit
            bottom = cy + 6 * unit
            d.rounded_rectangle((cx - hw, bottom - dh, cx + hw - 1, bottom + dh - 1),
                                radius=min(rad * unit, hw, dh), fill=255)
            d.rectangle((0, bottom, W, H), fill=0)
        else:
            hh = eh * unit / 2.0
            box = (cx - hw, cy - hh, cx + hw - 1, cy + hh - 1)
            r = min(rad * unit, hw, hh)
            d.rounded_rectangle(box, radius=r, fill=255)
            if kind == "ring":
                t = 3 * unit
                if box[2] - box[0] >= 2 * t and box[3] - box[1] >= 2 * t:
                    d.rounded_rectangle((box[0] + t, box[1] + t, box[2] - t, box[3] - t),
                                        radius=max(0.0, r - t), fill=0)
                pr = 3.5 * unit
                qx, qy = cx + px * unit, cy + py * unit
                d.ellipse((qx - pr, qy - pr, qx + pr, qy + pr), fill=255)
            if top > 0 or slant:                             # eyelid: erase above a (possibly slanted) line
                yo = cy - hh + top * unit
                yl, yr = (yo - slant * unit, yo + slant * unit) if side == "l" else (yo + slant * unit, yo - slant * unit)
                d.polygon([(0, 0), (W, 0), (W, yr), (0, yl)], fill=0)
            if bot > 0:
                d.rectangle((0, cy + hh - bot * unit, W, H), fill=0)
        m = m.resize((cw, chh), Image.Resampling.LANCZOS)
        glow = Image.new("RGBA", (cw, chh), rgb + (255,))
        glow.putalpha(m.filter(ImageFilter.GaussianBlur(3 * scale)).point(lambda v: int(v * 0.5)))
        eye = Image.new("RGBA", (cw, chh), rgb + (255,))
        eye.putalpha(m)
        spr = Image.alpha_composite(glow, eye)
        if len(self._eye_cache) >= 400:
            self._eye_cache.pop(next(iter(self._eye_cache)))
        self._eye_cache[key] = spr
        return spr

    def _halo(self, rgb):
        hl = self._halo_cache.get(rgb)
        if hl is not None:
            self._halo_cache.move_to_end(rgb)
        else:
            g = ImageChops.invert(Image.radial_gradient("L")).resize((HALO_W, HALO_H), Image.Resampling.BILINEAR)
            g = g.point(lambda v: int(v * v / 255 * 0.16))
            hl = Image.new("RGBA", g.size, rgb + (255,))
            hl.putalpha(g)
            _cache_put(self._halo_cache, rgb, hl, 64)
        return hl

    def _body_sprite(self, breath):
        """Obsidian squircle for one breathing step: fill, 1px white rim at 18%, top specular.
        Returns (RGBA sprite, L mask), both BODY-sized + padding. Cached per breath level (7 entries)."""
        hit = self._body_cache.get(breath)
        if hit is not None:
            return hit
        S, pad = _SS, self.BODY_PAD
        x0, y0, x1, y1 = self.BODY_RECT
        bw, bh = x1 - x0 + 2 * pad, y1 - y0 + 2 * pad
        W, H = bw * S, bh * S
        k = 1.0 + breath * 0.005                                     # +-1.5% breathing scale
        a, b = (x1 - x0) / 2.0 * S * k, (y1 - y0) / 2.0 * S * k
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).polygon(_squircle_points(W / 2.0, H / 2.0, a, b), fill=255)
        # On this padded convex mask, intersecting the four corner shifts erodes one logical pixel.
        horizontal = ImageChops.darker(ImageChops.offset(mask, -S, 0), ImageChops.offset(mask, S, 0))
        inner = ImageChops.darker(ImageChops.offset(horizontal, 0, -S), ImageChops.offset(horizontal, 0, S))
        body = Image.new("RGBA", (W, H), NOTCH_BG + (255,))
        body.putalpha(mask)
        rim = Image.new("RGBA", (W, H), (255, 255, 255, 255))
        rim.putalpha(ImageChops.subtract(mask, inner).point(lambda v: int(v * 0.18)))
        grad = ImageChops.invert(Image.linear_gradient("L")).resize((W, 18 * S), Image.Resampling.BILINEAR)
        spec = Image.new("L", (W, H), 0)
        spec.paste(grad, (0, int(H / 2.0 - b)))
        spec = ImageChops.multiply(spec, inner).filter(ImageFilter.GaussianBlur(S))
        spec = ImageChops.multiply(spec, mask).point(lambda v: int(v * 0.16))
        hl = Image.new("RGBA", (W, H), (255, 255, 255, 255))
        hl.putalpha(spec)
        out = Image.alpha_composite(Image.alpha_composite(body, rim), hl)
        res = (out.resize((bw, bh), Image.Resampling.LANCZOS), mask.resize((bw, bh), Image.Resampling.LANCZOS))
        if len(self._body_cache) > 16:
            self._body_cache.clear()
        self._body_cache[breath] = res
        return res

    def _gear_sprite(self, rgb):
        spr = self._gear_cache.get(rgb)
        if spr is not None:
            self._gear_cache.move_to_end(rgb)
        else:
            S, N = _SS, 20
            lay = Image.new("RGBA", (N * S, N * S), (0, 0, 0, 0))
            d = ImageDraw.Draw(lay)
            c, col = N * S / 2.0, rgb + (200,)
            d.polygon(_gear_points(c, c, 9 * S, 6.6 * S), fill=col)
            d.ellipse((c - 6.8 * S, c - 6.8 * S, c + 6.8 * S, c + 6.8 * S), fill=col)
            d.ellipse((c - 2.6 * S, c - 2.6 * S, c + 2.6 * S, c + 2.6 * S), fill=(0, 0, 0, 0))
            spr = lay.resize((N, N), Image.Resampling.LANCZOS)
            _cache_put(self._gear_cache, rgb, spr, 16)
        return spr

    def _status_sprite(self, text, rgb):
        """Crisp status dot + clean text on the always-dark squircle body (no glow/shadow)."""
        key = (text, rgb)
        spr = self._status_cache.get(key)
        if spr is not None:
            self._status_cache.move_to_end(key)
            return spr
        S, px = _SS, 11
        f = _font(px)
        tw = _measure(text, px)
        cw, chh = int(tw + 12 + 28), 24
        x0, cy = (cw - (12 + tw)) / 2.0, chh / 2.0
        dc, tx = x0 + 3, x0 + 12
        lay = Image.new("RGBA", (cw * S, chh * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(lay)
        dot = ((dc - 3) * S, (cy - 3) * S, (dc + 3) * S, (cy + 3) * S)
        d.ellipse(dot, fill=rgb + (255,))
        fill = (226, 232, 240, 255)  # crisp light slate (#E2E8F0); change to (255, 255, 255, 255) for pure white
        try:
            d.text((tx * S, cy * S), text, font=f, fill=fill, anchor="lm")
        except Exception:
            d.text((tx * S, (cy - 7) * S), text, font=f, fill=fill)
        spr = lay.resize((cw, chh), Image.Resampling.LANCZOS)
        _cache_put(self._status_cache, key, spr, 32)
        return spr

    def _mini_eyes(self, layer, cx, cy, scale):
        """Composite the live eye sprites at notch scale, including their gaze and expression offsets."""
        st = self._st
        if not st:
            return
        for spec, eye_x, eye_y in st["eyes"]:
            sprite = self._eye_sprite(spec, st["rgb"], scale)
            x = round(cx + (eye_x - self.FACE_CENTER[0]) * scale - sprite.width / 2)
            y = round(cy + (eye_y - EYE_CY) * scale - sprite.height / 2)
            layer.alpha_composite(sprite, (x, y))

    @staticmethod
    @lru_cache(maxsize=32)
    def _sleep_mask_sprite(w, h, rgb, mode):
        """Cache the contoured mask at native size after supersampling."""
        S = _SS
        layer = Image.new("RGBA", (w * S, h * S))
        draw = ImageDraw.Draw(layer)
        W, H = layer.size

        # Fade the strap away from the sides of the mask.
        strap = tuple(round(c) for c in _mix((28, 32, 44), rgb, 0.15))
        span = max(1, round(W * 0.16))
        for x in range(span):
            color = strap + (round(180 * x / span),)
            draw.line((x, H * 0.44, x, H * 0.61), fill=color)
            draw.line((W - 1 - x, H * 0.44, W - 1 - x, H * 0.61), fill=color)

        # Bézier segments shape the top edge, eye cups, and bridge notch.
        start = (0.09, 0.51)
        segments = (
            ((0.08, 0.19), (0.22, 0.08), (0.38, 0.16)),
            ((0.46, 0.20), (0.54, 0.20), (0.62, 0.16)),
            ((0.78, 0.08), (0.92, 0.19), (0.91, 0.51)),
            ((0.91, 0.80), (0.78, 0.94), (0.65, 0.86)),
            ((0.56, 0.83), (0.55, 0.72), (0.50, 0.72)),
            ((0.45, 0.72), (0.44, 0.83), (0.35, 0.86)),
            ((0.22, 0.94), (0.09, 0.80), start),
        )
        outline = [(start[0] * W, start[1] * H)]
        a = start
        for b, c, d in segments:
            for step in range(1, 9):
                t = step / 8
                s = 1 - t
                x = s ** 3 * a[0] + 3 * s * s * t * b[0] + 3 * s * t * t * c[0] + t ** 3 * d[0]
                y = s ** 3 * a[1] + 3 * s * s * t * b[1] + 3 * s * t * t * c[1] + t ** 3 * d[1]
                outline.append((x * W, y * H))
            a = d
        draw.polygon(outline, fill=(22, 25, 34, 255))
        rim = tuple(round(c) for c in _mix((59, 63, 80), rgb, 0.35)) + (255,)
        rim_px = 1.5 if mode == "float" else 0.75
        draw.line(outline, fill=rim, width=round(rim_px * S), joint="curve")
        return layer.resize((w, h), Image.Resampling.LANCZOS)

    @classmethod
    @lru_cache(maxsize=32)
    def _faded_sleep_mask(cls, w, h, rgb, mode, alpha):
        sprite = cls._sleep_mask_sprite(w, h, rgb, mode).copy()
        sprite.putalpha(sprite.getchannel("A").point(lambda v: round(v * alpha)))
        return sprite

    def _draw_sleep_mask(self, layer, cx, cy, scale, mode):
        st = self._st
        if not st or st["mask"] is None:
            return
        offset, alpha, _phase = st["mask"]
        if alpha == 0:
            return
        w, h = (round(size * scale) for size in self.SLEEP_MASK_SIZE)
        args = (w, h, st["mask_rgb"], mode)
        sprite = self._sleep_mask_sprite(*args) if alpha == 1 else self._faded_sleep_mask(*args, alpha)
        y = cy + (offset + st["mask_bob"]) * scale
        layer.alpha_composite(sprite, (round(cx - w / 2), round(y - h / 2)))

    def _frame_buffer(self, name, w, h):
        """Reuse a transparent layer at the current native dimensions."""
        layer = self._frame_buffers.get(name)
        if layer is None or layer.size != (w, h):
            layer = self._frame_buffers[name] = Image.new("RGBA", (w, h))
        else:
            layer.paste((0, 0, 0, 0), (0, 0, w, h))
        return layer

    # ------------------------------------------------------------------ visual state (cheap; drives the redraw signature)
    def _status(self):
        m = self.mish
        if m.strike_mode:
            return "strike", (244, 63, 94)
        if self.is_sleeping:
            return "sleeping", (148, 163, 184)
        if self.is_scared or self.is_dizzy:
            return "alert", (251, 191, 36)
        if m.thinking_visible:
            return "thinking", (255, 255, 255)
        if self.is_listening:
            return "listening", (255, 255, 255)
        phase, paused, remaining = m._timer_snapshot()
        if paused > 0:
            return f"paused {_mmss(paused)}", (56, 189, 248)
        if phase == "work" and remaining > 0:
            return f"focus {_mmss(remaining)}", (52, 211, 153)
        if phase == "break" and remaining > 0:
            return f"break {_mmss(remaining)}", (56, 189, 248)
        return "idle", (255, 255, 255)

    def _in_dock_band(self, wx: float) -> bool:
        l, _, r, _ = self._monitor_rect()
        return abs((wx + self.FACE_CENTER[0]) - (l + r) / 2.0) <= 180

    def _hover(self, pointer) -> bool:
        if pointer is None:
            return False
        x, y = pointer
        x0, y0, x1, y1 = self.visible_bounds()
        pad = 2 if self.docked() else 0
        return x0 - pad <= x < x1 + pad and y0 - pad <= y < y1 + pad

    def _visual_state(self, now, pointer, profile_mood: tuple[str, int] | None = None):
        if profile_mood is None:
            profile_mood = self._eye_profile_mood()
        profile, annoyance = profile_mood
        e, p = self.eyes, self.eyes.p
        mask = e.mask_spec(now)
        masked = mask is not None and mask[2] == "sleeping"
        ex = EXPRESSIONS[e.active]
        shape = self._effective_eye_shape(profile_mood)
        w, hb, rad = SHAPE_DIMS[shape]
        sc, blink, hs = hb / 12.0, e.blink_amt, p["h"]
        pulse = 1 if (now < e.talk_until and math.sin(now * 16.0) > 0.4) else 0
        gx = clamp(e.gaze[0] + p["gx"] + e.inertia[0], -4, 4)
        gy = clamp(e.gaze[1] + p["gy"] + e.inertia[1], -3, 3)
        jx = jy = 0
        if ex.get("jitter"):
            jx, jy = random.choice((-1, 0, 1)), random.choice((-1, 0, 1))
        elif ex.get("shake"):
            jy = random.choice((-1, 0, 1))
        ring = p["ring"] > 0.5
        gox, goy = (0, 0) if ring else (int(round(gx * 1.6)), int(round(gy * 1.5)))
        eyes = []
        for side, sgn in (() if masked else (("l", -1), ("r", 1))):
            cx = int(round(120 + sgn * (EYE_GAP / 2.0 + w / 2.0) + gox + jx))
            cy = EYE_CY + goy + jy
            scale = (0.62 if side == "l" else 1.05) if e.active == "thinking" else 1.0
            eh = max(4, int(round(hb * scale * hs)))
            if p["arc_" + side] > 0.5:                                   # happy / laugh / love: dome
                dh = 1.5 if blink > 0.5 else (6 + p["amp"] * 1.5) * hb / 28.0
                spec = ("dome", w, hb, round(dh * 2) / 2, rad, 0, 0, 0, 0, 0, side)
                cy += 2 * pulse
            else:
                half = eh / 2.0 - 1.2
                top, bot = p["top_" + side] * sc, p["bot_" + side] * sc + (3 * pulse if blink < 0.3 else 0)
                top = min(half, max(top, top + (half - top) * blink))
                bot = min(half, max(bot, bot + (half - bot) * blink))
                slant = p["sl_" + side] * sc * (1 - blink)
                pxo = pyo = 0
                if ring:
                    mx, my = max(0.0, w / 2.0 - 6.5), max(0.0, eh / 2.0 - 6.5)
                    if ex.get("orbit"):
                        a = e.orbit * (1 if side == "l" else -1)
                        pxo, pyo = math.cos(a) * mx, math.sin(a) * my
                    elif ex.get("jitter"):
                        pxo, pyo = random.uniform(-1, 1) * mx, random.uniform(-1, 1) * my
                    else:
                        pxo, pyo = clamp(gx * 0.5, -mx, mx), clamp(gy * 0.8, -my, my)
                spec = ("ring" if ring else "cap", w, hb, eh, rad, round(top * 2) / 2, round(bot * 2) / 2,
                        round(slant * 2) / 2, int(round(pxo)), int(round(pyo)), side)
            eyes.append((spec, cx, cy))
        rgb = e.base_rgb if masked or e.color == e.base_rgb else _q(e.color)
        mask_rgb = _q(e.base_rgb) if mask else None
        mask_bob = e.mask_bob(now) if masked else 0.0
        status = self._status()
        st = dict(
            eyes=tuple(eyes), rgb=rgb, status=status, hover=self._hover(pointer),
            emote=(e.emote, 1 if int(now * 5) % 2 else 0) if (not masked and e.emote and now < e.emote_until) else None,
            zzz=int(round(math.sin(now * 2.2) * 2)) if masked else None,
            mask=mask, mask_rgb=mask_rgb, mask_bob=mask_bob, shape=shape,
            breath=int(round(math.sin(now * (0.7 if self.is_sleeping else 1.15)) * 3)),   # -3..3 -> +-1.5%
        )
        st["mini"] = (st["eyes"], shape, profile, annoyance_tier(annoyance), e.active, rgb, status, st["hover"],
                      mask, mask_rgb, mask_bob)
        return st

    def render_16bit_eyes(self, *, present: bool = True):
        now = time.time()
        if self.settings["theme"] == "auto" and now - self._last_sys_check > 2.5:
            self._last_sys_check = now
            if get_theme("auto")["name"] != self.theme["name"]:
                self.apply_theme()
        pointer = cursor_pos()
        if self.docked():
            left, top, right, bottom = self.visible_bounds()
            face = ((left + right) // 2, (top + bottom) // 2)
        else:
            wx, wy = self._win_xy()
            face = (wx + self.FACE_CENTER[0], wy + self.FACE_CENTER[1])
        inertia = (0.0, 0.0) if self.is_sleeping else (
            clamp(-self.vel_x * 0.12, -4, 4), clamp(-self.vel_y * 0.12, -3, 3))
        profile_mood = self._eye_profile_mood()
        profile, annoyance = profile_mood
        self.eyes.update(now, {
            "strike": self.mish.strike_mode, "sleeping": self.is_sleeping, "scared": self.is_scared,
            "dizzy": self.is_dizzy, "held": self.is_held, "thinking": self.mish.thinking_visible,
            "listening": self.is_listening, "focus": self.mish.in_focus(), "idle_t": self.idle_t,
            "profile": profile, "annoyance": annoyance, "mood_tier": annoyance_tier(annoyance),
            "shape_pinned": is_eye_shape_pinned(self.settings["shape"]),
            "pointer": pointer, "face": face, "inertia": inertia,
        })
        st = self._visual_state(now, pointer, profile_mood)
        self._st = st
        if not present:
            return
        if self._mode == "handle" and not self._anim_on and st["hover"] != self._notch_wide:
            self._notch_wide = st["hover"]
            self._morph("handle", 0.22)
        self.draw_cells(st)

    def draw_cells(self, st):
        """Present changed artwork when a morph/tuck animation does not own the surface."""
        if self._anim_on:
            return
        key = (self._mode, st["mini"]) if self.docked() else (self._mode, tuple(st.values()))
        if key == self._last_cells and not self._dirty:
            return
        self._dirty = True
        self._compose()
        if self._apply():
            self._last_cells, self._dirty = key, False

    # ------------------------------------------------------------------ layers (each returns a w x h RGBA)
    def _draw_body(self, w, h):
        st = self._st
        lay = self._frame_buffer("body", w, h)
        if not st:
            return lay
        ox, oy = (w - self.SIZE[0]) // 2, (h - self.SIZE[1]) // 2
        rgb = st["rgb"]

        body, bmask = self._body_sprite(st["breath"])
        bx, by = ox + self.BODY_RECT[0] - self.BODY_PAD, oy + self.BODY_RECT[1] - self.BODY_PAD
        lay.alpha_composite(body, (bx, by))

        el = self._frame_buffer("face", *bmask.size)
        fx, fy = ox - bx, oy - by
        if st["eyes"]:
            el.alpha_composite(self._halo(rgb), (fx + 120 - HALO_W // 2, fy + EYE_CY - HALO_H // 2))
        for spec, cx, cy in st["eyes"]:
            spr = self._eye_sprite(spec, rgb)
            el.alpha_composite(spr, (fx + cx - spr.width // 2, fy + cy - spr.height // 2))
        if st["emote"]:
            name, bounce = st["emote"]
            spec, ecx, ecy = st["eyes"][1]
            ed = ImageDraw.Draw(el)
            gcol = ((255, 122, 200) if name == "heart" else rgb) + (255,)
            gx0, gy0 = fx + ecx + spec[1] // 2 + 10, fy + ecy - spec[2] // 2 - 4 + bounce * 2
            for r, row in enumerate(GLYPHS[name]):
                for c, ch in enumerate(row):
                    if ch == "#":
                        ed.rectangle((gx0 + c * 3, gy0 + r * 3, gx0 + c * 3 + 2, gy0 + r * 3 + 2), fill=gcol)
        self._draw_sleep_mask(el, fx + self.FACE_CENTER[0], fy + EYE_CY, 1.0, "float")
        el.putalpha(ImageChops.multiply(el.getchannel("A"), bmask))
        lay.alpha_composite(el, (bx, by))

        if st["zzz"] is not None:
            lay.alpha_composite(self._zzz_sprite(), (ox + 172, oy + 2 + st["zzz"]))
        text, scol = st["status"]
        spr = self._status_sprite(text, scol)
        lay.alpha_composite(spr, (ox + 120 - spr.width // 2, oy + 73 - spr.height // 2))
        if st["hover"] and text != "sleeping":
            lay.alpha_composite(self._gear_sprite(rgb), (ox + self.GEAR_RECT[0], oy + self.GEAR_RECT[1]))
        return lay

    @staticmethod
    @lru_cache(maxsize=1)
    def _zzz_sprite():
        S = _SS
        layer = Image.new("RGBA", (44 * S, 36 * S))
        draw = ImageDraw.Draw(layer)
        draw.text((2 * S, 14 * S), "Z", font=_font(16), fill=(148, 163, 184, 255))
        draw.text((22 * S, 2 * S), "z", font=_font(11), fill=(148, 163, 184, 255))
        return layer.resize((44, 36), Image.Resampling.LANCZOS)

    @staticmethod
    @lru_cache(maxsize=64)
    def _handle_label(text):
        S, h = _SS, 18
        font = _font(11)
        w = math.ceil(font.getlength(text) / S) + 6
        layer = Image.new("RGBA", (w * S, h * S))
        ImageDraw.Draw(layer).text((w * S / 2, h * S / 2), text, font=font,
                                   fill=(226, 232, 240, 255), anchor="mm")
        return layer.resize((w, h), Image.Resampling.LANCZOS)

    @staticmethod
    @lru_cache(maxsize=16)
    def _handle_dot(rgb):
        S, size = _SS, 18
        box = (6 * S, 6 * S, 12 * S, 12 * S)
        dot = Image.new("RGBA", (size * S, size * S))
        ImageDraw.Draw(dot).ellipse(box, fill=rgb + (255,))
        dot = dot.filter(ImageFilter.GaussianBlur(3 * S))
        dot.putalpha(dot.getchannel("A").point(lambda v: min(255, v * 2)))
        ImageDraw.Draw(dot).ellipse(box, fill=rgb + (255,))
        return dot.resize((size, size), Image.Resampling.LANCZOS)

    def _draw_handle(self, w, h):
        layer = self._frame_buffer("handle", w, h)
        st = self._st
        if st:
            text, scol = st["status"]
            self._mini_eyes(layer, 24, h / 2, self.HANDLE_EYE_SCALE)
            self._draw_sleep_mask(layer, 24, h / 2, self.HANDLE_EYE_SCALE, "handle")
            label = self._handle_label(text)
            layer.alpha_composite(label, ((w - label.width) // 2, (h - label.height) // 2))
            dot = self._handle_dot(scol)
            layer.alpha_composite(dot, (w - 16 - dot.width // 2, (h - dot.height) // 2))
        return layer

    @staticmethod
    @lru_cache(maxsize=8)
    def _island_chrome(w, h, tx, lines, rgb):
        S = _SS
        layer = Image.new("RGBA", (w * S, h * S))
        draw = ImageDraw.Draw(layer)
        sx = 44 * S
        draw.rounded_rectangle((sx, 14 * S, sx + 1.5 * S, (h - 14) * S), radius=S / 2,
                               fill=rgb + (110,))
        line_h = SpriteRenderer.LINE_H
        ty = (h - len(lines) * line_h) / 2
        px = SpriteRenderer.ISLAND_FONT_PX
        for i, line in enumerate(lines):
            x, y = tx, ty + i * line_h
            for emoji, run in _runs(line):
                font = _font(px, emoji) or _font(px)
                try:
                    if emoji:
                        draw.text((x * S, y * S), run, font=font, embedded_color=True)
                    else:
                        draw.text((x * S, y * S), run, font=font, fill=SpriteRenderer.TEXT_COL + (255,))
                except Exception:
                    pass
                x += font.getlength(run) / S
        return layer.resize((w, h), Image.Resampling.LANCZOS)

    def _island_sprite(self, isl):
        """Cache a complete island at its natural size for motion and steady frames."""
        st = self._st
        iw, ih = isl["w"], isl["h"]
        rgb = st["rgb"] if st else (255, 255, 255)
        features = (st["eyes"], st["mask"], st["mask_rgb"], st["mask_bob"]) if st else None
        key = (iw, ih, isl["tx"], tuple(isl["lines"]), rgb, features)
        sprite = self._isl_cache.get(key)
        if sprite is not None:
            self._isl_cache.move_to_end(key)
            return sprite

        sprite = Image.new("RGBA", (iw, ih))
        self._mini_eyes(sprite, 25, ih / 2, self.ISLAND_EYE_SCALE)
        self._draw_sleep_mask(sprite, 25, ih / 2, self.ISLAND_EYE_SCALE, "island")
        sprite.alpha_composite(self._island_chrome(iw, ih, isl["tx"], tuple(isl["lines"]), rgb))
        _cache_put(self._isl_cache, key, sprite, 8)
        return sprite

    def _draw_island(self, w, h):
        layer = self._frame_buffer("island", w, h)
        if self._isl:
            sprite = self._island_sprite(self._isl)
            layer.alpha_composite(sprite, ((w - sprite.width) // 2, (h - sprite.height) // 2))
        return layer

    def _shell(self, w, h, g, scale=_SS):
        """Return the rounded shell and its alpha mask, caching full-quality geometry."""
        S = scale
        radius, flat = round(g["r"], 1), round(clamp(g["flat"], 0.0, 1.0), 2)
        key = (w, h, radius, flat)
        if S == _SS:
            cached = self._shell_cache.get(key)
            if cached is not None:
                self._shell_cache.move_to_end(key)
                return cached

        W, H = w * S, h * S
        top = -flat * 2 * radius * S                                # push rounding off the top edge
        rad = max(0.0, min(radius * S, (W - 1) / 2.0, (H - 1 - top) / 2.0))
        box = (0, top, W - 1, H - 1)
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).rounded_rectangle(box, radius=rad, fill=255)
        shell = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(shell).rounded_rectangle(box, radius=rad, fill=NOTCH_BG + (255,),
                                                outline=(255, 255, 255, 46), width=S)
        sprites = (shell.resize((w, h), Image.Resampling.LANCZOS),
                   mask.resize((w, h), Image.Resampling.LANCZOS))
        if S == _SS:
            _cache_put(self._shell_cache, key, sprites, 10)
        return sprites

    def _compose_transition(self, canvas_size, g, artwork, *, shell_scale=_SS, body_mix=0.0):
        """Upload a frame clipped to the changing silhouette in a fixed canvas."""
        px, py, right, bottom = self._pill_rect(canvas_size, g)
        w, h = right - px, bottom - py
        name = "dock" if canvas_size == self.DOCK_CANVAS else "transition"
        out = self._frame_buffer(name, *canvas_size)
        if artwork == "body" and body_mix >= 1.0:
            # Place the complete native sprite, including antialiasing and sleep effects.
            bx, by, _, _ = self.BODY_RECT
            out.paste(self._draw_body(*self.SIZE), (px - bx, py - by))
        else:
            shell, mask = self._shell(w, h, g, shell_scale)
            if artwork == "body":
                body = self._draw_body(*self.SIZE).resize(
                    (w, h), Image.Resampling.LANCZOS, box=self.BODY_RECT)
                layer = body.copy()
            elif artwork == "island":
                layer = self._draw_island(w, h)
            else:
                layer = self._draw_handle(w, h)
            layer.putalpha(ImageChops.multiply(layer.getchannel("A"), mask))
            if artwork == "body":
                # Blend the rounded shell into the scaled native squircle near the handoff.
                shape = Image.alpha_composite(shell, layer)
                shape = Image.blend(shape, body, body_mix)
                out.paste(shape, (px, py))
            else:
                out.alpha_composite(shell, (px, py))
                out.alpha_composite(layer, (px, py))
        self._sf.upload(out)
        self._frame_ready = True

    def _compose(self, *, shell_scale=_SS):
        if self.docked():
            self._compose_transition(self.DOCK_CANVAS, self._g, self._dock_view, shell_scale=shell_scale)
        else:
            self._sf.upload(self._draw_body(*self.SIZE))
            self._frame_ready = True
