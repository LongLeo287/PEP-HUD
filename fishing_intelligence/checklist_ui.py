# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Native PEP HUD rounded widgets, icon renderer, and color tokens for Daily Checklist."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from .daily_checklist import build_hoyolab_checkin_url
from .ui_theme import ManagerPalette


HOYOLAB_CHECKIN_URL = build_hoyolab_checkin_url("en", is_dark=True)

TASK_LOCAL_ICON_MAP: dict[str, str] = {
    "phone_star_anchors": "assets/icons/checklist/anchor.webp",
    "phone_daily_footprints": "assets/icons/currencies/200003.webp",
    "phone_event_rewards": "assets/icons/checklist/event.webp",
    "phone_stardash": "assets/icons/checklist/dash.webp",
    "phone_hoyolab": "assets/icons/checklist/checkin.webp",
    "phone_mailbox": "assets/icons/furniture/1391.webp",
    "phone_vip_card": "assets/icons/ui_badges/ev_calendar.webp",
    "phone_omnidex_rewards": "assets/icons/ui_badges/omni_book.webp",
    "planet_water_crops": "assets/icons/checklist/water.webp",
    "planet_wood_rocks": "assets/icons/checklist/wood.webp",
    "planet_stars": "assets/icons/checklist/star.webp",
    "planet_snowmen": "assets/icons/consumables/20001.webp",
    "planet_greenmarket": "assets/icons/crops/120068.webp",
    "planet_glenns_goods": "assets/icons/ui_badges/head_glenn.webp",
    "planet_luca_arbor": "assets/icons/ui_badges/luca.webp",
    "planet_composter": "assets/icons/consumables/20090.webp",
    "weekly_host_meals": "assets/icons/recipes/2040023.webp",
    "time_starsea_voyage": "assets/icons/checklist/sail.webp",
    "time_bazaar_jellies": "assets/icons/currencies/200006.webp",
    "time_cook_proficiency": "assets/icons/furniture/1789.webp",
    "time_gallery_quiz": "assets/icons/checklist/quiz.webp",
    "time_box_hexia": "assets/icons/consumables/25052.webp",
    "time_box_taffeh": "assets/icons/consumables/25049.webp",
    "extra_buy_other_planet": "assets/icons/ui_badges/pm_nav.webp",
    "extra_hat_wheel": "assets/icons/checklist/wheel.webp",
    "extra_gift_starlights": "assets/icons/checklist/light.webp",
    "extra_star_notes": "assets/icons/checklist/note.webp",
    "extra_nimue_spellbubble_monthly": "assets/icons/ui_badges/head_nimue.webp",
    "periodic_gallery_donate": "assets/icons/shells/42016.webp",
}

STAGE_LOCAL_ICON_MAP: dict[str, str] = {
    "phone": "assets/icons/checklist/phone.webp",
    "planet": "assets/icons/checklist/planet.webp",
    "neighbors": "assets/icons/checklist/nb.webp",
    "extra": "assets/icons/checklist/time.webp",
}

NEIGHBOR_GAME_ICON_KIND: dict[str, str] = {
    "isaki": "beetle",
    "manna": "wing",
    "dorjelang": "hat",
    "msafiri": "exped",
    "harpeno": "traffic",
    "medowlyn": "plush",
    "rebella": "stones",
}

NEIGHBOR_GAME_LOCAL_ICON_MAP: dict[str, str] = {
    "isaki": "assets/icons/insects/44119.webp",
    "manna": "assets/icons/recipes/2010326.webp",
    "dorjelang": "assets/icons/furniture/2145.webp",
    "msafiri": "assets/icons/furniture/1453.webp",
    "harpeno": "assets/icons/furniture/2471.webp",
    "medowlyn": "assets/icons/furniture/1936.webp",
    "rebella": "assets/icons/materials/30058.webp",
}

ACTION_GLYPH_LOCAL_ICON_MAP: dict[str, str] = {
    "beetle": "assets/icons/insects/44119.webp",
    "wing": "assets/icons/recipes/2010326.webp",
    "hat": "assets/icons/furniture/2145.webp",
    "exped": "assets/icons/furniture/1453.webp",
    "traffic": "assets/icons/furniture/2471.webp",
    "plush": "assets/icons/furniture/1936.webp",
    "stones": "assets/icons/materials/30058.webp",
    "game_legend": "assets/icons/checklist/games.webp",
}


@dataclass(frozen=True, slots=True)
class ChecklistV2Colors:
    page_bg: str
    stage_bg: str
    stage_border: str
    card_bg: str
    card_hover: str
    card_done_bg: str
    card_border: str
    card_hover_border: str
    card_done_border: str
    icon_tile_bg: str
    section_badge_bg: str
    timeline_dot: str
    emblem_bg: str
    emblem_border: str
    circle_bg: str
    circle_dash: str
    circle_done_bg: str
    circle_done_fg: str
    circle_num_fg: str
    seg_bg: str
    seg_border: str
    seg_active_bg: str
    seg_active_fg: str
    seg_inactive_fg: str
    pill_bg: str
    pill_hover_bg: str
    pill_border: str
    progress_track: str
    progress_fill: str
    progress_complete: str
    switch_on_track: str
    switch_on_thumb: str
    switch_off_track: str
    switch_off_thumb: str
    pin_active_bg: str
    pin_active_fg: str
    pin_idle_bg: str
    pin_idle_fg: str
    open_btn_bg: str
    open_btn_fg: str
    modal_bg: str
    modal_footer_bg: str
    modal_border: str
    dash_btn_bg: str
    dash_btn_outline: str
    badge_dark_bg: str
    badge_dark_fg: str


