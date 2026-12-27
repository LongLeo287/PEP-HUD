# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure projection helpers and Add/Edit dialog for the ManagerWindow Orders tab.

Kept focused and decoupled so order formatting, Streamer Mode masking, and
create/edit validation are straightforward to maintain and unit-test.
"""

from __future__ import annotations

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
            active.status.value,
            tuple(active.categories.keys()),
            bool(active.note),
            batch_key,
            locale,
        )
        active_values = (
            active.order_id,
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

        # Initialize form variables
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

        self._build_ui()
        self._apply_window_chrome()
        self.window.bind("<Escape>", lambda _e: self.close())

    def _t(self, key: str, **kwargs: object) -> str:
        return i18n_t(key, self._locale, **kwargs)

    def _build_ui(self) -> None:
        tk = self._tk
        p = self._palette

        outer = tk.Frame(self.window, bg=p.window_bg, padx=18, pady=14, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True)

        # Title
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
                fg=p.accent_gold,
                font=(p.font_family, 8),
                wraplength=470,
                justify="left",
            ).pack(anchor="w", pady=(2, 8))
        else:
            tk.Frame(outer, bg=p.window_bg, height=6, bd=0, highlightthickness=0).pack(fill="x")

        # Card 1: Categories + All 3 + Preset Chips + Slider
        cat_card = self._ui["RoundedCard"](outer, palette=p, parent_bg=p.window_bg, padx=14, pady=12)
        cat_card.pack(fill="x", pady=(0, 10))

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

            chk = tk.Checkbutton(
                row,
                variable=self._cat_enabled_vars[cat],
                command=lambda c=cat: self._on_cat_toggle(c),
                bg=p.card_bg,
                activebackground=p.card_bg,
                fg=p.fg,
                activeforeground=p.fg,
                selectcolor=p.input_bg,
                bd=0,
                highlightthickness=0,
                takefocus=True,
                cursor="hand2",
            )
            chk.pack(side="left", padx=(0, 4))

            if self._get_icon_photo is not None:
                photo = self._get_icon_photo(FAUNA_CATEGORY_ICON_KEYS[cat], 20)
                if photo is not None:
                    self._icon_refs.append(photo)
                    tk.Label(row, image=photo, bg=p.card_bg, bd=0).pack(side="left", padx=(0, 6))

            tk.Label(
                row,
                text=localize_order_category(cat, self._locale),
                bg=p.card_bg,
                fg=p.fg,
                font=(p.font_family, 9, "bold"),
                width=14,
                anchor="w",
            ).pack(side="left")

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

        # Quick preset chips row (10 / 50 / 100 / 200 / 500 / 1000)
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

        # Cozy honey-gold quick slider (10 - 1000) + live numeric readout pill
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
            fg=p.accent_gold,
            font=(p.font_family, 9, "bold"),
            width=5,
            padx=6,
            pady=3,
            anchor="center",
        )
        self._slider_readout_lbl.pack(side="right")

        # Card 2: Order count (create mode only) + Customer Name + Customer UID + Note
        meta_card = self._ui["RoundedCard"](outer, palette=p, parent_bg=p.window_bg, padx=14, pady=12)
        meta_card.pack(fill="x", pady=(0, 8))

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

        # Inline validation error label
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

        # Action footer buttons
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
            has_active = self._manager.active_order is not None
            self.add_start_btn = self._ui["CozyCapsuleButton"](
                footer,
                text=self._t("orders.btn_add_and_start"),
                command=lambda: self.submit(start_now=True),
                palette=p,
                variant="primary",
                parent_bg=p.window_bg,
                height=34,
                min_width=142,
                padx=14,
                bold=True,
            )
            self.add_start_btn.pack(side="right", padx=(8, 0))
            if has_active:
                self.add_start_btn.configure(state="disabled")

            self.add_queue_btn = self._ui["CozyCapsuleButton"](
                footer,
                text=self._t("orders.btn_add_to_queue"),
                command=lambda: self.submit(start_now=False),
                palette=p,
                variant="secondary" if not has_active else "primary",
                parent_bg=p.window_bg,
                height=34,
                min_width=126,
                padx=14,
                bold=has_active,
            )
            self.add_queue_btn.pack(side="right")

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

    def _on_cat_toggle(self, _cat: str) -> None:
        all_on = all(self._cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        self._all_three_var.set(all_on)
        self.all_three_btn.configure(variant="primary" if all_on else "secondary")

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

    def toggle_all_three(self) -> bool:
        """Toggle all 3 fauna category rows on or off together."""
        all_on = all(self._cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        new_state = not all_on
        for cat in FAUNA_CATEGORY_KEYS:
            self._cat_enabled_vars[cat].set(new_state)
        self._all_three_var.set(new_state)
        self.all_three_btn.configure(variant="primary" if new_state else "secondary")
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

    def show(self) -> None:
        try:
            from .manager_window import _center_geometry_over_parent, _redraw_win32_window_tree

            dw, dh, px, py = _center_geometry_over_parent(
                self.window,
                self._parent,
                560,
                470,
                pad_w=14,
                pad_h=14,
            )
            self.window.geometry(f"{dw}x{dh}{px:+d}{py:+d}")
            self._apply_window_chrome()
            self.window.deiconify()
            self.window.update_idletasks()
            self._apply_window_chrome()
            _redraw_win32_window_tree(self.window, erase=False)
            self.window.lift()
            self.window.focus_force()
            self.window.grab_set()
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
