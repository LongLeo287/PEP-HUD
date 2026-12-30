# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Pure projection helpers and Add/Edit dialog for the ManagerWindow Orders tab.

Kept focused and decoupled so order formatting, Streamer Mode masking, and
create/edit validation are straightforward to maintain and unit-test.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from .i18n import DEFAULT_LANGUAGE, normalize_language, t as i18n_t
from .orders import (
    FAUNA_CATEGORY_KEYS,
    CompletedOrderSnapshot,
    Order,
    OrderError,
    OrderManager,
    OrderStatus,
    format_order_display,
)
from .orders_overlay_render import (
    ORDER_PROGRESS_STAGE_COLORS,
    format_elapsed_hms,
    order_progress_milestones,
    order_progress_stage_color,
)
from .overlay_history import os_local_time
from .ui_theme import ManagerPalette


ORDER_TARGET_PRESETS: tuple[int, ...] = (10, 50, 100, 200, 500, 1000)
QUICK_ORDER_PRESETS: tuple[int, ...] = (50, 100, 200, 500, 1000)
ORDER_SLIDER_MIN: int = 10
ORDER_SLIDER_MAX: int = 1000

FAUNA_CATEGORY_I18N_KEYS: dict[str, str] = {
    "fish": "fauna.fish",
    "shore_creature": "fauna.shellfish",
    "bug": "fauna.insect",
}

FAUNA_CATEGORY_ICON_KEYS: dict[str, str] = {
    "fish": "fish",
    "shore_creature": "shellfish",
    "bug": "insect",
}


def localize_order_category(category: str, locale: str = DEFAULT_LANGUAGE) -> str:
    """Return the localized display label for ``fish`` / ``shore_creature`` / ``bug``."""
    lang = normalize_language(locale)
    key = FAUNA_CATEGORY_I18N_KEYS.get(category)
    return i18n_t(key, lang) if key else str(category)


def localize_order_status(status: str | OrderStatus, locale: str = DEFAULT_LANGUAGE) -> str:
    """Return the localized status badge text for an order lifecycle state."""
    lang = normalize_language(locale)
    token = status.value if isinstance(status, OrderStatus) else str(status or "").strip().casefold()
    key = {
        "queued": "orders.status_queued",
        "active": "orders.status_active",
        "paused": "orders.status_paused",
        "completed": "orders.status_completed",
        "cancelled": "orders.status_cancelled",
    }.get(token, "orders.status_idle")
    return i18n_t(key, lang)


def format_order_items_detail(
    categories: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    *,
    locale: str = DEFAULT_LANGUAGE,
    include_actual_overflow: bool = False,
) -> str:
    """Format an order's 1–3 fauna category lines concisely (e.g. ``Fish 48/100 · Bug 20/50``)."""
    parts: list[str] = []
    for item in categories:
        cat = str(item.get("category") or "")
        lbl = localize_order_category(cat, locale)
        cnt = int(item.get("count", 0))
        tgt = int(item.get("target", 0))
        act = int(item.get("actual_count", cnt))
        done = bool(item.get("completed", False))
        seg = f"{lbl} {cnt}/{tgt}"
        if include_actual_overflow and act > tgt:
            seg += f" ({act})"
        elif done:
            seg += " ✓"
        parts.append(seg)
    return " · ".join(parts) if parts else "—"


def format_order_timestamp(iso_str: str | None) -> str:
    """Format an ISO-8601 UTC timestamp in OS local time as ``YYYY-MM-DD HH:MM``."""
    if not iso_str or not isinstance(iso_str, str):
        return "—"
    try:
        dt = datetime.fromisoformat(iso_str.strip().replace("Z", "+00:00"))
        return os_local_time(dt).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso_str[:16]


_CHECKBOX_PHOTO_CACHE: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
_CHECKBOX_CACHE_MAX = 128


def _checkbox_root_id(widget) -> int:
    try:
        return id(widget.winfo_toplevel().tk)
    except Exception:
        return id(widget)


