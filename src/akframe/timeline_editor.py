"""分栏式轴库与小型文件编辑器独立窗口（灰黑磨砂主题）。

左栏：轴文件列表（搜索过滤、● 当前使用 / * 未保存标记、多选 Extended Select、
      新建、外部导入、重命名、批量删除二次确认）；
右栏：行号槽 + 实时语法高亮文本编辑器、实时解析状态/提醒气泡、+当前帧插入、
      按帧排序、字号 A-/A+ 调节、保存/另存为/应用到提词器。
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog

from .timeline import _COMMENT_RE, match_frame, parse_lines, strip_markup
from .timeline_store import TimelineEntry, TimelineStore, sort_timeline_text
from .ui_theme import (
    ACCENT, ACCENT_SOFT, CARD, CARD_BORDER, CARD_HI, FAINT, FONT_MONO,
    FONT_UI, GLASS_BORDER, OK, RULE_DIM, SUNKEN, UI_BG, UI_DIM, UI_FG, WARN,
    WINDOW_ALPHA, PillButton,
)
from .win32 import set_frosted_glass, set_round_corners, set_round_corners_on_map

try:
    from tkinterdnd2 import DND_FILES
    _HAS_DND = True
except ImportError:
    DND_FILES = None
    _HAS_DND = False

EDITOR_HELP = (
    '左栏支持 Ctrl/Shift 多选文件进行批量删除，双击条目可直接应用到提词器。\n'
    '右栏格式：每行以帧号开头，例「120 部署银灰」或「1:23.5 开技能」，支持 Markdown 标题/列表；\n'
    '切换文件时未保存修改会暂存在草稿中，不会直接丢失；点「+ 当前帧」可把实时帧号插入光标所在行。'
)


def _ask_name_dialog(parent, title: str, prompt: str, initial: str = '') -> str | None:
    """兼容无边框置顶窗的轻量文件名输入弹窗。"""
    return simpledialog.askstring(title, prompt, initialvalue=initial, parent=parent)


class TimelineEditorDialog:
    """灰黑磨砂分栏轴库与小型编辑器窗口。"""

    MIN_W = 620
    MIN_H = 420
    DEFAULT_W = 760
    DEFAULT_H = 520

    def __init__(
        self,
        parent: tk.Misc,
        store: TimelineStore,
        *,
        active_path: str | None = None,
        initial_text: str = '',
        editor_font_size: int = 11,
        get_current_frame=None,
        on_apply=None,
        on_delete_active=None,
        on_list_change=None,
        on_font_change=None,
        on_close=None,
        dnd_drop_cb=None,
    ) -> None:
        self.parent = parent
        self.store = store
        self._active_path = os.path.abspath(active_path) if active_path else None
        self._current_path: str | None = self._active_path
        self._editor_font_size = max(9, min(18, int(editor_font_size)))
        self._get_current_frame = get_current_frame
        self._on_apply = on_apply
        self._on_delete_active = on_delete_active
        self._on_list_change = on_list_change
        self._on_font_change = on_font_change
        self._on_close = on_close
        self._dnd_drop_cb = dnd_drop_cb

        self._entries: list[TimelineEntry] = []
        self._saved_texts: dict[str, str] = {}
        self._drafts: dict[str, str] = {}
        self._dirty_paths: set[str] = set()
        self._scratch_text: str = initial_text or ''
        self._loading_text = False
        self._hl_after = None
        self._warn_open = False
        self._latest_warnings: list[str] = []
        self._drag_at = None
        self._drag_win = None
        self._resize_at = None
        self._resize_size = None

        self.top = tk.Toplevel(parent)
        self.top.title('轴库与编辑器')
        self.top.configure(bg=GLASS_BORDER)
        self.top.attributes('-topmost', True)
        self.top.overrideredirect(True)
        try:
            self.top.attributes('-alpha', WINDOW_ALPHA)
        except tk.TclError:
            pass
        set_round_corners(self.top)
        set_round_corners_on_map(self.top)
        set_frosted_glass(self.top, border_color=GLASS_BORDER)
        self.top.bind('<Map>', self._on_map, add='+')

        # 1px 外玻璃描边外壳
        self._shell = tk.Frame(self.top, bg=UI_BG, bd=0)
        self._shell.pack(fill='both', expand=True, padx=1, pady=1)

        self._build_header()
        self._build_body()

        self.top.geometry(f'{self.DEFAULT_W}x{self.DEFAULT_H}')
        self.top.protocol('WM_DELETE_WINDOW', self.close)
        self._place_near_parent()

        self.refresh_list()
        if self._current_path and os.path.isfile(self._current_path):
            self._open_file(self._current_path)
        else:
            self._current_path = None
            self._load_into_editor(self._scratch_text, mark_saved=True)
        self.txt_axis.focus_set()

    def _on_map(self, ev) -> None:
        if ev.widget is self.top:
            set_frosted_glass(self.top, border_color=GLASS_BORDER)

    def _place_near_parent(self) -> None:
        self.top.update_idletasks()
        pw = self.parent.winfo_width()
        ph = self.parent.winfo_height()
        px = self.parent.winfo_rootx()
        py = self.parent.winfo_rooty()
        sw = self.top.winfo_screenwidth()
        sh = self.top.winfo_screenheight()
        w, h = self.DEFAULT_W, self.DEFAULT_H
        x = px + pw + 12
        if x + w > sw - 12:
            x = max(12, px - w - 12)
        y = max(12, min(py + ph - h, sh - h - 40))
        self.top.geometry(f'{w}x{h}+{x}+{y}')

    def _build_header(self) -> None:
        bar = tk.Frame(self._shell, bg=CARD, height=34)
        bar.pack(fill='x')
        bar.pack_propagate(False)
        tk.Frame(bar, bg=ACCENT, width=3).pack(side='left', fill='y')
        lb_title = tk.Label(bar, text='轴库与编辑器', bg=CARD, fg=UI_FG, font=(FONT_UI, 10, 'bold'))
        lb_title.pack(side='left', padx=(10, 8))
        self.lb_store_dir = tk.Label(
            bar, text=f'目录: {os.path.basename(self.store.directory) or self.store.directory}',
            bg=CARD, fg=FAINT, font=(FONT_UI, 8),
        )
        self.lb_store_dir.pack(side='left')

        PillButton(bar, '×', self.close, style='ghost', size=10, padx=8, pady=1, parent_bg=CARD).pack(side='right', padx=(2, 6), pady=3)
        PillButton(bar, '?', self._toggle_help, style='ghost', size=9, padx=8, pady=1, parent_bg=CARD).pack(side='right', padx=2, pady=3)

        for w in (bar, lb_title, self.lb_store_dir):
            w.bind('<Button-1>', self._drag_start)
            w.bind('<B1-Motion>', self._drag_move)
            w.bind('<ButtonRelease-1>', self._drag_end)

        self._help_box = tk.Label(
            self._shell, text=EDITOR_HELP, bg=CARD_HI, fg=UI_DIM,
            font=(FONT_UI, 9), justify='left', anchor='w', wraplength=720, padx=12, pady=8,
        )
        tk.Frame(self._shell, bg=RULE_DIM, height=1).pack(fill='x')

    def _build_body(self) -> None:
        body = tk.Frame(self._shell, bg=UI_BG)
        body.pack(fill='both', expand=True, padx=10, pady=(8, 4))

        # ---- 左栏：轴文件列表 ----
        left = tk.Frame(body, bg=CARD, width=232, highlightthickness=1, highlightbackground=CARD_BORDER)
        left.pack(side='left', fill='y', padx=(0, 8))
        left.pack_propagate(False)

        lhead = tk.Frame(left, bg=CARD)
        lhead.pack(fill='x', padx=8, pady=(8, 4))
        tk.Label(lhead, text='轴列表', bg=CARD, fg=UI_FG, font=(FONT_UI, 9, 'bold')).pack(side='left')
        self.lb_list_count = tk.Label(lhead, text='0 个', bg=CARD, fg=FAINT, font=(FONT_UI, 8))
        self.lb_list_count.pack(side='right')

        # 搜索框
        sbox = tk.Frame(left, bg=SUNKEN, highlightthickness=1, highlightbackground=CARD_BORDER)
        sbox.pack(fill='x', padx=8, pady=(0, 6))
        self.search_var = tk.StringVar()
        self.search_var.trace_add('write', lambda *_a: self.refresh_list())
        self.en_search = tk.Entry(
            sbox, textvariable=self.search_var, bg=SUNKEN, fg=UI_FG,
            relief='flat', insertbackground=ACCENT, font=(FONT_UI, 9), bd=3,
        )
        self.en_search.pack(fill='x')

        # 文件操作两排小按钮
        row1 = tk.Frame(left, bg=CARD)
        row1.pack(fill='x', padx=8, pady=(0, 4))
        self.btn_new = PillButton(row1, '+ 新建', self._action_new, style='accent', size=8, padx=8, pady=2, parent_bg=CARD)
        self.btn_new.pack(side='left', padx=(0, 4))
        self.btn_imp = PillButton(row1, '导入…', self._action_import, style='outline', size=8, padx=8, pady=2, parent_bg=CARD)
        self.btn_imp.pack(side='left')

        row2 = tk.Frame(left, bg=CARD)
        row2.pack(fill='x', padx=8, pady=(0, 6))
        self.btn_ren = PillButton(row2, '重命名', self._action_rename, style='ghost', size=8, padx=7, pady=2, parent_bg=CARD)
        self.btn_ren.pack(side='left', padx=(0, 4))
        self.btn_del = PillButton(row2, '删除', self._action_delete, style='danger', size=8, padx=7, pady=2, parent_bg=CARD)
        self.btn_del.pack(side='left')

        list_wrap = tk.Frame(left, bg=SUNKEN, highlightthickness=1, highlightbackground=CARD_BORDER)
        list_wrap.pack(fill='both', expand=True, padx=8, pady=(0, 8))
        self.lb_files = tk.Listbox(
            list_wrap, selectmode='extended', activestyle='none', exportselection=False,
            bg=SUNKEN, fg=UI_FG, selectbackground=ACCENT_SOFT, selectforeground='#ffffff',
            relief='flat', highlightthickness=0, bd=0, font=(FONT_UI, 9),
        )
        sb_list = tk.Scrollbar(list_wrap, orient='vertical', command=self.lb_files.yview,
                               bg=CARD, troughcolor=SUNKEN, width=8, relief='flat', bd=0)
        self.lb_files.configure(yscrollcommand=sb_list.set)
        sb_list.pack(side='right', fill='y')
        self.lb_files.pack(side='left', fill='both', expand=True, padx=3, pady=3)
        self.lb_files.bind('<<ListboxSelect>>', self._on_list_select)
        self.lb_files.bind('<Double-Button-1>', self._on_list_double_click)

        # ---- 右栏：小型编辑器 ----
        right = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=CARD_BORDER)
        right.pack(side='left', fill='both', expand=True)

        info = tk.Frame(right, bg=CARD)
        info.pack(fill='x', padx=10, pady=(8, 4))
        self.lb_cur_file = tk.Label(info, text='未命名草稿', bg=CARD, fg=UI_FG, font=(FONT_UI, 9, 'bold'), anchor='w')
        self.lb_cur_file.pack(side='left')
        self.lb_parse = tk.Label(info, text='0 条轴', bg=CARD, fg=UI_DIM, font=(FONT_UI, 8), cursor='hand2')
        self.lb_parse.pack(side='right')
        self.lb_parse.bind('<Button-1>', lambda _e: self._toggle_warnings())

        # 编辑器工具栏
        tbar = tk.Frame(right, bg=CARD)
        tbar.pack(fill='x', padx=10, pady=(0, 6))
        self.btn_apply = PillButton(tbar, '应用到提词器', self._action_apply, style='primary', size=8, padx=9, pady=2, parent_bg=CARD)
        self.btn_apply.pack(side='left', padx=(0, 4))
        self.btn_save = PillButton(tbar, '保存', self._action_save, style='outline', size=8, padx=8, pady=2, parent_bg=CARD)
        self.btn_save.pack(side='left', padx=(0, 4))
        self.btn_ins_frame = PillButton(tbar, '+ 当前帧', self._action_insert_frame, style='outline', size=8, padx=8, pady=2, parent_bg=CARD)
        self.btn_ins_frame.pack(side='left', padx=(0, 4))
        self.btn_sort = PillButton(tbar, '按帧排序', self._action_sort, style='ghost', size=8, padx=7, pady=2, parent_bg=CARD)
        self.btn_sort.pack(side='left', padx=(0, 2))
        self.btn_save_as = PillButton(tbar, '另存为', self._action_save_as, style='ghost', size=8, padx=7, pady=2, parent_bg=CARD)
        self.btn_save_as.pack(side='left', padx=(0, 2))

        PillButton(tbar, '清空', self._action_clear, style='ghost', size=8, padx=6, pady=2, parent_bg=CARD).pack(side='right')
        PillButton(tbar, 'A+', lambda: self._adjust_font(1), style='ghost', size=8, padx=6, pady=2, parent_bg=CARD).pack(side='right', padx=(0, 2))
        PillButton(tbar, 'A-', lambda: self._adjust_font(-1), style='ghost', size=8, padx=6, pady=2, parent_bg=CARD).pack(side='right', padx=(0, 2))

        self.warn_box = tk.Label(
            right, text='', bg='#2b2419', fg=WARN, font=(FONT_UI, 8),
            justify='left', anchor='w', padx=8, pady=5, wraplength=460,
        )

        # 行号槽 + 文本编辑区
        ed_wrap = tk.Frame(right, bg=SUNKEN, highlightthickness=1, highlightbackground=CARD_BORDER)
        ed_wrap.pack(fill='both', expand=True, padx=10, pady=(0, 10))
        self.gutter = tk.Canvas(ed_wrap, width=36, bg='#181a1f', highlightthickness=0, bd=0)
        self.gutter.pack(side='left', fill='y')
        tk.Frame(ed_wrap, bg=RULE_DIM, width=1).pack(side='left', fill='y')

        self.txt_axis = tk.Text(
            ed_wrap, bg=SUNKEN, fg=UI_FG, relief='flat', highlightthickness=0, bd=0,
            insertbackground=ACCENT, selectbackground=ACCENT_SOFT, selectforeground='#ffffff',
            font=(FONT_MONO, self._editor_font_size), wrap='word', undo=True,
            padx=8, pady=6,
        )
        sb_ed = tk.Scrollbar(ed_wrap, orient='vertical', command=self._on_scroll_text,
                             bg=CARD, troughcolor=SUNKEN, width=10, relief='flat', bd=0)
        self.txt_axis.configure(yscrollcommand=lambda *a: self._on_text_yview(sb_ed, *a))
        sb_ed.pack(side='right', fill='y')
        self.txt_axis.pack(side='left', fill='both', expand=True)

        self.txt_axis.tag_configure('frame_num', foreground=ACCENT, font=(FONT_MONO, self._editor_font_size, 'bold'))
        self.txt_axis.tag_configure('heading', foreground='#e2e8f0', font=(FONT_MONO, self._editor_font_size, 'bold'))
        self.txt_axis.tag_configure('comment', foreground=FAINT)
        self.txt_axis.tag_configure('warn_line', background='#2a2117')

        self.txt_axis.bind('<KeyRelease>', self._on_text_modified)
        self.txt_axis.bind('<ButtonRelease-1>', lambda _e: self._draw_gutter())
        self.txt_axis.bind('<Configure>', lambda _e: self._draw_gutter())

        if _HAS_DND and DND_FILES is not None:
            try:
                self.txt_axis.drop_target_register(DND_FILES)
                self.txt_axis.dnd_bind('<<Drop>>', self._on_drop)
            except Exception:  # noqa: BLE001
                pass

        # 底部调尺寸热区（右下角）
        foot = tk.Frame(self._shell, bg=UI_BG, height=12)
        foot.pack(fill='x')
        foot.pack_propagate(False)
        grip = tk.Label(foot, text='◢', bg=UI_BG, fg=FAINT, font=(FONT_UI, 8), cursor='size_nw_se')
        grip.pack(side='right', padx=4)
        grip.bind('<Button-1>', self._resize_start)
        grip.bind('<B1-Motion>', self._resize_move)
        grip.bind('<ButtonRelease-1>', self._resize_end)

    # ---------------- 状态与列表 ----------------

    def set_active_path(self, path: str | None) -> None:
        self._active_path = os.path.abspath(path) if path else None
        self.refresh_list()

    def set_text(self, text: str, path: str | None = None) -> None:
        if path is not None:
            abs_p = os.path.abspath(path)
            self._current_path = abs_p
            self._saved_texts[abs_p] = text
            self._drafts.pop(abs_p, None)
            self._dirty_paths.discard(abs_p)
        else:
            self._current_path = None
            self._scratch_text = text
        self._load_into_editor(text, mark_saved=True)
        self.refresh_list()

    def get_text(self) -> str:
        if self.txt_axis is not None:
            return self.txt_axis.get('1.0', 'end-1c')
        return self._scratch_text

    def refresh_list(self) -> None:
        q = self.search_var.get() if hasattr(self, 'search_var') else ''
        self._entries = self.store.list_entries(q)
        sel_paths = {self._entries[i].path for i in self.lb_files.curselection() if i < len(self._entries)}
        if not sel_paths and self._current_path:
            sel_paths = {self._current_path}

        self.lb_files.delete(0, 'end')
        for idx, ent in enumerate(self._entries):
            is_active = bool(self._active_path and os.path.normcase(ent.path) == os.path.normcase(self._active_path))
            is_dirty = ent.path in self._dirty_paths
            prefix = '● ' if is_active else '  '
            dirty_s = ' *' if is_dirty else ''
            stem = os.path.splitext(ent.name)[0]
            label = f'{prefix}{stem}{dirty_s}  [{ent.cue_count}条]'
            self.lb_files.insert('end', label)
            if ent.path in sel_paths:
                self.lb_files.selection_set(idx)
        self.lb_list_count.configure(text=f'{len(self._entries)} 个')
        self._sync_delete_btn()

    def _sync_delete_btn(self) -> None:
        cnt = len(self.lb_files.curselection())
        self.btn_del.configure(
            text=f'删除({cnt})' if cnt > 1 else '删除',
            state='normal' if cnt > 0 else 'disabled',
        )
        self.btn_ren.configure(state='normal' if cnt == 1 else 'disabled')

    def _stash_current_draft(self) -> None:
        cur_txt = self.get_text()
        if self._current_path:
            saved = self._saved_texts.get(self._current_path)
            if saved is not None and cur_txt != saved:
                self._drafts[self._current_path] = cur_txt
                self._dirty_paths.add(self._current_path)
            else:
                self._drafts.pop(self._current_path, None)
                self._dirty_paths.discard(self._current_path)
        else:
            self._scratch_text = cur_txt

    def _open_file(self, path: str) -> None:
        abs_p = os.path.abspath(path)
        self._stash_current_draft()
        self._current_path = abs_p
        if abs_p not in self._saved_texts:
            try:
                self._saved_texts[abs_p] = self.store.read_file(abs_p)
            except OSError as exc:
                messagebox.showerror('读取失败', str(exc), parent=self.top)
                return
        text = self._drafts.get(abs_p, self._saved_texts[abs_p])
        self._load_into_editor(text, mark_saved=(abs_p not in self._dirty_paths))
        self.refresh_list()

    def _load_into_editor(self, text: str, *, mark_saved: bool = False) -> None:
        self._loading_text = True
        try:
            self.txt_axis.delete('1.0', 'end')
            self.txt_axis.insert('1.0', text)
            self.txt_axis.edit_reset()
            if mark_saved and self._current_path:
                self._saved_texts[self._current_path] = text
                self._dirty_paths.discard(self._current_path)
        finally:
            self._loading_text = False
        self._update_info_and_highlight()
        self._draw_gutter()

    # ---------------- 列表与文件操作 ----------------

    def _on_list_select(self, _ev=None) -> None:
        sel = self.lb_files.curselection()
        self._sync_delete_btn()
        if len(sel) == 1:
            idx = sel[0]
            if 0 <= idx < len(self._entries):
                target = self._entries[idx].path
                if self._current_path != target:
                    self._open_file(target)

    def _on_list_double_click(self, _ev=None) -> None:
        sel = self.lb_files.curselection()
        if len(sel) == 1 and 0 <= sel[0] < len(self._entries):
            self._open_file(self._entries[sel[0]].path)
            self._action_apply()

    def _action_new(self) -> None:
        name = _ask_name_dialog(self.top, '新建轴文件', '请输入新轴文件名（自动保存为 .md）：', '新轴')
        if not name:
            return
        try:
            path = self.store.create_file(name)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror('新建失败', str(exc), parent=self.top)
            return
        self._saved_texts[path] = self.store.read_file(path)
        self._open_file(path)
        if self._on_list_change:
            self._on_list_change()
        self.txt_axis.focus_set()

    def _action_import(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.top, title='导入轴文件到轴库',
            initialdir=self.store.directory,
            filetypes=[('Markdown 轴文件', '*.md'), ('文本文件', '*.txt'), ('所有文件', '*.*')],
        )
        if not paths:
            return
        last_p = None
        for p in paths:
            try:
                last_p = self.store.import_file(p)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror('导入失败', f'{os.path.basename(p)}: {exc}', parent=self.top)
        if last_p:
            self._saved_texts[last_p] = self.store.read_file(last_p)
            self._open_file(last_p)
            if self._on_list_change:
                self._on_list_change()

    def _action_rename(self) -> None:
        sel = self.lb_files.curselection()
        if len(sel) != 1:
            return
        ent = self._entries[sel[0]]
        stem = os.path.splitext(ent.name)[0]
        new_name = _ask_name_dialog(self.top, '重命名轴文件', '输入新名称：', stem)
        if not new_name:
            return
        self._stash_current_draft()
        try:
            dst = self.store.rename_file(ent.path, new_name)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror('重命名失败', str(exc), parent=self.top)
            return
        if ent.path in self._saved_texts:
            self._saved_texts[dst] = self._saved_texts.pop(ent.path)
        if ent.path in self._drafts:
            self._drafts[dst] = self._drafts.pop(ent.path)
        if ent.path in self._dirty_paths:
            self._dirty_paths.discard(ent.path)
            self._dirty_paths.add(dst)
        if self._current_path == ent.path:
            self._current_path = dst
        if self._active_path and os.path.normcase(self._active_path) == os.path.normcase(ent.path):
            self._active_path = dst
        self.refresh_list()
        self._update_file_label()
        if self._on_list_change:
            self._on_list_change()

    def _action_delete(self) -> None:
        sel = self.lb_files.curselection()
        if not sel:
            return
        targets = [self._entries[i] for i in sel if 0 <= i < len(self._entries)]
        names = '\n'.join(f'• {t.name}' for t in targets[:8])
        if len(targets) > 8:
            names += f'\n…等共 {len(targets)} 个文件'
        ok = messagebox.askyesno(
            '确认删除轴文件',
            f'确定要永久删除以下 {len(targets)} 个轴文件吗？\n\n{names}',
            parent=self.top,
        )
        if not ok:
            return
        paths = [t.path for t in targets]
        deleted, errors = self.store.delete_files(paths)
        if errors:
            msg = '\n'.join(f'{os.path.basename(p)}: {err}' for p, err in errors)
            messagebox.showwarning('部分文件未删除', msg, parent=self.top)

        active_deleted = False
        for p in deleted:
            self._saved_texts.pop(p, None)
            self._drafts.pop(p, None)
            self._dirty_paths.discard(p)
            if self._active_path and os.path.normcase(self._active_path) == os.path.normcase(p):
                active_deleted = True
            if self._current_path and os.path.normcase(self._current_path) == os.path.normcase(p):
                self._current_path = None

        if active_deleted:
            self._active_path = None
            if self._on_delete_active:
                self._on_delete_active()
        self.refresh_list()
        if self._current_path is None:
            if self._entries:
                self._open_file(self._entries[0].path)
            else:
                self._load_into_editor(self._scratch_text, mark_saved=False)
        if self._on_list_change:
            self._on_list_change()

    # ---------------- 编辑器动作 ----------------

    def _action_save(self) -> bool:
        text = self.get_text()
        if self._current_path is None:
            return self._action_save_as()
        try:
            saved_p = self.store.save_file(self._current_path, text)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror('保存失败', str(exc), parent=self.top)
            return False
        self._saved_texts[saved_p] = text
        self._drafts.pop(saved_p, None)
        self._dirty_paths.discard(saved_p)
        self.refresh_list()
        self._update_file_label()
        if self._on_list_change:
            self._on_list_change()
        return True

    def _action_save_as(self) -> bool:
        text = self.get_text()
        if not text.strip():
            messagebox.showinfo('提示', '轴文本为空，无法保存。', parent=self.top)
            return False
        init_name = os.path.basename(self._current_path) if self._current_path else 'my_axis.md'
        path = filedialog.asksaveasfilename(
            parent=self.top, title='把轴保存成 md 文件',
            defaultextension='.md', initialdir=self.store.directory,
            initialfile=init_name,
            filetypes=[('Markdown 轴文件', '*.md'), ('文本文件', '*.txt')],
        )
        if not path:
            return False
        abs_p = os.path.abspath(path)
        try:
            with open(abs_p, 'w', encoding='utf-8') as fh:
                fh.write(text.rstrip('\n') + '\n')
        except OSError as exc:
            messagebox.showerror('保存失败', str(exc), parent=self.top)
            return False
        if os.path.commonpath([self.store.directory, abs_p]) == self.store.directory:
            self._current_path = abs_p
            self._saved_texts[abs_p] = text
            self._drafts.pop(abs_p, None)
            self._dirty_paths.discard(abs_p)
        self.refresh_list()
        self._update_file_label()
        if self._on_list_change:
            self._on_list_change()
        return True

    def _action_apply(self) -> None:
        text = self.get_text()
        if self._current_path and self._current_path in self._dirty_paths:
            self._action_save()
            text = self.get_text()
        if self._on_apply is not None:
            ok = self._on_apply(text, self._current_path)
            if ok and self._current_path:
                self._active_path = self._current_path
                self.refresh_list()

    def _action_insert_frame(self) -> None:
        f = int(self._get_current_frame()) if self._get_current_frame else 0
        line_idx = self.txt_axis.index('insert linestart')
        line_end = self.txt_axis.index('insert lineend')
        cur_line = self.txt_axis.get(line_idx, line_end)
        if not cur_line.strip():
            self.txt_axis.insert(line_idx, f'{f} ')
            self.txt_axis.mark_set('insert', f'{line_idx}+{len(str(f)) + 1}c')
        else:
            self.txt_axis.insert(line_end, f'\n{f} ')
            new_ln = int(str(line_idx).split('.')[0]) + 1
            self.txt_axis.mark_set('insert', f'{new_ln}.{len(str(f)) + 1}')
        self._on_text_modified()
        self.txt_axis.focus_set()

    def _action_sort(self) -> None:
        sorted_txt = sort_timeline_text(self.get_text())
        if sorted_txt == self.get_text():
            return
        pos = self.txt_axis.index('insert')
        self.txt_axis.delete('1.0', 'end')
        self.txt_axis.insert('1.0', sorted_txt)
        try:
            self.txt_axis.mark_set('insert', pos)
        except tk.TclError:
            pass
        self._on_text_modified()

    def _action_clear(self) -> None:
        self.txt_axis.delete('1.0', 'end')
        self._on_text_modified()

    def _adjust_font(self, delta: int) -> None:
        new_sz = max(9, min(18, self._editor_font_size + int(delta)))
        if new_sz == self._editor_font_size:
            return
        self._editor_font_size = new_sz
        self.txt_axis.configure(font=(FONT_MONO, new_sz))
        self.txt_axis.tag_configure('frame_num', foreground=ACCENT, font=(FONT_MONO, new_sz, 'bold'))
        self.txt_axis.tag_configure('heading', foreground='#e2e8f0', font=(FONT_MONO, new_sz, 'bold'))
        self._draw_gutter()
        if self._on_font_change is not None:
            self._on_font_change(new_sz)

    def _on_drop(self, event):
        try:
            files = self.txt_axis.tk.splitlist(event.data)
        except Exception:  # noqa: BLE001
            files = []
        if files:
            try:
                imported = self.store.import_file(files[0])
                self._saved_texts[imported] = self.store.read_file(imported)
                self._open_file(imported)
                self._action_apply()
            except Exception:  # noqa: BLE001
                if self._dnd_drop_cb:
                    self._dnd_drop_cb(event)
        return getattr(event, 'action', 'copy')

    # ---------------- 语法高亮与行号 ----------------

    def _on_text_modified(self, _ev=None) -> None:
        if self._loading_text:
            return
        cur = self.get_text()
        if self._current_path:
            saved = self._saved_texts.get(self._current_path, '')
            if cur != saved:
                self._dirty_paths.add(self._current_path)
                self._drafts[self._current_path] = cur
            else:
                self._dirty_paths.discard(self._current_path)
                self._drafts.pop(self._current_path, None)
        else:
            self._scratch_text = cur
        self._update_file_label()
        if self._hl_after is not None:
            try:
                self.top.after_cancel(self._hl_after)
            except tk.TclError:
                pass
        self._hl_after = self.top.after(140, self._update_info_and_highlight)
        self._draw_gutter()

    def _update_file_label(self) -> None:
        if self._current_path:
            name = os.path.basename(self._current_path)
            dirty = ' *' if self._current_path in self._dirty_paths else ''
            self.lb_cur_file.configure(text=f'{name}{dirty}')
        else:
            self.lb_cur_file.configure(text='未命名草稿')

    def _update_info_and_highlight(self) -> None:
        self._hl_after = None
        text = self.get_text()
        lines = text.splitlines()
        tl = parse_lines(lines, source=self._current_path or '(草稿)')
        self._latest_warnings = list(tl.warnings)
        if tl.warnings:
            self.lb_parse.configure(text=f'⚠ {len(tl.cues)} 条轴 · {len(tl.warnings)} 提醒', fg=WARN)
            if self._warn_open:
                self.warn_box.configure(text='\n'.join(tl.warnings[:5]))
        else:
            self.lb_parse.configure(text=f'✓ {len(tl.cues)} 条轴', fg=OK if tl.cues else UI_DIM)
            if self._warn_open:
                self.warn_box.configure(text='解析无提醒。')
        self._update_file_label()

        for tag in ('frame_num', 'heading', 'comment', 'warn_line'):
            self.txt_axis.tag_remove(tag, '1.0', 'end')
        for idx, line in enumerate(lines, 1):
            if _COMMENT_RE.match(line):
                self.txt_axis.tag_add('comment', f'{idx}.0', f'{idx}.end')
                continue
            s = line.lstrip()
            if s.startswith('#'):
                self.txt_axis.tag_add('heading', f'{idx}.0', f'{idx}.end')
            body = strip_markup(line)
            if not body:
                continue
            hit = match_frame(body)
            if hit is not None:
                m_lead = len(line) - len(s)
                # 高亮前导数字 token
                tok_end = m_lead
                while tok_end < len(line) and line[tok_end] not in (' ', '\t'):
                    tok_end += 1
                self.txt_axis.tag_add('frame_num', f'{idx}.{m_lead}', f'{idx}.{tok_end}')

    def _toggle_warnings(self) -> None:
        self._warn_open = not self._warn_open
        if self._warn_open:
            txt = '\n'.join(self._latest_warnings[:5]) if self._latest_warnings else '解析正常，无提醒。'
            self.warn_box.configure(text=txt)
            self.warn_box.pack(fill='x', padx=10, pady=(0, 6))
        else:
            self.warn_box.pack_forget()

    def _toggle_help(self) -> None:
        if self._help_box.winfo_manager():
            self._help_box.pack_forget()
        else:
            self._help_box.pack(fill='x', after=self._shell.winfo_children()[0])

    def _on_scroll_text(self, *args) -> None:
        self.txt_axis.yview(*args)
        self._draw_gutter()

    def _on_text_yview(self, sb: tk.Scrollbar, *args) -> None:
        sb.set(*args)
        self._draw_gutter()

    def _draw_gutter(self) -> None:
        if self.txt_axis is None or self.gutter is None:
            return
        self.gutter.delete('all')
        i = self.txt_axis.index('@0,0')
        while True:
            info = self.txt_axis.dlineinfo(i)
            if info is None:
                break
            y = info[1]
            ln = str(i).split('.')[0]
            self.gutter.create_text(
                31, y + 1, anchor='ne', text=ln, fill=FAINT,
                font=(FONT_MONO, max(8, self._editor_font_size - 1)),
            )
            nxt = self.txt_axis.index(f'{i}+1line')
            if self.txt_axis.compare(nxt, '==', i):
                break
            i = nxt

    # ---------------- 拖动、调尺寸与生命周期 ----------------

    def _drag_start(self, event) -> None:
        self._drag_at = (event.x_root, event.y_root)
        self._drag_win = (self.top.winfo_x(), self.top.winfo_y())

    def _drag_move(self, event) -> None:
        if self._drag_at is None:
            return
        x = self._drag_win[0] + (event.x_root - self._drag_at[0])
        y = self._drag_win[1] + (event.y_root - self._drag_at[1])
        self.top.geometry(f'+{x}+{y}')

    def _drag_end(self, _ev=None) -> None:
        self._drag_at = None

    def _resize_start(self, event) -> None:
        self._resize_at = (event.x_root, event.y_root)
        self._resize_size = (self.top.winfo_width(), self.top.winfo_height())

    def _resize_move(self, event) -> None:
        if self._resize_at is None:
            return
        w = max(self.MIN_W, self._resize_size[0] + (event.x_root - self._resize_at[0]))
        h = max(self.MIN_H, self._resize_size[1] + (event.y_root - self._resize_at[1]))
        self.top.geometry(f'{w}x{h}')

    def _resize_end(self, _ev=None) -> None:
        self._resize_at = None

    def lift(self) -> None:
        self.top.deiconify()
        self.top.lift()
        self.top.focus_force()

    def close(self) -> None:
        self._stash_current_draft()
        if self._hl_after is not None:
            try:
                self.top.after_cancel(self._hl_after)
            except tk.TclError:
                pass
            self._hl_after = None
        if self._on_close is not None:
            self._on_close(self._scratch_text if self._current_path is None else self.get_text())
        try:
            self.top.destroy()
        except tk.TclError:
            pass