def resolve_checklist_v2_colors(p: ManagerPalette) -> ChecklistV2Colors:
    if p.is_dark:
        return ChecklistV2Colors(
            page_bg=p.window_bg,
            stage_bg="#261E17",
            stage_border="#3E3228",
            card_bg="#261E17",
            card_hover="#31271F",
            card_done_bg="#202D24",
            card_border="#3D3127",
            card_hover_border="#C99F45",
            card_done_border="#3A5944",
            icon_tile_bg="#332820",
            section_badge_bg="#33281F",
            timeline_dot="#6E5B49",
            emblem_bg="#332820",
            emblem_border="#5A493A",
            circle_bg="#31271F",
            circle_dash="#6B5948",
            circle_done_bg="#4CAE76",
            circle_done_fg="#FFFFFF",
            circle_num_fg="#DFD2BE",
            seg_bg="#221B15",
            seg_border="#3E3228",
            seg_active_bg="#F5C451",
            seg_active_fg="#23190E",
            seg_inactive_fg="#C8B9A4",
            pill_bg="#29211A",
            pill_hover_bg="#352B22",
            pill_border="#42352B",
            progress_track="#2B221B",
            progress_fill="#F5C451",
            progress_complete="#4CAE76",
            switch_on_track="#4C3E30",
            switch_on_thumb="#F5C451",
            switch_off_track="#201913",
            switch_off_thumb="#8F7D6A",
            pin_active_bg="#F5C451",
            pin_active_fg="#23190E",
            pin_idle_bg="#2D241D",
            pin_idle_fg="#9E8E7B",
            open_btn_bg="#3A2F24",
            open_btn_fg="#F5C451",
            modal_bg="#1E1813",
            modal_footer_bg="#17120E",
            modal_border="#46382D",
            dash_btn_bg="#261E17",
            dash_btn_outline="#5C4C3E",
            badge_dark_bg="#18120D",
            badge_dark_fg="#FFF8EA",
        )
    return ChecklistV2Colors(
        page_bg=p.window_bg,
        stage_bg="#FFFDF8",
        stage_border="#D1C2A8",
        card_bg="#FFFDF8",
        card_hover="#F7F1E5",
        card_done_bg="#EAF7EE",
        card_border="#D1C2A8",
        card_hover_border="#C89226",
        card_done_border="#7CC294",
        icon_tile_bg="#F3EBDD",
        section_badge_bg="#FFFDF8",
        timeline_dot="#B7A489",
        emblem_bg="#FFFDF8",
        emblem_border="#CBBBA0",
        circle_bg="#F3EBDD",
        circle_dash="#B7A489",
        circle_done_bg="#216B3E",
        circle_done_fg="#FFFFFF",
        circle_num_fg="#3A2D22",
        seg_bg="#DFD3BE",
        seg_border="#C4B397",
        seg_active_bg="#F5C451",
        seg_active_fg="#231A13",
        seg_inactive_fg="#423428",
        pill_bg="#FFFDF8",
        pill_hover_bg="#F3EBDD",
        pill_border="#CBBBA0",
        progress_track="#D7C9B2",
        progress_fill="#E8B238",
        progress_complete="#216B3E",
        switch_on_track="#3D3127",
        switch_on_thumb="#F5C451",
        switch_off_track="#CBBBA0",
        switch_off_thumb="#FFFDF8",
        pin_active_bg="#F5C451",
        pin_active_fg="#231A13",
        pin_idle_bg="#F3EBDD",
        pin_idle_fg="#5C4A3A",
        open_btn_bg="#FCEFC9",
        open_btn_fg="#543707",
        modal_bg="#EAE0CE",
        modal_footer_bg="#E2D6C1",
        modal_border="#C4B397",
        dash_btn_bg="#F3EBDD",
        dash_btn_outline="#B7A489",
        badge_dark_bg="#231A13",
        badge_dark_fg="#FFFDF8",
    )


def _hex_rgba(hx: str, alpha: int = 255) -> tuple[int, int, int, int]:
    s = str(hx or "").strip().lstrip("#")
    if len(s) == 6:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), alpha)
    return (160, 140, 110, alpha)


_ROUNDED_PHOTO_CACHE: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
_CENTERED_PILL_CACHE: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
_PIL_FONT_CACHE: dict[tuple[int, bool], Any] = {}
_SWITCH_PHOTO_CACHE: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
_FONT_MEASURE_CACHE: dict[tuple[Any, ...], Any] = {}
_PHOTO_CACHE_MAX = 512


def _root_cache_id(widget) -> int:
    try:
        top = widget.winfo_toplevel()
        return id(top.tk)
    except Exception:
        return id(widget)


def clear_checklist_photo_caches() -> None:
    _ROUNDED_PHOTO_CACHE.clear()
    _CENTERED_PILL_CACHE.clear()
    _SWITCH_PHOTO_CACHE.clear()
    _FONT_MEASURE_CACHE.clear()


def _load_pil_pill_font(size_px: int, *, bold: bool = True):
    from PIL import ImageFont

    px = max(8, int(size_px))
    key = (px, bool(bold))
    cached = _PIL_FONT_CACHE.get(key)
    if cached is not None:
        return cached
    here = Path(__file__).resolve()
    roots = [here.parent.parent, here.parent]
    candidates: list[Path] = []
    if bold:
        candidates.append(Path(r"C:\Windows\Fonts\segoeuib.ttf"))
    else:
        candidates.append(Path(r"C:\Windows\Fonts\segoeui.ttf"))
    for rt in roots:
        if bold:
            candidates.append(rt / "assets" / "fonts" / "BeVietnamPro-Medium.ttf")
        candidates.append(rt / "assets" / "fonts" / "BeVietnamPro-Regular.ttf")
    for fp in candidates:
        if fp.is_file():
            try:
                fnt = ImageFont.truetype(str(fp), px)
                _PIL_FONT_CACHE[key] = fnt
                return fnt
            except Exception:
                continue
    fnt = ImageFont.load_default()
    _PIL_FONT_CACHE[key] = fnt
    return fnt