def build_orders_tab_state_signatures(
    manager: OrderManager,
    *,
    streamer_mode: bool = False,
    status_filter: str = "all",
    query: str = "",
    locale: str = DEFAULT_LANGUAGE,
    is_dark: bool = True,
) -> dict[str, Any]:
    """Compute lightweight structural/content signatures for zero-flicker OrdersTab diffing."""
    active = manager.active_order
    in_progress = manager.in_progress_orders
    queued = manager.queued_orders
    if active is None:
        active_struct: tuple[Any, ...] = ("idle", bool(queued), len(in_progress), locale)
        active_values: tuple[Any, ...] = ("idle", len(queued), len(in_progress))
    else:
        batch_key = (active.batch_index, active.batch_total) if active.batch_total > 1 else None
        active_struct = (
            "active",
            active.order_id,
            active.order_code,
            tuple(active.categories.keys()),
            bool(active.note),
            batch_key,
            locale,
        )
        active_values = (
            active.order_id,
            active.status.value,
            bool(streamer_mode),
            active.customer_name,
            active.customer_uid,
            active.assignee,
            active.note,
            len(queued),
            tuple(
                (k, prog.count, prog.target, prog.actual_count, prog.completed)
                for k, prog in active.categories.items()
            ),
        )

    in_progress_sig = (
        ("empty", locale)
        if not in_progress
        else (
            bool(streamer_mode),
            locale,
            tuple(
                (
                    o.order_id,
                    o.order_code,
                    o.status.value,
                    o.customer_name,
                    o.customer_uid,
                    o.assignee,
                    tuple((k, prog.count, prog.target, prog.completed) for k, prog in o.categories.items()),
                    int(o.elapsed_seconds),
                )
                for o in in_progress
            ),
        )
    )

    queue_sig = (
        ("empty", locale)
        if not queued
        else (
            active is not None,
            bool(streamer_mode),
            locale,
            tuple(
                (
                    o.order_id,
                    o.order_code,
                    o.customer_name,
                    o.customer_uid,
                    o.assignee,
                    o.status.value,
                    tuple((k, prog.target) for k, prog in o.categories.items()),
                )
                for o in queued
            ),
        )
    )

    history_rows = build_orders_history_rows(
        manager,
        status_filter=status_filter,
        query=query,
        streamer_mode=streamer_mode,
        locale=locale,
    )
    history_sig = (
        str(status_filter or "all"),
        str(query or ""),
        bool(streamer_mode),
        locale,
        tuple(
            (
                r["order_id"],
                r["status_key"],
                r["customer"],
                r["uid"],
                r["items_detail"],
                r["actual_target"],
                r["elapsed"],
                r["completed_at"],
            )
            for r in history_rows
        ),
    )
    return {
        "active_struct": active_struct,
        "active_values": active_values,
        "in_progress_sig": in_progress_sig,
        "queue_sig": queue_sig,
        "history_sig": history_sig,
        "history_rows": history_rows,
    }


def build_orders_history_rows(
    manager: OrderManager,
    *,
    status_filter: str = "all",
    query: str = "",
    streamer_mode: bool = False,
    locale: str = DEFAULT_LANGUAGE,
) -> list[dict[str, Any]]:
    """Build Streamer-Mode-safe table rows strictly for finished History (completed + cancelled)."""
    filt = str(status_filter or "all").strip().casefold()
    if filt not in ("completed", "cancelled", "all"):
        filt = "all"
    effective_status = "history" if filt == "all" else filt
    records = manager.filter_orders(status=effective_status, query=query or None)
    rows: list[dict[str, Any]] = []
    for rec in records:
        disp = format_order_display(
            rec,
            streamer_mode=streamer_mode,
            mask_customer_name_in_streamer_mode=True,
        )
        ts_raw = (
            disp.get("completed_at")
            or disp.get("cancelled_at")
            or disp.get("started_at")
            or disp.get("created_at")
        )
        total_actual = int(disp.get("total_actual_count", disp.get("total_count", 0)))
        total_target = int(disp.get("total_target", 0))
        cust_base = disp.get("customer_name") or "—"
        assignee_val = disp.get("assignee") or ""
        cust_display = (
            f"{cust_base} · {i18n_t('orders.assignee_chip_fmt', locale, assignee=assignee_val)}"
            if assignee_val
            else cust_base
        )
        rows.append(
            {
                "order_id": disp["order_id"],
                "order_code": disp["order_code"],
                "completed_at": format_order_timestamp(ts_raw),
                "customer": cust_display,
                "assignee": assignee_val,
                "uid": disp.get("customer_uid") or "—",
                "items_detail": format_order_items_detail(
                    disp["categories"], locale=locale, include_actual_overflow=True,
                ),
                "actual_target": f"{total_actual}/{total_target}",
                "elapsed": format_elapsed_hms(disp.get("elapsed_seconds", 0.0)),
                "status_key": disp["status"],
                "status_label": localize_order_status(disp["status"], locale),
            }
        )
    return rows


