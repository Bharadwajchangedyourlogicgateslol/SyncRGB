from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Optional, Tuple

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


@dataclass(frozen=True)
class ColorConfig:
    mode: str = "vibrant"
    crop_ratio: float = 0.12
    step: int = 0
    saturation: float = 1.45
    tonemap_gain: float = 1.6
    gamma: float = 0.90
    dark_threshold: float = 10.0
    normalize: bool = False
    response_tau: float = 0.08
    led_gamma: Optional[float] = None


def parse_hex_color(value: str) -> Tuple[int, int, int]:
    match = _HEX_RE.match(value.strip())
    if not match:
        raise ValueError(f"Expected 6-digit hex color (e.g. '#00c8ff'), got: {value!r}")
    h = match.group(1)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _compute_stride(height: int, configured_step: int) -> int:
    if configured_step > 0:
        return max(1, int(configured_step))
    return max(8, min(64, int(round(height / 45.0))))


class ColorPipeline:
    def __init__(self, config: Optional[ColorConfig] = None):
        import numpy as np

        self._np = np
        self.cfg = config or ColorConfig()
        self._hist_ema = None
        self._smooth_r: Optional[float] = None
        self._smooth_g: Optional[float] = None
        self._smooth_b: Optional[float] = None
        self._last_time: Optional[float] = None

    def _effective_led_gamma(self) -> float:
        if self.cfg.led_gamma is not None:
            return max(0.1, float(self.cfg.led_gamma))
        return 1.0 if self.cfg.mode == "v0" else 1.25

    def _extract_vibrant(self, px) -> Tuple[float, float, float]:
        np = self._np
        if px.size == 0:
            return (0.0, 0.0, 0.0)

        r, g, b = px[:, 0], px[:, 1], px[:, 2]
        mx = np.maximum(np.maximum(r, g), b)
        mn = np.minimum(np.minimum(r, g), b)
        chroma = mx - mn
        scene_v = float(np.mean(mx))

        if self.cfg.mode == "v0":
            mask = (chroma >= 14.0) & (mx >= 18.0)
            if np.count_nonzero(mask) < max(3, len(px) // 80):
                self._hist_ema = None
                return float(np.mean(r)), float(np.mean(g)), float(np.mean(b))
            cr, cg, cb = r[mask], g[mask], b[mask]
            cc, cmx = chroma[mask], mx[mask]
            weights = cc * (0.35 + 0.65 * (cmx / 255.0))
        else:
            rel_sat = chroma / np.maximum(mx, 1.0)
            mask = (chroma >= 18.0) & (mx >= 18.0) & (rel_sat >= 0.12)
            if np.count_nonzero(mask) < max(3, len(px) // 80):
                self._hist_ema = None
                return float(np.mean(r)), float(np.mean(g)), float(np.mean(b))
            cr, cg, cb = r[mask], g[mask], b[mask]
            cc, cmx, crs = chroma[mask], mx[mask], rel_sat[mask]
            weights = cc * (0.30 + 0.70 * crs) * (0.35 + 0.65 * (cmx / 255.0))

        hue = np.zeros_like(cc)
        m_r = cmx == cr
        m_g = (~m_r) & (cmx == cg)
        m_b = (~m_r) & (~m_g)
        hue[m_r] = ((cg[m_r] - cb[m_r]) / cc[m_r]) % 6.0
        hue[m_g] = ((cb[m_g] - cr[m_g]) / cc[m_g]) + 2.0
        hue[m_b] = ((cr[m_b] - cg[m_b]) / cc[m_b]) + 4.0

        bins = 18
        bin_idx = np.clip((hue * (bins / 6.0)).astype(np.int32), 0, bins - 1)

        hist = np.bincount(bin_idx, weights=weights, minlength=bins).astype(np.float32)
        hist_sum = float(np.sum(hist))
        if hist_sum <= 1e-6:
            return float(np.mean(r)), float(np.mean(g)), float(np.mean(b))

        norm_hist = hist / hist_sum
        self._hist_ema = (
            norm_hist if self._hist_ema is None else (0.45 * norm_hist + 0.55 * self._hist_ema)
        )

        win = int(np.argmax(self._hist_ema))
        diff = np.abs(bin_idx - win)
        near = (diff <= 1) | (diff >= bins - 1)
        w_near = weights[near]
        w_sum = float(np.sum(w_near))

        if w_sum <= 1e-6:
            win = int(np.argmax(hist))
            diff = np.abs(bin_idx - win)
            near = (diff <= 1) | (diff >= bins - 1)
            w_near = weights[near]
            w_sum = float(np.sum(w_near))

        vr = float(np.sum(cr[near] * w_near) / w_sum)
        vg = float(np.sum(cg[near] * w_near) / w_sum)
        vb = float(np.sum(cb[near] * w_near) / w_sum)

        vib_v = max(vr, vg, vb, 1.0)
        target_v = 0.30 * scene_v + 0.70 * vib_v
        scale = target_v / vib_v
        return vr * scale, vg * scale, vb * scale

    def _boost_float(self, r: float, g: float, b: float) -> Tuple[float, float, float]:
        max_val = max(r, g, b)
        if max_val <= 1e-6:
            return (0.0, 0.0, 0.0)

        dt = max(0.0, self.cfg.dark_threshold)
        if dt > 0.0:
            fade_low, fade_high = dt * 0.5, dt * 1.5
            if max_val <= fade_low:
                return (0.0, 0.0, 0.0)
            gate = 1.0 if max_val >= fade_high else (max_val - fade_low) / (fade_high - fade_low)
        else:
            gate = 1.0

        inv = 1.0 / max_val
        nr, ng, nb = r * inv, g * inv, b * inv
        min_val = min(nr, ng, nb)

        sat_target = max(0.0, self.cfg.saturation)
        if self.cfg.mode == "v0":
            eff_sat = sat_target
        else:
            rel_sat = 1.0 - min_val
            sat_blend = min(1.0, max(0.0, (rel_sat - 0.08) / 0.14))
            eff_sat = 1.0 + (sat_target - 1.0) * sat_blend

        sr = max(0.0, (nr - min_val) * eff_sat + min_val)
        sg = max(0.0, (ng - min_val) * eff_sat + min_val)
        sb = max(0.0, (nb - min_val) * eff_sat + min_val)

        sat_max = max(sr, sg, sb, 1e-6)
        sr /= sat_max
        sg /= sat_max
        sb /= sat_max

        if self.cfg.normalize:
            scale = gate
        else:
            v = min(1.0, max_val / 255.0)
            u = v ** max(0.1, self.cfg.gamma)
            k = max(0.0, self.cfg.tonemap_gain)
            scale = ((u * (1.0 + k)) / (1.0 + k * u)) * gate

        lg = self._effective_led_gamma()
        or_ = min(1.0, max(0.0, sr * scale))
        og_ = min(1.0, max(0.0, sg * scale))
        ob_ = min(1.0, max(0.0, sb * scale))
        if lg != 1.0:
            return (or_ ** lg) * 255.0, (og_ ** lg) * 255.0, (ob_ ** lg) * 255.0
        return or_ * 255.0, og_ * 255.0, ob_ * 255.0

    def process_frame(self, frame, *, channel_order: str, now: float) -> Tuple[int, int, int]:
        height, width = frame.shape[:2]
        crop_y = int(height * max(0.0, min(0.45, self.cfg.crop_ratio)))
        crop_x = int(width * 0.05)
        y0, y1 = (crop_y, height - crop_y) if crop_y * 2 < height else (0, height)
        x0, x1 = (crop_x, width - crop_x) if crop_x * 2 < width else (0, width)
        stride = _compute_stride(height, self.cfg.step)

        region = frame[y0:y1:stride, x0:x1:stride, :3]
        if channel_order in ("BGRA", "BGR"):
            region = region[:, :, ::-1]
        px = region.reshape(-1, 3).astype(self._np.float32, copy=False)

        if self.cfg.mode == "average":
            avg = self._np.mean(px, axis=0) if px.size else (0.0, 0.0, 0.0)
            raw_r, raw_g, raw_b = float(avg[0]), float(avg[1]), float(avg[2])
        else:
            raw_r, raw_g, raw_b = self._extract_vibrant(px)

        tr, tg, tb = self._boost_float(raw_r, raw_g, raw_b)
        if self._smooth_r is None or self._last_time is None:
            self._smooth_r, self._smooth_g, self._smooth_b = tr, tg, tb
            self._last_time = now
        else:
            dt = max(1e-4, min(0.25, now - self._last_time))
            self._last_time = now
            tau = max(0.0, self.cfg.response_tau)
            alpha = 1.0 if tau <= 0.0 else (1.0 - math.exp(-dt / tau))
            self._smooth_r += alpha * (tr - self._smooth_r)
            self._smooth_g += alpha * (tg - self._smooth_g)
            self._smooth_b += alpha * (tb - self._smooth_b)

        return (
            0 if self._smooth_r < 0.5 else min(255, int(round(self._smooth_r))),
            0 if self._smooth_g < 0.5 else min(255, int(round(self._smooth_g))),
            0 if self._smooth_b < 0.5 else min(255, int(round(self._smooth_b))),
        )


class Grid2DPipeline:
    def __init__(self, rows: int, cols: int, config: Optional[ColorConfig] = None, *, reverse: bool = False):
        import numpy as np

        self._np = np
        self.rows = max(1, min(16, int(rows)))
        self.cols = max(1, min(490, int(cols)))
        self.cfg = config or ColorConfig()
        self.reverse = reverse
        self._smooth = None
        self._last_time: Optional[float] = None

    def _effective_led_gamma(self) -> float:
        if self.cfg.led_gamma is not None:
            return max(0.1, float(self.cfg.led_gamma))
        return 1.0 if self.cfg.mode == "v0" else 1.25

    def process_frame(self, frame, *, channel_order: str, now: float):
        np = self._np
        height, width = frame.shape[:2]
        crop_y = int(height * max(0.0, min(0.40, self.cfg.crop_ratio * 0.5)))
        crop_x = int(width * 0.02)
        y0, y1 = (crop_y, height - crop_y) if crop_y * 2 < height else (0, height)
        x0, x1 = (crop_x, width - crop_x) if crop_x * 2 < width else (0, width)

        base_stride = _compute_stride(height, self.cfg.step)
        sy = max(1, min(base_stride, max(1, (y1 - y0) // self.rows)))
        sx = max(1, min(base_stride, max(1, (x1 - x0) // self.cols)))

        region = frame[y0:y1:sy, x0:x1:sx, :3]
        if channel_order in ("BGRA", "BGR"):
            region = region[:, :, ::-1]
        rf = region.astype(np.float32, copy=False)

        if rf.size == 0:
            grid = np.zeros((self.rows, self.cols, 3), dtype=np.float32)
        elif self.cfg.mode == "average":
            if rf.shape[0] < self.rows:
                ri = np.linspace(0, rf.shape[0] - 1, self.rows).astype(np.int32)
                row_red = rf[ri, :, :]
            else:
                row_red = np.stack([b.mean(axis=0) for b in np.array_split(rf, self.rows, axis=0)], axis=0)
            if row_red.shape[1] < self.cols:
                ci = np.linspace(0, row_red.shape[1] - 1, self.cols).astype(np.int32)
                grid = row_red[:, ci, :]
            else:
                grid = np.stack([b.mean(axis=1) for b in np.array_split(row_red, self.cols, axis=1)], axis=1)
        else:
            pmx = np.max(rf, axis=2)
            pmn = np.min(rf, axis=2)
            pchr = pmx - pmn
            prel = pchr / np.maximum(pmx, 1.0)
            pw = (0.08 + (pchr / 255.0) * (0.25 + 0.75 * prel) * (0.35 + 0.65 * (pmx / 255.0)))[..., None]
            wrgb = rf * pw

            if rf.shape[0] < self.rows:
                ri = np.linspace(0, rf.shape[0] - 1, self.rows).astype(np.int32)
                r_wrgb, r_w = wrgb[ri, :, :], pw[ri, :, :]
            else:
                r_wrgb = np.stack([b.sum(axis=0) for b in np.array_split(wrgb, self.rows, axis=0)], axis=0)
                r_w = np.stack([b.sum(axis=0) for b in np.array_split(pw, self.rows, axis=0)], axis=0)

            if r_wrgb.shape[1] < self.cols:
                ci = np.linspace(0, r_wrgb.shape[1] - 1, self.cols).astype(np.int32)
                c_wrgb, c_w = r_wrgb[:, ci, :], r_w[:, ci, :]
            else:
                c_wrgb = np.stack([b.sum(axis=1) for b in np.array_split(r_wrgb, self.cols, axis=1)], axis=1)
                c_w = np.stack([b.sum(axis=1) for b in np.array_split(r_w, self.cols, axis=1)], axis=1)

            grid = c_wrgb / np.maximum(c_w, 1e-6)

        mx = np.max(grid, axis=2, keepdims=True)
        safe_mx = np.maximum(mx, 1e-6)

        dt_thresh = max(0.0, self.cfg.dark_threshold)
        if dt_thresh > 0.0:
            low, high = dt_thresh * 0.5, dt_thresh * 1.5
            gate = np.clip((mx - low) / max(1e-6, high - low), 0.0, 1.0)
        else:
            gate = np.ones_like(mx)

        norm = grid / safe_mx
        mn = np.min(norm, axis=2, keepdims=True)
        sat_target = max(0.0, self.cfg.saturation)
        if self.cfg.mode == "v0":
            eff_sat = sat_target
        else:
            cell_sat = 1.0 - mn
            sat_blend = np.clip((cell_sat - 0.08) / 0.14, 0.0, 1.0)
            eff_sat = 1.0 + (sat_target - 1.0) * sat_blend

        sat = np.maximum(0.0, (norm - mn) * eff_sat + mn)
        sat /= np.maximum(np.max(sat, axis=2, keepdims=True), 1e-6)

        if self.cfg.normalize:
            scale = gate
        else:
            v = np.clip(mx / 255.0, 0.0, 1.0)
            u = v ** max(0.1, self.cfg.gamma)
            k = max(0.0, self.cfg.tonemap_gain)
            scale = ((u * (1.0 + k)) / (1.0 + k * u)) * gate

        out01 = np.clip(sat * scale, 0.0, 1.0)
        lg = self._effective_led_gamma()
        target = (np.power(out01, lg) if lg != 1.0 else out01) * 255.0

        if self._smooth is None or self._last_time is None:
            self._smooth = target
            self._last_time = now
        else:
            dt = max(1e-4, min(0.25, now - self._last_time))
            self._last_time = now
            tau = max(0.0, self.cfg.response_tau)
            alpha = 1.0 if tau <= 0.0 else (1.0 - math.exp(-dt / tau))
            self._smooth += alpha * (target - self._smooth)

        out = np.where(self._smooth < 0.5, 0.0, np.clip(np.rint(self._smooth), 0, 255)).astype(np.uint8)
        if self.reverse:
            out = out[:, ::-1, :]
        return out