def render_centered_pill_image(
    width: int,
    height: int,
    radius: int,
    *,
    text: str,
    fill: str,
    outline: str,
    parent_bg: str,
    fg: str,
    font_px: int,
    bold: bool = True,
    outline_width: float = 1.25,
):
    """Render a 2x supersampled rounded pill with exact glyph-bbox optical centering."""
    from PIL import Image, ImageDraw

    w = max(2, int(width))
    h = max(2, int(height))
    sc = 2
    sw, sh = w * sc, h * sc
    rad = min(int(radius) * sc, min(sw, sh) // 2)
    im = Image.new("RGBA", (sw, sh), _hex_rgba(parent_bg, 255))
    dr = ImageDraw.Draw(im)
    inset = max(1, round(outline_width * sc * 0.5)) if outline else 0
    ow = max(1, round(outline_width * sc)) if outline else 0
    dr.rounded_rectangle(
        (inset, inset, sw - 1 - inset, sh - 1 - inset),
        radius=max(1, rad - inset),
        fill=_hex_rgba(fill, 255),
        outline=_hex_rgba(outline, 255) if outline else None,
        width=ow,
    )
    txt = str(text or "")
    if txt:
        pil_font = _load_pil_pill_font(max(10, int(round(font_px * sc))), bold=bold)
        bbox = dr.textbbox((0, 0), txt, font=pil_font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = (sw - tw) / 2.0 - bbox[0]
        ty = (sh - th) / 2.0 - bbox[1]
        dr.text((tx, ty), txt, fill=_hex_rgba(fg, 255), font=pil_font)
    return im.resize((w, h), Image.Resampling.LANCZOS)


def _render_centered_pill_photo(
    master,
    width: int,
    height: int,
    radius: int,
    *,
    text: str,
    fill: str,
    outline: str,
    parent_bg: str,
    fg: str,
    font_px: int,
    bold: bool = True,
    outline_width: float = 1.25,
):
    try:
        from PIL import ImageTk

        w = max(2, int(width))
        h = max(2, int(height))
        rid = _root_cache_id(master)
        ckey = (rid, w, h, int(radius), str(text), fill, outline, parent_bg, fg, int(font_px), bool(bold), round(outline_width, 2))
        cached = _CENTERED_PILL_CACHE.get(ckey)
        if cached is not None:
            _CENTERED_PILL_CACHE.move_to_end(ckey)
            return cached
        im = render_centered_pill_image(
            w, h, radius,
            text=text, fill=fill, outline=outline, parent_bg=parent_bg,
            fg=fg, font_px=font_px, bold=bold, outline_width=outline_width,
        )
        photo = ImageTk.PhotoImage(im, master=master.winfo_toplevel())
        _CENTERED_PILL_CACHE[ckey] = photo
        while len(_CENTERED_PILL_CACHE) > _PHOTO_CACHE_MAX:
            _CENTERED_PILL_CACHE.popitem(last=False)
        return photo
    except Exception:
        return None


def _render_rounded_photo(
    master,
    width: int,
    height: int,
    radius: int,
    *,
    fill: str,
    outline: str,
    parent_bg: str,
    outline_width: float = 1.15,
):
    try:
        from PIL import Image, ImageDraw, ImageTk

        w = max(2, int(width))
        h = max(2, int(height))
        rid = _root_cache_id(master)
        ckey = (rid, w, h, int(radius), fill, outline, parent_bg, round(float(outline_width), 2))
        cached = _ROUNDED_PHOTO_CACHE.get(ckey)
        if cached is not None:
            _ROUNDED_PHOTO_CACHE.move_to_end(ckey)
            return cached
        sc = 2
        sw, sh = w * sc, h * sc
        rad = min(int(radius) * sc, min(sw, sh) // 2)
        im = Image.new("RGBA", (sw, sh), _hex_rgba(parent_bg, 255))
        dr = ImageDraw.Draw(im)
        ow = max(1, round(outline_width * sc)) if outline and outline_width > 0 else 0
        inset = max(1, ow // 2)
        dr.rounded_rectangle(
            (inset, inset, sw - 1 - inset, sh - 1 - inset),
            radius=rad,
            fill=_hex_rgba(fill, 255),
            outline=_hex_rgba(outline, 255) if ow else None,
            width=ow,
        )
        out = im.resize((w, h), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(out, master=master.winfo_toplevel())
        _ROUNDED_PHOTO_CACHE[ckey] = photo
        while len(_ROUNDED_PHOTO_CACHE) > _PHOTO_CACHE_MAX:
            _ROUNDED_PHOTO_CACHE.popitem(last=False)
        return photo
    except Exception:
        return None


def _measure_px(widget, text: str, font_family: str, font_size: int, bold: bool = False) -> int:
    try:
        from tkinter.font import Font

        top = widget.winfo_toplevel()
        fkey = (id(top.tk), font_family, int(font_size), bool(bold))
        f = _FONT_MEASURE_CACHE.get(fkey)
        if f is None:
            f = Font(root=top, family=font_family, size=font_size, weight="bold" if bold else "normal")
            if len(_FONT_MEASURE_CACHE) > 64:
                _FONT_MEASURE_CACHE.clear()
            _FONT_MEASURE_CACHE[fkey] = f
        return int(f.measure(text))
    except Exception:
        return max(12, len(str(text)) * max(6, font_size))


def _trim_icon_rgba(im, *, alpha_threshold: int = 12):
    rgba = im.convert("RGBA") if getattr(im, "mode", None) != "RGBA" else im
    bb = rgba.getchannel("A").point(lambda a: 255 if a > alpha_threshold else 0).getbbox()
    if bb is None:
        return rgba
    return rgba.crop(bb)


class ChecklistIconProvider:
    """Cached PIL loader for real local game icons, circular Neighbor avatars, and cozy glyphs."""

    def __init__(self, master, asset_root: Path | None) -> None:
        self._master = master
        self._asset_root = Path(asset_root) if asset_root is not None else None
        self._cache: dict[tuple[Any, ...], Any] = {}

    def clear(self) -> None:
        self._cache.clear()

    def _resolve_asset_file(self, rel_path: str | None) -> Path | None:
        if not rel_path:
            return None
        p = Path(rel_path)
        if p.is_file():
            return p
        if self._asset_root is not None:
            cand = self._asset_root / rel_path
            if cand.is_file():
                return cand
            if rel_path.startswith("assets/"):
                cand2 = self._asset_root / rel_path[len("assets/"):]
                if cand2.is_file():
                    return cand2
            cand3 = self._asset_root.parent / rel_path
            if cand3.is_file():
                return cand3
        return None

    def get_neighbor_avatar(
        self,
        portrait_rel: str | None,
        *,
        size: int = 38,
        dimmed: bool = False,
        ring_hex: str | None = None,
        bg_hex: str = "#EAE3D1",
    ):
        key = ("nb", portrait_rel, size, dimmed, ring_hex, bg_hex)
        if key in self._cache:
            return self._cache[key]
        try:
            from PIL import Image, ImageDraw, ImageEnhance, ImageOps, ImageTk

            s = max(16, int(size))
            ss = s * 4
            canvas = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
            draw = ImageDraw.Draw(canvas)
            draw.ellipse((2, 2, ss - 3, ss - 3), fill=_hex_rgba(bg_hex, 255))

            src_path = self._resolve_asset_file(portrait_rel)
            if src_path is not None:
                with Image.open(src_path) as raw:
                    im = raw.convert("RGBA")
                pad = max(4, ss // 14)
                inner = ss - pad * 2
                im = ImageOps.contain(im, (inner, inner), method=Image.Resampling.LANCZOS)
                if dimmed:
                    gray = ImageOps.grayscale(im).convert("RGBA")
                    alpha = im.getchannel("A").point(lambda a: int(a * 0.48))
                    gray.putalpha(alpha)
                    im = ImageEnhance.Brightness(gray).enhance(1.06)
                mask = Image.new("L", (ss, ss), 0)
                ImageDraw.Draw(mask).ellipse((pad // 2, pad // 2, ss - pad // 2, ss - pad // 2), fill=255)
                layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
                ox = (ss - im.width) // 2
                oy = (ss - im.height) // 2
                layer.paste(im, (ox, oy), im)
                canvas = Image.composite(layer, canvas, mask)
                draw = ImageDraw.Draw(canvas)

            if ring_hex:
                draw.ellipse((3, 3, ss - 4, ss - 4), outline=_hex_rgba(ring_hex, 255), width=max(4, ss // 20))

            out = canvas.resize((s, s), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(out, master=self._master)
            self._cache[key] = photo
            return photo
        except Exception:
            return None

    def get_task_icon(self, task_id: str, *, size: int = 32, dimmed: bool = False):
        key = ("task", task_id, size, dimmed)
        if key in self._cache:
            return self._cache[key]
        rel = TASK_LOCAL_ICON_MAP.get(task_id) or "assets/icons/checklist/star.webp"
        src_path = self._resolve_asset_file(rel)
        if src_path is not None:
            photo = self._load_scaled_icon(src_path, size=size, dimmed=dimmed)
            if photo is not None:
                self._cache[key] = photo
                return photo
        return None

    def get_task_badge_tile(
        self,
        task_id: str,
        *,
        box_size: int = 36,
        radius: int = 10,
        tile_bg: str = "#332820",
        parent_bg: str = "#261E17",
        dimmed: bool = False,
    ):
        key = ("task_tile", task_id, box_size, radius, tile_bg, parent_bg, dimmed)
        if key in self._cache:
            return self._cache[key]
        try:
            from PIL import Image, ImageDraw, ImageEnhance, ImageOps, ImageTk

            s = max(20, int(box_size))
            sc = 4
            ss = s * sc
            rad = min(int(radius) * sc, ss // 2)
            base = Image.new("RGBA", (ss, ss), _hex_rgba(parent_bg, 255))
            dr = ImageDraw.Draw(base)
            dr.rounded_rectangle((0, 0, ss - 1, ss - 1), radius=rad, fill=_hex_rgba(tile_bg, 255))

            rel = TASK_LOCAL_ICON_MAP.get(task_id) or "assets/icons/checklist/star.webp"
            src_path = self._resolve_asset_file(rel)
            icon_s = round(ss * 0.86)
            fg_img = None
            if src_path is not None:
                with Image.open(src_path) as raw:
                    im = _trim_icon_rgba(raw)
                fg_img = ImageOps.contain(im, (icon_s, icon_s), method=Image.Resampling.LANCZOS)
                if dimmed:
                    rgb = ImageEnhance.Color(fg_img.convert("RGB")).enhance(0.45)
                    rgb = ImageEnhance.Brightness(rgb).enhance(1.18)
                    muted_im = rgb.convert("RGBA")
                    muted_im.putalpha(fg_img.getchannel("A").point(lambda a: int(a * 0.82)))
                    fg_img = muted_im

            if fg_img is not None:
                base.paste(fg_img, ((ss - fg_img.width) // 2, (ss - fg_img.height) // 2), fg_img)

            out = base.resize((s, s), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(out, master=self._master)
            self._cache[key] = photo
            return photo
        except Exception:
            return self.get_task_icon(task_id, size=max(16, box_size - 8), dimmed=dimmed)

    def get_stage_badge_tile(
        self,
        stage_key: str,
        *,
        box_size: int = 26,
        radius: int = 8,
        tile_bg: str = "#33281F",
        parent_bg: str = "#1A1410",
    ):
        key = ("stage_tile", stage_key, box_size, radius, tile_bg, parent_bg)
        if key in self._cache:
            return self._cache[key]
        try:
            from PIL import Image, ImageDraw, ImageOps, ImageTk

            s = max(18, int(box_size))
            sc = 4
            ss = s * sc
            rad = min(int(radius) * sc, ss // 2)
            base = Image.new("RGBA", (ss, ss), _hex_rgba(parent_bg, 255))
            dr = ImageDraw.Draw(base)
            dr.rounded_rectangle((0, 0, ss - 1, ss - 1), radius=rad, fill=_hex_rgba(tile_bg, 255))

            icon_s = round(ss * 0.84)
            fg_img = None
            stage_rel = STAGE_LOCAL_ICON_MAP.get(stage_key)
            src = self._resolve_asset_file(stage_rel) if stage_rel else None
            if src is None and stage_key == "neighbors":
                src = self._resolve_asset_file("assets/icons/neighbors/1010.webp")
            if src is not None:
                with Image.open(src) as raw:
                    fg_img = ImageOps.contain(_trim_icon_rgba(raw), (icon_s, icon_s), method=Image.Resampling.LANCZOS)
            if fg_img is not None:
                base.paste(fg_img, ((ss - fg_img.width) // 2, (ss - fg_img.height) // 2), fg_img)

            out = base.resize((s, s), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(out, master=self._master)
            self._cache[key] = photo
            return photo
        except Exception:
            return self.get_stage_emblem(stage_key, size=max(14, box_size - 6))

    def get_stage_emblem(self, stage_key: str, *, size: int = 26):
        key = ("stage", stage_key, size)
        if key in self._cache:
            return self._cache[key]
        stage_rel = STAGE_LOCAL_ICON_MAP.get(stage_key)
        src = self._resolve_asset_file(stage_rel) if stage_rel else None
        if src is not None:
            p = self._load_scaled_icon(src, size=size, dimmed=False)
            if p is not None:
                self._cache[key] = p
                return p
        if stage_key == "neighbors":
            p = self.get_neighbor_avatar("assets/icons/neighbors/1010.webp", size=size, bg_hex="#FBF8F0")
            if p is not None:
                self._cache[key] = p
                return p
        return None

    def get_action_glyph(self, kind: str, *, size: int = 18, color_hex: str = "#7C705B"):
        key = ("glyph", kind, size, color_hex)
        if key in self._cache:
            return self._cache[key]
        glyph_rel = ACTION_GLYPH_LOCAL_ICON_MAP.get(kind)
        if glyph_rel:
            src = self._resolve_asset_file(glyph_rel)
            if src is not None:
                p = self._load_scaled_icon(src, size=size, dimmed=False)
                if p is not None:
                    self._cache[key] = p
                    return p
        photo = self._render_glyph_icon(kind, size=size, color_hex=color_hex)
        self._cache[key] = photo
        return photo

    def _load_scaled_icon(self, path: Path, *, size: int, dimmed: bool):
        try:
            from PIL import Image, ImageOps, ImageTk

            s = max(12, int(size))
            with Image.open(path) as raw:
                im = _trim_icon_rgba(raw)
            im = ImageOps.contain(im, (s, s), method=Image.Resampling.LANCZOS)
            if dimmed:
                from PIL import ImageEnhance

                rgb = ImageEnhance.Color(im.convert("RGB")).enhance(0.45)
                rgb = ImageEnhance.Brightness(rgb).enhance(1.18)
                muted_im = rgb.convert("RGBA")
                muted_im.putalpha(im.getchannel("A").point(lambda a: int(a * 0.82)))
                im = muted_im
            canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
            canvas.paste(im, ((s - im.width) // 2, (s - im.height) // 2), im)
            return ImageTk.PhotoImage(canvas, master=self._master)
        except Exception:
            return None

    def _render_glyph_icon(self, kind: str, *, size: int, color_hex: str):
        try:
            from PIL import Image, ImageDraw, ImageTk

            s = max(12, int(size))
            ss = s * 4
            im = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            fg = _hex_rgba(color_hex, 255)
            w = max(4, ss // 14)

            if kind == "talk":
                d.ellipse((ss * 0.12, ss * 0.14, ss * 0.88, ss * 0.78), fill=fg)
                d.polygon([(ss * 0.26, ss * 0.68), (ss * 0.20, ss * 0.90), (ss * 0.46, ss * 0.74)], fill=fg)
                for cx in (0.34, 0.50, 0.66):
                    d.ellipse((ss * (cx - 0.055), ss * 0.41, ss * (cx + 0.055), ss * 0.52), fill=(255, 252, 244, 240))
            elif kind == "gift":
                d.rounded_rectangle((ss * 0.16, ss * 0.36, ss * 0.84, ss * 0.88), radius=ss * 0.08, fill=fg)
                d.rounded_rectangle((ss * 0.12, ss * 0.26, ss * 0.88, ss * 0.44), radius=ss * 0.06, fill=fg)
                d.rectangle((ss * 0.45, ss * 0.26, ss * 0.55, ss * 0.88), fill=(255, 252, 244, 235))
                d.arc((ss * 0.26, ss * 0.10, ss * 0.52, ss * 0.34), 0, 360, fill=fg, width=w)
                d.arc((ss * 0.48, ss * 0.10, ss * 0.74, ss * 0.34), 0, 360, fill=fg, width=w)
            elif kind == "pin":
                d.polygon([(ss * 0.30, ss * 0.16), (ss * 0.70, ss * 0.16), (ss * 0.62, ss * 0.50), (ss * 0.76, ss * 0.58), (ss * 0.24, ss * 0.58), (ss * 0.38, ss * 0.50)], fill=fg)
                d.line((ss * 0.50, ss * 0.58, ss * 0.50, ss * 0.88), fill=fg, width=w)
            else:
                d.ellipse((ss * 0.22, ss * 0.22, ss * 0.78, ss * 0.78), fill=fg)

            out = im.resize((s, s), Image.Resampling.LANCZOS)
            return ImageTk.PhotoImage(out, master=self._master)
        except Exception:
            return None


def build_rounded_surface_card(
    tk_mod,
    parent,
    *,
    parent_bg: str,
    fill: str,
    border: str,
    hover_fill: str | None = None,
    hover_border: str | None = None,
    radius: int = 14,
    padx: int = 12,
    pady: int = 10,
    cursor: str = "",
):
    outer = tk_mod.Frame(parent, bg=parent_bg, bd=0, highlightthickness=0, cursor=cursor)
    bg_cv = tk_mod.Canvas(outer, bg=parent_bg, bd=0, highlightthickness=0, cursor=cursor)
    bg_cv.place(x=0, y=0, relwidth=1.0, relheight=1.0)
    body = tk_mod.Frame(outer, bg=fill, bd=0, highlightthickness=0, cursor=cursor)
    body.pack(fill="both", expand=True, padx=padx, pady=pady)
    tk_mod.Misc.lower(bg_cv)
    tk_mod.Misc.lift(body)

    state: dict[str, Any] = {
        "hovered": False,
        "photo": None,
        "last_key": None,
        "fill": fill,
        "border": border,
        "hover_fill": hover_fill,
        "hover_border": hover_border,
        "parent_bg": parent_bg,
    }

    def _paint(force: bool = False) -> None:
        if not outer.winfo_exists() or not bg_cv.winfo_exists():
            return
        aw = int(outer.winfo_width())
        ah = int(outer.winfo_height())
        w = aw if aw > 1 else max(int(outer.winfo_reqwidth()), 24)
        h = ah if ah > 1 else max(int(outer.winfo_reqheight()), 24)
        hov = bool(state["hovered"])
        cur_fill = (state["hover_fill"] or state["fill"]) if hov else state["fill"]
        cur_bdr = (state["hover_border"] or state["border"]) if hov else state["border"]
        pbg = state["parent_bg"]
        key = (w, h, cur_fill, cur_bdr, radius, pbg)
        if not force and key == state["last_key"]:
            return
        state["last_key"] = key
        bg_cv.delete("all")
        photo = _render_rounded_photo(
            bg_cv, w, h, radius,
            fill=cur_fill, outline=cur_bdr, parent_bg=pbg, outline_width=1.15,
        )
        if photo is not None:
            state["photo"] = photo
            bg_cv.create_image(0, 0, anchor="nw", image=photo)
        else:
            bg_cv.create_rectangle(1, 1, w - 1, h - 1, fill=cur_fill, outline=cur_bdr, width=1)
        try:
            body.configure(bg=cur_fill)
        except Exception:
            pass

    def _set_hover(flag: bool) -> None:
        if not state["hover_border"] and not state["hover_fill"]:
            return
        if state["hovered"] == flag:
            return
        state["hovered"] = flag
        _paint(force=True)

    def _set_colors(
        *,
        fill: str | None = None,
        border: str | None = None,
        hover_fill: str | None = None,
        hover_border: str | None = None,
        parent_bg: str | None = None,
    ) -> None:
        if fill is not None:
            state["fill"] = fill
        if border is not None:
            state["border"] = border
        if hover_fill is not None:
            state["hover_fill"] = hover_fill
        if hover_border is not None:
            state["hover_border"] = hover_border
        if parent_bg is not None:
            state["parent_bg"] = parent_bg
            try:
                outer.configure(bg=parent_bg)
                bg_cv.configure(bg=parent_bg)
            except Exception:
                pass
        _paint(force=True)

    outer.bind("<Configure>", lambda _e: _paint(force=False))
    if hover_border or hover_fill:
        outer.bind("<Enter>", lambda _e: _set_hover(True), add="+")
        outer.bind("<Leave>", lambda _e: _set_hover(False), add="+")
    outer.body = body
    outer._bg_canvas = bg_cv
    outer._paint = _paint
    outer._set_colors = _set_colors
    outer._card_state = state
    return outer


def build_rounded_pill(
    tk_mod,
    parent,
    *,
    text: str,
    bg_parent: str,
    fill: str,
    fg: str,
    border: str = "",
    hover_fill: str | None = None,
    hover_fg: str | None = None,
    hover_border: str | None = None,
    font_family: str = "Segoe UI",
    font_size: int = 8,
    bold: bool = True,
    height: int = 24,
    padx: int = 10,
    min_width: int = 24,
    radius: int | None = None,
    icon_photo=None,
    optical_center: bool = False,
    command: Callable[[], None] | None = None,
):
    h = max(18, int(height))
    rad = (h // 2) if radius is None else int(radius)
    txt_w = _measure_px(parent, text, font_family, font_size, bold=bold) if text else 0
    ico_w = (int(icon_photo.width()) + (4 if text else 0)) if icon_photo is not None else 0
    w = max(int(min_width), txt_w + ico_w + int(padx) * 2)
    cv = tk_mod.Canvas(
        parent,
        width=w,
        height=h,
        bg=bg_parent,
        bd=0,
        highlightthickness=0,
        cursor="hand2" if command is not None else "",
    )
    st: dict[str, Any] = {
        "hovered": False,
        "photo": None,
        "text": text,
        "bg_parent": bg_parent,
        "fill": fill,
        "fg": fg,
        "border": border,
        "hover_fill": hover_fill if hover_fill is not None else fill,
        "hover_fg": hover_fg if hover_fg is not None else fg,
        "hover_border": hover_border if hover_border is not None else border,
        "icon": icon_photo,
        "font_size": int(font_size),
        "bold": bool(bold),
        "text_item": None,
    }

    def _redraw() -> None:
        if not cv.winfo_exists():
            return
        cur_txt = str(st["text"] or "")
        cur_ico = st["icon"]
        cur_bold = bool(st["bold"])
        pbg = st["bg_parent"]
        if str(cv.cget("bg")) != pbg:
            cv.configure(bg=pbg)
        tw = _measure_px(cv, cur_txt, font_family, font_size, bold=cur_bold) if cur_txt else 0
        iw = (int(cur_ico.width()) + (4 if cur_txt else 0)) if cur_ico is not None else 0
        cw = max(int(min_width), tw + iw + int(padx) * 2)
        if int(cv.cget("width")) != cw:
            cv.configure(width=cw)
        hov = bool(st["hovered"]) and command is not None
        f_col = st["hover_fill"] if hov else st["fill"]
        fg_col = st["hover_fg"] if hov else st["fg"]
        b_col = st["hover_border"] if hov else st["border"]
        cv.delete("all")
        st["text_item"] = None
        if optical_center and cur_ico is None and cur_txt:
            ph = _render_centered_pill_photo(
                cv, cw, h, rad,
                text=cur_txt,
                fill=f_col,
                outline=b_col,
                parent_bg=pbg,
                fg=fg_col,
                font_px=max(11, int(round(font_size * 1.32))),
                bold=cur_bold,
                outline_width=1.1 if b_col else 0.0,
            )
            if ph is not None:
                st["photo"] = ph
                cv.create_image(0, 0, anchor="nw", image=ph)
                return
        ph = _render_rounded_photo(
            cv, cw, h, rad,
            fill=f_col,
            outline=b_col,
            parent_bg=pbg,
            outline_width=1.1 if b_col else 0.0,
        )
        if ph is not None:
            st["photo"] = ph
            cv.create_image(0, 0, anchor="nw", image=ph)
        else:
            cv.create_rectangle(1, 1, cw - 1, h - 1, fill=f_col, outline=b_col or f_col)
        cx = cw / 2.0
        cy = h / 2.0
        if cur_ico is not None and cur_txt:
            total_c = iw + tw
            start_x = (cw - total_c) / 2.0
            cv.create_image(start_x + cur_ico.width() / 2.0, cy, image=cur_ico, anchor="center")
            st["text_item"] = cv.create_text(
                start_x + iw,
                cy,
                text=cur_txt,
                fill=fg_col,
                anchor="w",
                font=(font_family, font_size, "bold" if cur_bold else "normal"),
            )
        elif cur_ico is not None:
            cv.create_image(cx, cy, image=cur_ico, anchor="center")
        elif cur_txt:
            st["text_item"] = cv.create_text(
                cx,
                cy,
                text=cur_txt,
                fill=fg_col,
                anchor="center",
                font=(font_family, font_size, "bold" if cur_bold else "normal"),
            )

    def _update_pill(**kwargs) -> None:
        if "icon_photo" in kwargs and "icon" not in kwargs:
            kwargs["icon"] = kwargs.pop("icon_photo")
        changed = False
        for k in ("text", "bg_parent", "fill", "fg", "border", "hover_fill", "hover_fg", "hover_border", "icon", "bold"):
            if k in kwargs and st[k] != kwargs[k]:
                st[k] = kwargs[k]
                changed = True
        if changed:
            _redraw()

    def _set_hovered(flag: bool) -> None:
        st["hovered"] = bool(flag)
        _redraw()

    if command is not None:
        cv.bind("<Enter>", lambda _e: _set_hovered(True))
        cv.bind("<Leave>", lambda _e: _set_hovered(False))
        cv.bind("<ButtonRelease-1>", lambda _e: command())
    cv._update_pill = _update_pill
    cv._set_hovered = _set_hovered
    cv._pill_state = st
    cv._command = command
    _redraw()
    return cv


def build_rounded_segmented_bar(
    tk_mod,
    parent,
    *,
    items: Sequence[tuple[str, str]],
    active_key: str,
    bg_parent: str,
    colors: ChecklistV2Colors,
    font_family: str = "Segoe UI",
    font_size: int = 8,
    height: int = 30,
    padx: int = 10,
    on_select: Callable[[str], None] | None = None,
):
    h = max(24, int(height))
    pad = 3
    gap = 2
    pill_h = h - pad * 2
    widths = [
        max(46, _measure_px(parent, label, font_family, font_size, bold=True) + padx * 2)
        for _key, label in items
    ]
    total_w = pad * 2 + sum(widths) + gap * max(0, len(widths) - 1)
    cv = tk_mod.Canvas(
        parent,
        width=total_w,
        height=h,
        bg=bg_parent,
        bd=0,
        highlightthickness=0,
        cursor="hand2",
    )
    st: dict[str, Any] = {
        "active": active_key,
        "hovered": None,
        "rects": [],
        "track_photo": None,
        "pill_photos": [],
    }

    def _redraw() -> None:
        if not cv.winfo_exists():
            return
        cv.delete("all")
        st["rects"] = []
        st["pill_photos"] = []
        track_ph = _render_rounded_photo(
            cv, total_w, h, h // 2,
            fill=colors.seg_bg, outline=colors.seg_border, parent_bg=bg_parent, outline_width=1.0,
        )
        if track_ph is not None:
            st["track_photo"] = track_ph
            cv.create_image(0, 0, anchor="nw", image=track_ph)
        x = pad
        for (key, label), sw in zip(items, widths):
            x1, y1, x2, y2 = x, pad, x + sw, pad + pill_h
            st["rects"].append((key, x1, y1, x2, y2))
            is_act = key == st["active"]
            is_hov = key == st["hovered"] and not is_act
            if is_act or is_hov:
                p_fill = colors.seg_active_bg if is_act else colors.pill_hover_bg
                p_ph = _render_rounded_photo(
                    cv, sw, pill_h, pill_h // 2,
                    fill=p_fill, outline="", parent_bg=colors.seg_bg, outline_width=0.0,
                )
                if p_ph is not None:
                    st["pill_photos"].append(p_ph)
                    cv.create_image(x1, y1, anchor="nw", image=p_ph)
            fg_col = colors.seg_active_fg if is_act else colors.seg_inactive_fg
            cv.create_text(
                (x1 + x2) / 2.0,
                (y1 + y2) / 2.0,
                text=label,
                fill=fg_col,
                font=(font_family, font_size, "bold" if is_act else "normal"),
            )
            x += sw + gap

    def _hit(x_pos: int) -> str | None:
        for key, x1, _y1, x2, _y2 in st["rects"]:
            if x1 <= x_pos <= x2:
                return key
        return None

    def _on_motion(ev) -> None:
        hk = _hit(int(ev.x))
        if hk != st["hovered"]:
            st["hovered"] = hk
            _redraw()

    def _on_leave(_ev) -> None:
        if st["hovered"] is not None:
            st["hovered"] = None
            _redraw()

    def _on_click(ev) -> None:
        hk = _hit(int(ev.x))
        if hk is not None and hk != st["active"]:
            st["active"] = hk
            _redraw()
            if on_select is not None:
                on_select(hk)

    def _set_active(key: str) -> None:
        if key != st["active"]:
            st["active"] = key
            _redraw()

    cv.bind("<Motion>", _on_motion)
    cv.bind("<Leave>", _on_leave)
    cv.bind("<ButtonRelease-1>", _on_click)
    cv._set_active = _set_active
    cv._seg_state = st
    _redraw()
    return cv


def build_rounded_progress_bar(
    tk_mod,
    parent,
    *,
    bg_parent: str,
    colors: ChecklistV2Colors,
    height: int = 6,
):
    h = max(4, int(height))
    cv = tk_mod.Canvas(parent, height=h, bg=bg_parent, bd=0, highlightthickness=0)
    st: dict[str, Any] = {"ratio": 0.0, "photo": None, "last_key": None}

    def _paint(force: bool = False) -> None:
        if not cv.winfo_exists():
            return
        w = max(40, int(cv.winfo_width()))
        ratio = max(0.0, min(1.0, float(st["ratio"])))
        key = (w, h, round(ratio, 4), colors.progress_track, colors.progress_fill, colors.progress_complete)
        if not force and key == st["last_key"]:
            return
        st["last_key"] = key
        cv.delete("all")
        try:
            from PIL import Image, ImageDraw, ImageTk

            sc = 2
            sw, sh = w * sc, h * sc
            rad = sh // 2
            im = Image.new("RGBA", (sw, sh), _hex_rgba(bg_parent, 255))
            dr = ImageDraw.Draw(im)
            dr.rounded_rectangle((0, 0, sw - 1, sh - 1), radius=rad, fill=_hex_rgba(colors.progress_track, 255))
            if ratio > 0.0:
                fw = max(sh, round(sw * ratio))
                fill_hex = colors.progress_complete if ratio >= 0.999 else colors.progress_fill
                dr.rounded_rectangle((0, 0, min(sw - 1, fw), sh - 1), radius=rad, fill=_hex_rgba(fill_hex, 255))
            ph = ImageTk.PhotoImage(im.resize((w, h), Image.Resampling.LANCZOS), master=cv)
            st["photo"] = ph
            cv.create_image(0, 0, anchor="nw", image=ph)
        except Exception:
            cv.create_rectangle(0, 0, w, h, fill=colors.progress_track, outline="")
            if ratio > 0.0:
                fill_hex = colors.progress_complete if ratio >= 0.999 else colors.progress_fill
                cv.create_rectangle(0, 0, max(h, round(w * ratio)), h, fill=fill_hex, outline="")

    def _set_ratio(ratio: float) -> None:
        st["ratio"] = max(0.0, min(1.0, float(ratio)))
        _paint(force=False)

    cv.bind("<Configure>", lambda _e: _paint(force=False))
    cv._set_ratio = _set_ratio
    _paint(force=True)
    return cv


def draw_dashed_circle_button(
    tk_mod,
    parent,
    *,
    size: int,
    bg: str,
    colors: ChecklistV2Colors,
    font_family: str,
    checked: bool = False,
    label_text: str = "",
    glyph_photo=None,
    badge_text: str = "",
    command: Callable[[], None] | None = None,
):
    sz = int(size)
    canvas = tk_mod.Canvas(
        parent,
        width=sz,
        height=sz,
        bg=bg,
        bd=0,
        highlightthickness=0,
        cursor="hand2",
    )
    state: dict[str, Any] = {
        "hovered": False,
        "checked": bool(checked),
        "bg": bg,
        "label_text": label_text,
        "glyph_photo": glyph_photo,
        "badge_text": badge_text,
        "photo": None,
        "badge_photo": None,
    }
    canvas._glyph_photo = glyph_photo

    def _redraw() -> None:
        if not canvas.winfo_exists():
            return
        cur_bg = state["bg"]
        if str(canvas.cget("bg")) != cur_bg:
            canvas.configure(bg=cur_bg)
        canvas.delete("all")
        hov = bool(state["hovered"])
        is_chk = bool(state["checked"])
        cur_lbl = str(state["label_text"] or "")
        cur_glyph = state["glyph_photo"]
        cur_badge = str(state["badge_text"] or "")
        is_step_pill = bool(cur_lbl and cur_glyph is None)
        rad = 8 if is_step_pill else (sz // 2)
        if is_chk:
            fill_col = colors.circle_done_bg
            outline_col = colors.circle_done_bg
        else:
            fill_col = colors.card_hover if hov else colors.circle_bg
            outline_col = colors.card_hover_border if hov else colors.circle_dash
        if is_step_pill:
            fg_col = colors.circle_done_fg if is_chk else colors.circle_num_fg
            f_px = max(12, int(round(sz * 0.48)))
            ph = _render_centered_pill_photo(
                canvas, sz, sz, rad,
                text=cur_lbl,
                fill=fill_col,
                outline=outline_col,
                parent_bg=cur_bg,
                fg=fg_col,
                font_px=f_px,
                bold=True,
                outline_width=1.35,
            )
            if ph is not None:
                state["photo"] = ph
                canvas.create_image(0, 0, anchor="nw", image=ph)
                return
        ph = _render_rounded_photo(
            canvas, sz, sz, rad,
            fill=fill_col,
            outline=outline_col,
            parent_bg=cur_bg,
            outline_width=1.35,
        )
        if ph is not None:
            state["photo"] = ph
            canvas.create_image(0, 0, anchor="nw", image=ph)
        else:
            canvas.create_oval(2, 2, sz - 2, sz - 2, fill=fill_col, outline=outline_col, width=1.2)

        if is_chk and not is_step_pill:
            cx, cy = sz / 2.0, sz / 2.0
            canvas.create_line(
                cx - sz * 0.19, cy + sz * 0.01,
                cx - sz * 0.04, cy + sz * 0.16,
                cx + sz * 0.21, cy - sz * 0.14,
                fill=colors.circle_done_fg,
                width=max(2.0, sz * 0.085),
                capstyle="round",
                joinstyle="round",
            )
        elif cur_glyph is not None:
            canvas.create_image(sz / 2.0, sz / 2.0, image=cur_glyph, anchor="center")
        elif cur_lbl:
            canvas.create_text(
                sz / 2.0,
                sz / 2.0,
                text=cur_lbl,
                fill=colors.circle_done_fg if is_chk else colors.circle_num_fg,
                font=(font_family, max(7, sz // 3), "bold"),
            )

        if cur_badge:
            bw = max(20, len(cur_badge) * 6 + 6)
            bh = 12
            bx2 = sz - 1
            by2 = sz - 1
            bx1 = bx2 - bw
            by1 = by2 - bh
            badge_ph = _render_rounded_photo(
                canvas, bw, bh, bh // 2,
                fill=colors.badge_dark_bg, outline="", parent_bg=fill_col, outline_width=0.0,
            )
            if badge_ph is not None:
                state["badge_photo"] = badge_ph
                canvas.create_image(bx1, by1, anchor="nw", image=badge_ph)
            else:
                canvas.create_rectangle(bx1, by1, bx2, by2, fill=colors.badge_dark_bg, outline="")
            canvas.create_text(
                (bx1 + bx2) / 2.0,
                (by1 + by2) / 2.0,
                text=cur_badge,
                fill=colors.badge_dark_fg,
                font=(font_family, 6, "bold"),
            )

    def _update_state(**kwargs) -> None:
        changed = False
        for k in ("checked", "bg", "label_text", "glyph_photo", "badge_text"):
            if k in kwargs and state[k] != kwargs[k]:
                state[k] = kwargs[k]
                changed = True
        if "glyph_photo" in kwargs:
            canvas._glyph_photo = kwargs["glyph_photo"]
        if changed:
            _redraw()

    def _on_click(_e=None) -> None:
        if command is not None:
            command()

    canvas.bind("<Enter>", lambda _e: (state.__setitem__("hovered", True), _redraw()))
    canvas.bind("<Leave>", lambda _e: (state.__setitem__("hovered", False), _redraw()))
    canvas.bind("<ButtonRelease-1>", _on_click)
    canvas._command = command
    canvas._update_state = _update_state
    canvas._btn_state = state
    _redraw()
    return canvas


def draw_concentric_switch(
    tk_mod,
    parent,
    *,
    checked: bool,
    bg: str,
    colors: ChecklistV2Colors,
    command: Callable[[], None] | None = None,
):
    w, h = 42, 24
    c = tk_mod.Canvas(
        parent,
        width=w,
        height=h,
        bg=bg,
        bd=0,
        highlightthickness=0,
        cursor="hand2",
    )
    st: dict[str, Any] = {"on": bool(checked), "bg": bg, "photo": None}

    def _redraw() -> None:
        if not c.winfo_exists():
            return
        cur_bg = st["bg"]
        if str(c.cget("bg")) != cur_bg:
            c.configure(bg=cur_bg)
        c.delete("all")
        on = bool(st["on"])
        track = colors.switch_on_track if on else colors.switch_off_track
        thumb = colors.switch_on_thumb if on else colors.switch_off_thumb
        try:
            from PIL import Image, ImageDraw, ImageTk

            rid = _root_cache_id(c)
            ckey = (rid, w, h, on, track, thumb, cur_bg)
            ph = _SWITCH_PHOTO_CACHE.get(ckey)
            if ph is not None:
                _SWITCH_PHOTO_CACHE.move_to_end(ckey)
            else:
                sc = 4
                sw, sh = w * sc, h * sc
                im = Image.new("RGBA", (sw, sh), _hex_rgba(cur_bg, 255))
                dr = ImageDraw.Draw(im)
                dr.rounded_rectangle((sc, sc, sw - sc - 1, sh - sc - 1), radius=(sh - 2 * sc) // 2, fill=_hex_rgba(track, 255))
                pad = 4 * sc
                td = sh - pad * 2
                tx = (sw - pad - td) if on else pad
                dr.ellipse((tx, pad, tx + td, pad + td), fill=_hex_rgba(thumb, 255))
                ph = ImageTk.PhotoImage(im.resize((w, h), Image.Resampling.LANCZOS), master=c.winfo_toplevel())
                _SWITCH_PHOTO_CACHE[ckey] = ph
                while len(_SWITCH_PHOTO_CACHE) > _PHOTO_CACHE_MAX:
                    _SWITCH_PHOTO_CACHE.popitem(last=False)
            st["photo"] = ph
            c.create_image(0, 0, anchor="nw", image=ph)
        except Exception:
            r = h // 2
            c.create_oval(1, 1, h - 1, h - 1, fill=track, outline="")
            c.create_oval(w - h + 1, 1, w - 1, h - 1, fill=track, outline="")
            c.create_rectangle(r, 1, w - r, h - 1, fill=track, outline="")
            tx = (w - h + 4) if on else 4
            td = h - 8
            c.create_oval(tx, 4, tx + td, 4 + td, fill=thumb, outline="")

    def _update_state(*, on: bool | None = None, bg: str | None = None) -> None:
        if on is not None:
            st["on"] = bool(on)
        if bg is not None:
            st["bg"] = bg
        _redraw()

    def _click(_e=None) -> None:
        st["on"] = not st["on"]
        _redraw()
        if command is not None:
            command()

    c.bind("<ButtonRelease-1>", _click)
    c._command = _click
    c._update_state = _update_state
    c._state = st
    _redraw()
    return c