class OrderFormDialog:
    """Modal Create / Edit Order dialog for ManagerWindow's Orders tab.

    - Supports 3 independent toggleable fauna rows (``fish``, ``shore_creature``, ``bug``)
      with real PNG icons and independent integer target inputs.
    - ``All 3`` quick toggle, preset chips (10/50/100/200/500/1000), and slider (10-1000)
      applying to all currently checked lines.
    - ``Order count`` (``batch_count >= 1``) in Create mode for independent sequential orders.
    - Optional Customer Name, Customer UID (local-only), and Note.
    - Works in Edit mode on queued, active, AND paused orders (preserving existing counts).
    """

    def __init__(
        self,
        parent,
        *,
        manager: OrderManager,
        palette: ManagerPalette,
        ui_primitives: Mapping[str, Any],
        get_icon_photo: Callable[[str, int], Any] | None = None,
        locale: str = DEFAULT_LANGUAGE,
        edit_order: Order | None = None,
        on_saved: Callable[[str], None] | None = None,
        ico_path: Path | None = None,
        logo_path: Path | None = None,
    ) -> None:
        import tkinter as tk

        self._tk = tk
        self._parent = parent
        self._manager = manager
        self._palette = palette
        self._ui = ui_primitives
        self._get_icon_photo = get_icon_photo
        self._locale = normalize_language(locale)
        self._edit_order = edit_order
        self._on_saved = on_saved
        self._ico_path = Path(ico_path).resolve() if ico_path is not None else None
        self._logo_path = Path(logo_path).resolve() if logo_path is not None else None
        if self._ico_path is None or self._logo_path is None:
            try:
                from .assets import resolve_asset_root, resolve_branding_icon, resolve_branding_logo

                asset_root = resolve_asset_root()
                if self._ico_path is None:
                    self._ico_path = resolve_branding_icon(asset_root)
                if self._logo_path is None:
                    self._logo_path = resolve_branding_logo(asset_root)
            except Exception:
                pass
        self._hicon_handles: list[int] = []
        self._window_icon_photo: Any = None
        self.result_action: str | None = None
        self.result_orders: list[Order] = []
        self._updating_bulk = False
        self._icon_refs: list[Any] = []

        p = palette
        self.window = tk.Toplevel(parent)
        self.window.withdraw()
        self.window.title("PEP HUD")
        self.window.configure(bg=p.window_bg)
        self.window.resizable(False, False)
        if parent is not None:
            try:
                if parent.state() != "withdrawn":
                    self.window.transient(parent)
            except tk.TclError:
                pass
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        existing_targets = edit_order.targets if edit_order is not None else {"fish": 100}
        self._cat_enabled_vars: dict[str, tk.BooleanVar] = {}
        self._cat_target_vars: dict[str, tk.StringVar] = {}
        for cat in FAUNA_CATEGORY_KEYS:
            enabled = cat in existing_targets
            default_tgt = existing_targets.get(cat, 100)
            self._cat_enabled_vars[cat] = tk.BooleanVar(value=enabled)
            self._cat_target_vars[cat] = tk.StringVar(value=str(default_tgt))

        self._all_three_var = tk.BooleanVar(
            value=all(self._cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        )
        first_tgt = next(iter(existing_targets.values()), 100)
        init_slider = max(ORDER_SLIDER_MIN, min(ORDER_SLIDER_MAX, int(first_tgt)))
        self._slider_var = tk.IntVar(value=init_slider)
        self._slider_readout_var = tk.StringVar(value=str(init_slider))
        self._batch_count_var = tk.StringVar(value="1")
        self._customer_name_var = tk.StringVar(
            value=(edit_order.customer_name or "") if edit_order is not None else ""
        )
        self._customer_uid_var = tk.StringVar(
            value=(edit_order.customer_uid or "") if edit_order is not None else ""
        )
        self._assignee_var = tk.StringVar(
            value=(edit_order.assignee or "") if edit_order is not None else ""
        )
        self._note_var = tk.StringVar(
            value=(edit_order.note or "") if edit_order is not None else ""
        )
        self._error_var = tk.StringVar(value="")

        self._cards: list[Any] = []
        self._cat_checkboxes: dict[str, Any] = {}
        self._scroll_canvas: Any = None
        self._scroll_body: Any = None
        self._scroll_win_id: Any = None
        self._build_ui()
        self._apply_window_chrome()
        self.window.bind("<Escape>", lambda _e: self.close())

    def _t(self, key: str, **kwargs: object) -> str:
        return i18n_t(key, self._locale, **kwargs)

    def _build_ui(self) -> None:
        tk = self._tk
        from tkinter import ttk as _ttk

        p = self._palette

        outer = tk.Frame(self.window, bg=p.window_bg, padx=18, pady=14, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True)

        title_txt = (
            self._t("orders.dialog_edit_title", code=self._edit_order.order_code)
            if self._edit_order is not None
            else self._t("orders.dialog_add_title")
        )
        tk.Label(
            outer,
            text=title_txt,
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 13, "bold"),
        ).pack(anchor="w")

        if self._edit_order is not None and self._edit_order.status in (OrderStatus.ACTIVE, OrderStatus.PAUSED):
            tk.Label(
                outer,
                text=self._t("orders.dialog_edit_preserve_hint"),
                bg=p.window_bg,
                fg=p.accent_gold if p.is_dark else p.badge_fg,
                font=(p.font_family, 8),
                wraplength=470,
                justify="left",
            ).pack(anchor="w", pady=(2, 8))
        else:
            tk.Frame(outer, bg=p.window_bg, height=6, bd=0, highlightthickness=0).pack(fill="x")

        scroll_wrap = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        scroll_wrap.pack(fill="both", expand=True)

        scroll_cv = tk.Canvas(scroll_wrap, bg=p.window_bg, bd=0, highlightthickness=0)
        scroll_cv.pack(side="left", fill="both", expand=True)
        sb_slot = tk.Frame(scroll_wrap, width=10, bg=p.window_bg, bd=0, highlightthickness=0)
        sb_slot.pack_propagate(False)
        sb_slot.pack(side="right", fill="y", padx=(4, 0))
        sb = _ttk.Scrollbar(sb_slot, orient="vertical", command=scroll_cv.yview, style="PEP.Vertical.TScrollbar")

        def _on_modal_yscroll(first: str, last: str) -> None:
            try:
                sb.set(first, last)
                needs = not (float(first) <= 0.001 and float(last) >= 0.999)
                if needs and not sb.winfo_manager():
                    sb.pack(fill="both", expand=True)
                elif not needs and sb.winfo_manager():
                    sb.pack_forget()
            except Exception:
                pass

        scroll_cv.configure(yscrollcommand=_on_modal_yscroll)
        form_host = tk.Frame(scroll_cv, bg=p.window_bg, bd=0, highlightthickness=0)
        scroll_win = scroll_cv.create_window((0, 0), window=form_host, anchor="nw")
        self._scroll_canvas = scroll_cv
        self._scroll_body = form_host
        self._scroll_win_id = scroll_win

        def _sync_modal_scroll(_e=None) -> None:
            try:
                if not scroll_cv.winfo_exists() or not form_host.winfo_exists():
                    return
                vw = max(1, int(scroll_cv.winfo_width()))
                vh = max(1, int(scroll_cv.winfo_height()))
                if vw > 1:
                    scroll_cv.itemconfigure(scroll_win, width=vw)
                ch = max(1, int(form_host.winfo_reqheight()))
                scroll_cv.configure(scrollregion=(0, 0, max(vw, int(form_host.winfo_reqwidth())), max(ch, vh)))
                if ch <= vh:
                    scroll_cv.yview_moveto(0.0)
            except Exception:
                pass

        def _on_modal_wheel(event=None) -> str:
            try:
                if not scroll_cv.winfo_exists() or not form_host.winfo_exists():
                    return "break"
                _sync_modal_scroll()
                ch = max(1, int(form_host.winfo_reqheight()))
                vh = max(1, int(scroll_cv.winfo_height()))
                if ch <= vh:
                    scroll_cv.yview_moveto(0.0)
                    return "break"
                raw_d = getattr(event, "delta", 0)
                try:
                    d_val = float(int(raw_d))
                except (TypeError, ValueError):
                    d_val = 0.0
                if d_val == 0.0:
                    num = getattr(event, "num", None)
                    d_val = 120.0 if num in (4, "4") else (-120.0 if num in (5, "5") else 0.0)
                if d_val == 0.0:
                    return "break"
                step_px = -(d_val / 120.0) * 52.0
                cur_px = float(scroll_cv.yview()[0]) * float(ch)
                max_px = max(0.0, float(ch - vh))
                nxt_px = max(0.0, min(max_px, cur_px + step_px))
                scroll_cv.yview_moveto(nxt_px / float(ch))
            except Exception:
                pass
            return "break"

        self._on_modal_wheel = _on_modal_wheel
        self._sync_modal_scroll = _sync_modal_scroll
        form_host.bind("<Configure>", _sync_modal_scroll)
        scroll_cv.bind("<Configure>", _sync_modal_scroll)
        self.window.bind("<MouseWheel>", _on_modal_wheel, add="+")
        self.window.bind("<Button-4>", _on_modal_wheel, add="+")
        self.window.bind("<Button-5>", _on_modal_wheel, add="+")

        cat_card = self._ui["RoundedCard"](form_host, palette=p, parent_bg=p.window_bg, padx=14, pady=12)
        cat_card.pack(fill="x", pady=(0, 10))
        self._cards.append(cat_card)

        cat_hdr = tk.Frame(cat_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        cat_hdr.pack(fill="x", pady=(0, 8))
        tk.Label(
            cat_hdr,
            text=self._t("orders.form_categories_label"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
        ).pack(side="left")

        self.all_three_btn = self._ui["CozyCapsuleButton"](
            cat_hdr,
            text=self._t("orders.btn_all_three"),
            command=self.toggle_all_three,
            palette=p,
            variant="primary" if self._all_three_var.get() else "secondary",
            parent_bg=p.card_bg,
            height=26,
            min_width=72,
            padx=10,
            font_size=8,
            bold=True,
        )
        self.all_three_btn.pack(side="right")

        self._cat_entries: dict[str, Any] = {}
        self._cat_steppers: dict[str, tuple[Any, Any]] = {}
        for cat in FAUNA_CATEGORY_KEYS:
            row = tk.Frame(cat_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
            row.pack(fill="x", pady=5)

            chk = self._build_cozy_checkbox(
                row,
                variable=self._cat_enabled_vars[cat],
                command=lambda c=cat: self._on_cat_toggle(c),
            )
            chk.pack(side="left", padx=(0, 8))
            self._cat_checkboxes[cat] = chk

            def _toggle_row(_ev=None, c=cat):
                var = self._cat_enabled_vars[c]
                var.set(not var.get())
                self._on_cat_toggle(c)

            if self._get_icon_photo is not None:
                photo = self._get_icon_photo(FAUNA_CATEGORY_ICON_KEYS[cat], 20)
                if photo is not None:
                    self._icon_refs.append(photo)
                    icon_lbl = tk.Label(row, image=photo, bg=p.card_bg, bd=0, cursor="hand2")
                    icon_lbl.pack(side="left", padx=(0, 6))
                    icon_lbl.bind("<Button-1>", _toggle_row)

            name_lbl = tk.Label(
                row,
                text=localize_order_category(cat, self._locale),
                bg=p.card_bg,
                fg=p.fg,
                font=(p.font_family, 9, "bold"),
                width=14,
                anchor="w",
                cursor="hand2",
            )
            name_lbl.pack(side="left")
            name_lbl.bind("<Button-1>", _toggle_row)

            if self._edit_order is not None and cat in self._edit_order.categories:
                prog = self._edit_order.categories[cat]
                tk.Label(
                    row,
                    text=f"({prog.count}/{prog.target})",
                    bg=p.card_bg,
                    fg=p.muted,
                    font=(p.font_family, 8),
                ).pack(side="left", padx=(0, 8))

            ctrl_box = tk.Frame(row, bg=p.card_bg, bd=0, highlightthickness=0)
            ctrl_box.pack(side="right")

            minus_btn = self._ui["CozyCapsuleButton"](
                ctrl_box,
                text="-",
                command=lambda c=cat: self._nudge_cat_target(c, -10),
                palette=p,
                variant="secondary",
                parent_bg=p.card_bg,
                height=30,
                min_width=30,
                padx=6,
                font_size=10,
                bold=True,
            )
            minus_btn.pack(side="left", padx=(0, 5))

            entry = self._ui["CozyEntry"](
                ctrl_box,
                textvariable=self._cat_target_vars[cat],
                palette=p,
                parent_bg=p.card_bg,
                width=8,
                height=34,
                pixel_width=96,
            )
            entry.entry.configure(justify="center", font=(p.font_family, 10, "bold"))
            entry.entry.bind("<KeyPress>", lambda ev, c=cat: self._on_cat_entry_keypress(c, ev), add="+")
            entry.pack(side="left")
            self._cat_entries[cat] = entry

            plus_btn = self._ui["CozyCapsuleButton"](
                ctrl_box,
                text="+",
                command=lambda c=cat: self._nudge_cat_target(c, 10),
                palette=p,
                variant="secondary",
                parent_bg=p.card_bg,
                height=30,
                min_width=30,
                padx=6,
                font_size=10,
                bold=True,
            )
            plus_btn.pack(side="left", padx=(5, 0))
            self._cat_steppers[cat] = (minus_btn, plus_btn)

        tk.Frame(cat_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=(8, 8))
        presets_row = tk.Frame(cat_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        presets_row.pack(fill="x", pady=(0, 6))
        tk.Label(
            presets_row,
            text=self._t("orders.form_quick_presets"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8, "bold"),
        ).pack(side="left", padx=(0, 8))
        self.preset_buttons: dict[int, Any] = {}
        for val in ORDER_TARGET_PRESETS:
            pbtn = self._ui["CozyCapsuleButton"](
                presets_row,
                text=str(val),
                command=lambda v=val: self.apply_quick_target(v),
                palette=p,
                variant="secondary",
                parent_bg=p.card_bg,
                height=26,
                min_width=44,
                padx=8,
                font_size=8,
                bold=False,
            )
            pbtn.pack(side="left", padx=2)
            self.preset_buttons[val] = pbtn

        slider_row = tk.Frame(cat_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        slider_row.pack(fill="x", pady=(4, 0))
        tk.Label(
            slider_row,
            text=f"{ORDER_SLIDER_MIN}",
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
        ).pack(side="left")
        self.target_slider = self._ui["CozySlider"](
            slider_row,
            variable=self._slider_var,
            from_=ORDER_SLIDER_MIN,
            to=ORDER_SLIDER_MAX,
            step=10,
            command=self._on_slider_changed,
            palette=p,
            parent_bg=p.card_bg,
            width=320,
            height=26,
        )
        self.target_slider.pack(side="left", fill="x", expand=True, padx=8)
        tk.Label(
            slider_row,
            text=f"{ORDER_SLIDER_MAX}",
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
        ).pack(side="left", padx=(0, 10))
        self._slider_readout_lbl = tk.Label(
            slider_row,
            textvariable=self._slider_readout_var,
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 9, "bold"),
            width=5,
            padx=6,
            pady=3,
            anchor="center",
        )
        self._slider_readout_lbl.pack(side="right")

        meta_card = self._ui["RoundedCard"](form_host, palette=p, parent_bg=p.window_bg, padx=14, pady=12)
        meta_card.pack(fill="x", pady=(0, 8))
        self._cards.append(meta_card)

        def _add_field(
            label_text: str,
            var,
            *,
            placeholder: str = "",
            width: int = 24,
            pixel_width: int = 230,
            hint: str = "",
        ):
            r = tk.Frame(meta_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
            r.pack(fill="x", pady=4)
            left = tk.Frame(r, bg=p.card_bg, bd=0, highlightthickness=0)
            left.pack(side="left", fill="x", expand=True, padx=(0, 12))
            tk.Label(
                left,
                text=label_text,
                bg=p.card_bg,
                fg=p.fg,
                font=(p.font_family, 9, "bold"),
            ).pack(anchor="w")
            if hint:
                tk.Label(
                    left,
                    text=hint,
                    bg=p.card_bg,
                    fg=p.muted,
                    font=(p.font_family, 8),
                ).pack(anchor="w")
            ent = self._ui["CozyEntry"](
                r,
                textvariable=var,
                palette=p,
                parent_bg=p.card_bg,
                placeholder=placeholder,
                width=width,
                height=32,
                pixel_width=pixel_width,
            )
            ent.pack(side="right")
            return ent

        if self._edit_order is None:
            self.batch_entry = _add_field(
                self._t("orders.form_order_count"),
                self._batch_count_var,
                width=8,
                pixel_width=94,
                hint=self._t("orders.form_order_count_hint"),
            )
            self.batch_entry.entry.configure(justify="center", font=(p.font_family, 10, "bold"))
        self.name_entry = _add_field(
            self._t("orders.form_customer_name"),
            self._customer_name_var,
            placeholder=self._t("orders.form_optional"),
            pixel_width=236,
        )
        self.uid_entry = _add_field(
            self._t("orders.form_customer_uid"),
            self._customer_uid_var,
            placeholder=self._t("orders.form_optional"),
            hint=self._t("orders.form_customer_uid_hint"),
            pixel_width=236,
        )
        self.assignee_entry = _add_field(
            self._t("orders.form_assignee"),
            self._assignee_var,
            placeholder=self._t("orders.form_optional"),
            pixel_width=236,
        )
        self.note_entry = _add_field(
            self._t("orders.form_note"),
            self._note_var,
            placeholder=self._t("orders.form_optional"),
            pixel_width=236,
        )

        self._error_lbl = tk.Label(
            outer,
            textvariable=self._error_var,
            bg=p.window_bg,
            fg=p.danger_fg,
            font=(p.font_family, 8, "bold"),
            anchor="w",
            wraplength=470,
            justify="left",
        )
        self._error_lbl.pack(fill="x", pady=(0, 6))

        footer = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x")

        cancel_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("orders.btn_dialog_cancel"),
            command=self.close,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=34,
            min_width=90,
            padx=14,
        )
        cancel_btn.pack(side="left")

        if self._edit_order is not None:
            self.save_btn = self._ui["CozyCapsuleButton"](
                footer,
                text=self._t("orders.btn_save_changes"),
                command=lambda: self.submit(start_now=False),
                palette=p,
                variant="primary",
                parent_bg=p.window_bg,
                height=34,
                min_width=130,
                padx=16,
                bold=True,
            )
            self.save_btn.pack(side="right")
        else:
            self.add_queue_btn = self._ui["CozyCapsuleButton"](
                footer,
                text=self._t("orders.btn_create_order"),
                command=lambda: self.submit(start_now=False),
                palette=p,
                variant="primary",
                parent_bg=p.window_bg,
                height=34,
                min_width=142,
                padx=16,
                bold=True,
            )
            self.add_queue_btn.pack(side="right")
        self._sync_preset_chip_highlights()
        try:
            form_host.update_idletasks()
            req_h = max(320, int(form_host.winfo_reqheight()))
            req_w = max(500, int(form_host.winfo_reqwidth()))
            scroll_cv.configure(width=req_w, height=min(req_h, 460))
            _sync_modal_scroll()
        except Exception:
            pass

    def _apply_window_chrome(self) -> None:
        """Apply Logo A1 icon and dark espresso DWM titlebar/border chrome."""
        try:
            from .manager_window import (
                _apply_win32_dark_titlebar,
                _apply_win32_dialog_chrome,
                _apply_win32_window_icons,
                _destroy_win32_hicons,
            )

            if self._hicon_handles:
                _destroy_win32_hicons(self._hicon_handles)
                self._hicon_handles.clear()
            h_big, h_small, icon_photo = _apply_win32_window_icons(
                self.window,
                self._ico_path,
                self._logo_path,
            )
            if h_big:
                self._hicon_handles.append(h_big)
            if h_small:
                self._hicon_handles.append(h_small)
            if icon_photo is not None:
                self._window_icon_photo = icon_photo
            p = self._palette
            _apply_win32_dialog_chrome(self.window, hide_minmax=True)
            _apply_win32_dark_titlebar(
                self.window,
                p.is_dark,
                p.window_border,
                caption_hex=p.header_bg,
                text_hex=p.fg,
            )
        except Exception:
            pass

    def _sync_preset_chip_highlights(self) -> None:
        btns = getattr(self, "preset_buttons", None)
        if not btns:
            return
        active_vals: set[int] = set()
        for cat in FAUNA_CATEGORY_KEYS:
            if self._cat_enabled_vars[cat].get():
                try:
                    active_vals.add(int(self._cat_target_vars[cat].get().strip()))
                except (TypeError, ValueError):
                    pass
        matched = next(iter(active_vals)) if len(active_vals) == 1 else None
        for val, btn in btns.items():
            is_act = matched == val
            try:
                btn.configure(variant="primary" if is_act else "secondary", bold=is_act)
            except Exception:
                pass

    def _on_cat_toggle(self, _cat: str) -> None:
        all_on = all(self._cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        self._all_three_var.set(all_on)
        self.all_three_btn.configure(variant="primary" if all_on else "secondary", bold=all_on)
        self._sync_preset_chip_highlights()

    def _on_cat_entry_keypress(self, cat: str, event=None) -> None:
        """Auto-enable a category row when the user types digits directly into its box."""
        ch = getattr(event, "char", "") or ""
        if ch.isdigit() and not self._cat_enabled_vars[cat].get():
            self._cat_enabled_vars[cat].set(True)
            self._on_cat_toggle(cat)

    def _nudge_cat_target(self, cat: str, delta: int) -> None:
        """Adjust a single category's target independently via its -/+ stepper buttons."""
        if not self._cat_enabled_vars[cat].get():
            self._cat_enabled_vars[cat].set(True)
            self._on_cat_toggle(cat)
        try:
            cur = int(self._cat_target_vars[cat].get().strip() or "0")
        except (TypeError, ValueError):
            cur = 100
        nxt = max(1, cur + int(delta))
        self._cat_target_vars[cat].set(str(nxt))
        self._sync_preset_chip_highlights()

    def toggle_all_three(self) -> bool:
        """Toggle all 3 fauna category rows on or off together."""
        all_on = all(self._cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        new_state = not all_on
        for cat in FAUNA_CATEGORY_KEYS:
            self._cat_enabled_vars[cat].set(new_state)
        self._all_three_var.set(new_state)
        self.all_three_btn.configure(variant="primary" if new_state else "secondary", bold=new_state)
        self._sync_preset_chip_highlights()
        return new_state

    def apply_quick_target(self, value: int) -> None:
        """Apply a preset chip or slider target to all currently checked categories."""
        clamped = max(1, int(value))
        self._updating_bulk = True
        try:
            self._slider_var.set(max(ORDER_SLIDER_MIN, min(ORDER_SLIDER_MAX, clamped)))
            self._slider_readout_var.set(str(clamped))
            for cat in FAUNA_CATEGORY_KEYS:
                if self._cat_enabled_vars[cat].get():
                    self._cat_target_vars[cat].set(str(clamped))
        finally:
            self._updating_bulk = False
        self._sync_preset_chip_highlights()

    def _on_slider_changed(self, raw_val: Any = None) -> None:
        if self._updating_bulk:
            return
        try:
            src = self._slider_var.get() if raw_val is None else raw_val
            val = int(round(float(src)))
        except (TypeError, ValueError):
            return
        val = max(ORDER_SLIDER_MIN, min(ORDER_SLIDER_MAX, val))
        self._slider_readout_var.set(str(val))
        for cat in FAUNA_CATEGORY_KEYS:
            if self._cat_enabled_vars[cat].get():
                self._cat_target_vars[cat].set(str(val))
        self._sync_preset_chip_highlights()

    def _sync_entries_to_vars(self) -> None:
        """Flush live Entry contents into their backing StringVars before validation."""
        for ent in (
            *self._cat_entries.values(),
            getattr(self, "batch_entry", None),
            getattr(self, "name_entry", None),
            getattr(self, "uid_entry", None),
            getattr(self, "assignee_entry", None),
            getattr(self, "note_entry", None),
        ):
            if ent is not None and hasattr(ent, "sync_to_var"):
                try:
                    ent.sync_to_var()
                except Exception:
                    pass

    def _parse_targets(self) -> dict[str, int] | None:
        targets: dict[str, int] = {}
        for cat in FAUNA_CATEGORY_KEYS:
            if not self._cat_enabled_vars[cat].get():
                continue
            raw = self._cat_target_vars[cat].get().strip()
            try:
                val = int(raw)
            except (TypeError, ValueError):
                self._error_var.set(self._t("orders.error_invalid_target"))
                return None
            if val < 1:
                self._error_var.set(self._t("orders.error_invalid_target"))
                return None
            targets[cat] = val
        if not targets:
            self._error_var.set(self._t("orders.error_select_category"))
            return None
        return targets

    def submit(self, *, start_now: bool = False) -> bool:
        """Validate form fields and commit create/edit directly to ``OrderManager``."""
        self._error_var.set("")
        self._sync_entries_to_vars()
        targets = self._parse_targets()
        if targets is None:
            return False

        raw_name = self._customer_name_var.get().strip() or None
        raw_uid = self._customer_uid_var.get().strip() or None
        raw_assignee = self._assignee_var.get().strip() or None
        raw_note = self._note_var.get().strip() or None

        try:
            if self._edit_order is not None:
                edited = self._manager.edit_order(
                    self._edit_order.order_id,
                    targets=targets,
                    customer_name=raw_name,
                    customer_uid=raw_uid,
                    assignee=raw_assignee,
                    note=raw_note,
                )
                self.result_orders = [edited]
                self.result_action = "edited"
            else:
                try:
                    batch_count = int(self._batch_count_var.get().strip() or "1")
                except (TypeError, ValueError):
                    self._error_var.set(self._t("orders.error_invalid_batch"))
                    return False
                if batch_count < 1 or batch_count > 100:
                    self._error_var.set(self._t("orders.error_invalid_batch"))
                    return False
                created = self._manager.create_order_batch(
                    targets,
                    order_count=batch_count,
                    customer_name=raw_name,
                    customer_uid=raw_uid,
                    assignee=raw_assignee,
                    note=raw_note,
                    start_immediately=bool(start_now),
                )
                self.result_orders = created
                self.result_action = "started" if start_now else "queued"
        except OrderError as exc:
            self._error_var.set(str(exc))
            return False

        cb = self._on_saved
        action = self.result_action or "saved"
        self.close()
        if cb is not None:
            cb(action)
        return True

    def _build_cozy_checkbox(self, master, *, variable, command):
        """Render a cozy antialiased themed rounded checkbox (zero ugly white OS square)."""
        tk = self._tk
        p = self._palette
        sz = 20
        canvas = tk.Canvas(
            master,
            width=sz,
            height=sz,
            bg=p.card_bg,
            bd=0,
            highlightthickness=0,
            takefocus=1,
            cursor="hand2",
        )
        state = {"hovered": False, "photo": None}

        def _hex_rgba(hex_str: str, alpha: int = 255) -> tuple[int, int, int, int]:
            raw = str(hex_str or "").strip().lstrip("#")
            if len(raw) == 6:
                return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), alpha)
            return (245, 196, 81, alpha)

        def _redraw(*_args) -> None:
            if not canvas.winfo_exists():
                return
            checked = bool(variable.get())
            hovered = bool(state["hovered"])
            fill_hex = (
                (p.accent_gold_hover if hovered else p.accent_gold)
                if checked
                else (p.card_hover if hovered else p.input_bg)
            )
            border_hex = (
                fill_hex
                if checked
                else (p.input_focus if hovered else p.input_border)
            )
            canvas.delete("all")
            try:
                from PIL import Image, ImageDraw, ImageTk

                ckey = (_checkbox_root_id(canvas), sz, checked, fill_hex, border_hex, p.card_bg, p.accent_gold_fg)
                photo = _CHECKBOX_PHOTO_CACHE.get(ckey)
                if photo is not None:
                    _CHECKBOX_PHOTO_CACHE.move_to_end(ckey)
                else:
                    scale = 4
                    w = h = sz * scale
                    img = Image.new("RGBA", (w, h), _hex_rgba(p.card_bg, 255))
                    d = ImageDraw.Draw(img)
                    inset = 1 * scale
                    rad = 5 * scale
                    d.rounded_rectangle(
                        (inset, inset, w - inset - 1, h - inset - 1),
                        radius=rad,
                        fill=_hex_rgba(fill_hex, 255),
                        outline=_hex_rgba(border_hex, 255),
                        width=max(2, round(1.5 * scale)),
                    )
                    if checked:
                        chk_col = _hex_rgba(p.accent_gold_fg, 255)
                        lw = max(3, round(2.2 * scale))
                        d.line(
                            [
                                (round(0.25 * w), round(0.52 * h)),
                                (round(0.43 * w), round(0.70 * h)),
                                (round(0.76 * w), round(0.32 * h)),
                            ],
                            fill=chk_col,
                            width=lw,
                            joint="curve",
                        )
                    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
                    photo = ImageTk.PhotoImage(img.resize((sz, sz), resampling), master=canvas.winfo_toplevel())
                    _CHECKBOX_PHOTO_CACHE[ckey] = photo
                    while len(_CHECKBOX_PHOTO_CACHE) > _CHECKBOX_CACHE_MAX:
                        _CHECKBOX_PHOTO_CACHE.popitem(last=False)
                state["photo"] = photo
                canvas.create_image(0, 0, anchor="nw", image=photo)
            except Exception:
                canvas.create_rectangle(2, 2, sz - 2, sz - 2, fill=fill_hex, outline=border_hex, width=1.5)
                if checked:
                    canvas.create_line(5, 10, 9, 14, 15, 6, fill=p.accent_gold_fg, width=2.2)

        def _toggle(_event=None):
            variable.set(not bool(variable.get()))
            _redraw()
            if callable(command):
                command()
            return "break"

        canvas.bind("<Button-1>", _toggle)
        canvas.bind("<space>", _toggle)
        canvas.bind("<Return>", _toggle)
        canvas.bind("<Enter>", lambda _e: (state.__setitem__("hovered", True), _redraw()))
        canvas.bind("<Leave>", lambda _e: (state.__setitem__("hovered", False), _redraw()))
        try:
            variable.trace_add("write", _redraw)
        except Exception:
            pass
        _redraw()
        return canvas

    def _ensure_cards_lifted(self, *, redraw_cards: bool = False, erase: bool = False) -> None:
        """Guarantee RoundedCard bodies stay strictly above card background canvases on Win32."""
        try:
            if not self.window.winfo_exists():
                return
            for card in self._cards:
                if not card.winfo_exists():
                    continue
                if redraw_cards and hasattr(card, "_redraw"):
                    card._redraw(force=True, allow_pil=True)
                bg_canvas = getattr(card, "_bg_canvas", None)
                body = getattr(card, "body", None)
                if bg_canvas is not None and bg_canvas.winfo_exists():
                    self._tk.Misc.lower(bg_canvas)
                if body is not None and body.winfo_exists():
                    self._tk.Misc.lift(body)
            from .manager_window import _redraw_win32_window_tree

            _redraw_win32_window_tree(self.window, erase=erase)
        except Exception:
            pass

    def show(self) -> None:
        try:
            from .manager_window import _center_geometry_over_parent

            dw, dh, px, py = _center_geometry_over_parent(
                self.window,
                self._parent,
                560,
                470,
                pad_w=14,
                pad_h=14,
            )
            self.window.geometry(f"{dw}x{dh}{px:+d}{py:+d}")
            self.window.update_idletasks()
            self._ensure_cards_lifted(redraw_cards=True, erase=False)
            self._apply_window_chrome()
            self.window.deiconify()
            self.window.update_idletasks()
            self._apply_window_chrome()
            self._ensure_cards_lifted(redraw_cards=True, erase=True)
            self.window.update()
            self.window.lift()
            self.window.focus_force()
            self.window.grab_set()
            self.window.after(65, lambda: self._ensure_cards_lifted(redraw_cards=False, erase=False))
            for cat in FAUNA_CATEGORY_KEYS:
                if self._cat_enabled_vars[cat].get() and cat in self._cat_entries:
                    self._cat_entries[cat].entry.focus_set()
                    self._cat_entries[cat].entry.select_range(0, "end")
                    break
        except Exception:
            pass

    def close(self) -> None:
        if self._hicon_handles:
            try:
                from .manager_window import _destroy_win32_hicons

                _destroy_win32_hicons(self._hicon_handles)
            except Exception:
                pass
            self._hicon_handles.clear()
        try:
            if self.window.winfo_exists():
                self.window.grab_release()
                self.window.destroy()
        except Exception:
            pass


__all__ = [
    "FAUNA_CATEGORY_I18N_KEYS",
    "FAUNA_CATEGORY_ICON_KEYS",
    "ORDER_SLIDER_MAX",
    "ORDER_SLIDER_MIN",
    "ORDER_TARGET_PRESETS",
    "QUICK_ORDER_PRESETS",
    "OrderFormDialog",
    "build_orders_history_rows",
    "build_orders_tab_state_signatures",
    "format_order_items_detail",
    "format_order_timestamp",
    "localize_order_category",
    "localize_order_status",
]
