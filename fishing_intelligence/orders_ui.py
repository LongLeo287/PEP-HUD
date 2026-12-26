# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure projection helpers and Add/Edit dialog for the ManagerWindow Orders tab.

Kept focused and decoupled so order formatting, Streamer Mode masking, and
create/edit validation are straightforward to maintain and unit-test.
"""

from __future__ import annotations

from datetime import datetime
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
from .orders_overlay_render import format_elapsed_hms
from .overlay_history import os_local_time
from .ui_theme import ManagerPalette


ORDER_TARGET_PRESETS: tuple[int, ...] = (10, 50, 100, 200, 500, 1000)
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


def build_orders_history_rows(
    manager: OrderManager,
    *,
    status_filter: str = "all",
    query: str = "",
    streamer_mode: bool = False,
    locale: str = DEFAULT_LANGUAGE,
) -> list[dict[str, Any]]:
    """Build Streamer-Mode-safe table rows for the Orders History table."""
    filt = str(status_filter or "all").strip().casefold()
    if filt not in ("queued", "completed", "cancelled", "all"):
        filt = "all"
    records = manager.filter_orders(status=filt, query=query or None)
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
        rows.append(
            {
                "order_id": disp["order_id"],
                "order_code": disp["order_code"],
                "completed_at": format_order_timestamp(ts_raw),
                "customer": disp.get("customer_name") or "—",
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
        self.result_action: str | None = None
        self.result_orders: list[Order] = []
        self._updating_bulk = False
        self._icon_refs: list[Any] = []

        p = palette
        self.window = tk.Toplevel(parent)
        self.window.withdraw()
        self.window.title(
            self._t("orders.dialog_edit_title", code=edit_order.order_code)
            if edit_order is not None
            else self._t("orders.dialog_add_title")
        )
        self.window.configure(bg=p.window_bg)
        self.window.resizable(False, False)
        self.window.transient(parent)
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
        self._slider_var = tk.IntVar(
            value=max(ORDER_SLIDER_MIN, min(ORDER_SLIDER_MAX, int(first_tgt)))
        )
        self._batch_count_var = tk.StringVar(value="1")
        self._customer_name_var = tk.StringVar(
            value=(edit_order.customer_name or "") if edit_order is not None else ""
        )
        self._customer_uid_var = tk.StringVar(
            value=(edit_order.customer_uid or "") if edit_order is not None else ""
        )
        self._note_var = tk.StringVar(
            value=(edit_order.note or "") if edit_order is not None else ""
        )
        self._error_var = tk.StringVar(value="")

        self._build_ui()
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
        for cat in FAUNA_CATEGORY_KEYS:
            row = tk.Frame(cat_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
            row.pack(fill="x", pady=4)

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

            entry = self._ui["CozyEntry"](
                row,
                textvariable=self._cat_target_vars[cat],
                palette=p,
                parent_bg=p.card_bg,
                width=10,
                height=30,
            )
            entry.pack(side="right")
            self._cat_entries[cat] = entry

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
                height=24,
                min_width=40,
                padx=8,
                font_size=8,
                bold=False,
            )
            pbtn.pack(side="left", padx=2)
            self.preset_buttons[val] = pbtn

        # Quick slider (10 - 1000)
        slider_row = tk.Frame(cat_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        slider_row.pack(fill="x", pady=(2, 0))
        tk.Label(
            slider_row,
            text=f"{ORDER_SLIDER_MIN}",
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
        ).pack(side="left")
        self.target_slider = tk.Scale(
            slider_row,
            from_=ORDER_SLIDER_MIN,
            to=ORDER_SLIDER_MAX,
            resolution=10,
            orient="horizontal",
            variable=self._slider_var,
            command=self._on_slider_changed,
            showvalue=False,
            bg=p.card_bg,
            fg=p.fg,
            troughcolor=p.input_bg,
            activebackground=p.accent_gold,
            highlightthickness=0,
            bd=0,
            sliderlength=16,
            takefocus=True,
        )
        self.target_slider.pack(side="left", fill="x", expand=True, padx=8)
        tk.Label(
            slider_row,
            text=f"{ORDER_SLIDER_MAX}",
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
        ).pack(side="right")

        # Card 2: Order count (create mode only) + Customer Name + Customer UID + Note
        meta_card = self._ui["RoundedCard"](outer, palette=p, parent_bg=p.window_bg, padx=14, pady=12)
        meta_card.pack(fill="x", pady=(0, 8))

        def _add_field(label_text: str, var, *, placeholder: str = "", width: int = 24, hint: str = ""):
            r = tk.Frame(meta_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
            r.pack(fill="x", pady=4)
            left = tk.Frame(r, bg=p.card_bg, bd=0, highlightthickness=0)
            left.pack(side="left", fill="x", expand=True, padx=(0, 10))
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
                height=30,
            )
            ent.pack(side="right")
            return ent

        if self._edit_order is None:
            self.batch_entry = _add_field(
                self._t("orders.form_order_count"),
                self._batch_count_var,
                width=10,
                hint=self._t("orders.form_order_count_hint"),
            )
        self.name_entry = _add_field(
            self._t("orders.form_customer_name"),
            self._customer_name_var,
            placeholder=self._t("orders.form_optional"),
        )
        self.uid_entry = _add_field(
            self._t("orders.form_customer_uid"),
            self._customer_uid_var,
            placeholder=self._t("orders.form_optional"),
            hint=self._t("orders.form_customer_uid_hint"),
        )
        self.note_entry = _add_field(
            self._t("orders.form_note"),
            self._note_var,
            placeholder=self._t("orders.form_optional"),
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

    def _on_cat_toggle(self, _cat: str) -> None:
        all_on = all(self._cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        self._all_three_var.set(all_on)
        self.all_three_btn.configure(variant="primary" if all_on else "secondary")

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
            for cat in FAUNA_CATEGORY_KEYS:
                if self._cat_enabled_vars[cat].get():
                    self._cat_target_vars[cat].set(str(clamped))
        finally:
            self._updating_bulk = False

    def _on_slider_changed(self, raw_val: str) -> None:
        if self._updating_bulk:
            return
        try:
            val = int(round(float(raw_val)))
        except (TypeError, ValueError):
            return
        for cat in FAUNA_CATEGORY_KEYS:
            if self._cat_enabled_vars[cat].get():
                self._cat_target_vars[cat].set(str(val))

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
        targets = self._parse_targets()
        if targets is None:
            return False

        raw_name = self._customer_name_var.get().strip() or None
        raw_uid = self._customer_uid_var.get().strip() or None
        raw_note = self._note_var.get().strip() or None

        try:
            if self._edit_order is not None:
                edited = self._manager.edit_order(
                    self._edit_order.order_id,
                    targets=targets,
                    customer_name=raw_name,
                    customer_uid=raw_uid,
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
            self.window.update_idletasks()
            dw = max(520, self.window.winfo_reqwidth() + 10)
            dh = max(420, self.window.winfo_reqheight() + 10)
            px = self._parent.winfo_rootx() + max(0, (self._parent.winfo_width() - dw) // 2)
            py = self._parent.winfo_rooty() + max(0, (self._parent.winfo_height() - dh) // 2)
            self.window.geometry(f"{dw}x{dh}+{px}+{py}")
            self.window.deiconify()
            self.window.lift()
            self.window.grab_set()
        except Exception:
            pass

    def close(self) -> None:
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
    "OrderFormDialog",
    "build_orders_history_rows",
    "format_order_items_detail",
    "format_order_timestamp",
    "localize_order_category",
    "localize_order_status",
]
