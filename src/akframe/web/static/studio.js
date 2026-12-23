(function (global) {
  'use strict';

  function escHtml(s) {
    return String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  }

  function highlightLineHtml(line) {
    const t = line.trim();
    if (!t) return '';
    if (t.startsWith('//') || t.startsWith('<!--')) {
      return `<span class="hl-comment">${escHtml(line)}</span>`;
    }
    if (t.startsWith('#')) {
      if (/^#\s*\d+(?!\d|[-－]\d)/.test(t)) {
        return `<span class="hl-frame">${escHtml(line)}</span>`;
      }
      return `<span class="hl-heading">${escHtml(line)}</span>`;
    }
    const m = line.match(/^(\s*(?:>+\s*)?(?:[-*+]\s+|\d+[.)]\s+)?[\*_`|\s]*)(\d+(?::\d+(?:\.\d+)?)?(?:\s*(?:帧|[fF]))?)(.*)$/);
    if (m && !/^\d+[-－]\d/.test(m[2] + m[3])) {
      return `${escHtml(m[1])}<span class="hl-frame">${escHtml(m[2])}</span>${escHtml(m[3])}`;
    }
    return escHtml(line);
  }

  class StudioWorkspace {
    constructor({ apiFetch, showModal, showToast, getCurFrame, onTimelineApplied }) {
      this.apiFetch = apiFetch;
      this.showModal = showModal;
      this.showToast = showToast || (() => {});
      this.getCurFrame = getCurFrame;
      this.onTimelineApplied = onTimelineApplied;

      this.entries = [];
      this.selectedPaths = new Set();
      this.editingPath = '';
      this.editingName = '';
      this.savedText = '';
      this.dirty = false;
      this.undoStack = [];
      this.redoStack = [];
      this._lastCommittedText = '';
      this._inputSnapTimer = null;
      this.cues = [];
      this.warnings = [];

      this.elSearch = document.getElementById('inp-lib-search');
      this.elList = document.getElementById('lib-list');
      this.elCount = document.getElementById('txt-lib-count');
      this.elSelCount = document.getElementById('txt-lib-selected');
      this.elChkAll = document.getElementById('chk-lib-all');
      this.elBtnDel = document.getElementById('btn-lib-delete');
      this.elBtnRen = document.getElementById('btn-lib-rename');
      this.elBtnDup = document.getElementById('btn-lib-dup');

      this.elEditName = document.getElementById('txt-editing-name');
      this.elTxt = document.getElementById('txt-axis-editor');
      this.elGutter = document.getElementById('code-gutter');
      this.elHighlight = document.getElementById('code-highlight');
      this.elParsedList = document.getElementById('editor-parsed-list');
      this.elWarnBox = document.getElementById('editor-warnings');
      this.elParseSummary = document.getElementById('txt-parse-summary');
      this.elChkFollow = document.getElementById('chk-track-follow');
      this.elTrackCursor = document.getElementById('txt-track-cursor');
      this.elBtnInsertFrame = document.getElementById('btn-insert-cur-frame');

      this.track = new global.TimelineTrack(
        document.getElementById('track-canvas'),
        document.getElementById('track-host'),
        {
          onMoveCue: (cue, newFrame) => this._handleMoveCue(cue, newFrame),
          onSelectCue: (cue) => this._jumpToLine(cue.line),
          onPlayheadChange: (f) => this._updateCursorReadout(f),
          onFollowChange: (on) => this._syncFollowState(on),
        },
      );

      this._parseTimer = null;
      this._editorTouched = false;
      this.selectedCueLines = new Set();
      this._lastCueCheckIdx = -1;

      this.elChkCueAll = document.getElementById('chk-cue-all');
      this.elCueSelCount = document.getElementById('txt-cue-selected');
      this.elBtnCueClear = document.getElementById('btn-cue-clear');
      this.elBtnShift = document.getElementById('btn-shift-apply');
      this.elBtnUndo = document.getElementById('btn-undo-axis');

      this._bind();
      this._syncFollowState(false);
      this._syncUndoBtn();
    }

    _bind() {
      this.elSearch.addEventListener('input', () => this.refreshList());

      this.elChkAll.addEventListener('change', () => {
        if (this.elChkAll.checked) {
          for (const e of this.entries) this.selectedPaths.add(e.path);
        } else {
          this.selectedPaths.clear();
        }
        this._renderList();
      });

      document.getElementById('btn-lib-new').addEventListener('click', () => this._actionNew());
      document.getElementById('btn-lib-export').addEventListener('click', () => this._actionExportMd());
      document.getElementById('btn-lib-dup').addEventListener('click', () => this._actionDup());
      document.getElementById('btn-lib-rename').addEventListener('click', () => this._actionRename());
      document.getElementById('btn-lib-delete').addEventListener('click', () => this._actionDelete());
      this.elChkFollow.addEventListener('change', () => {
        const on = Boolean(this.elChkFollow.checked);
        this.track.setFollowLive(on);
        this._syncFollowState(on);
        if (on) {
          this.track.setLiveFrame(Math.round(this.getCurFrame()));
        }
      });

      const impInput = document.getElementById('inp-file-import');
      document.getElementById('btn-lib-import').addEventListener('click', () => impInput.click());
      impInput.addEventListener('change', async () => {
        const f = impInput.files && impInput.files[0];
        if (!f) return;
        const text = await f.text();
        const res = await this.apiFetch('/api/timelines/import', {
          method: 'POST',
          body: JSON.stringify({ filename: f.name, text }),
        });
        impInput.value = '';
        if (res.ok) {
          this.setEntries(res.timelines || []);
          await this.openFile(res.path);
        }
      });

      // 拖放 md/txt 到轴编辑器导入
      this.elTxt.addEventListener('dragover', (e) => e.preventDefault());
      this.elTxt.addEventListener('drop', async (e) => {
        e.preventDefault();
        const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (!f) return;
        const text = await f.text();
        const res = await this.apiFetch('/api/timelines/import', {
          method: 'POST',
          body: JSON.stringify({ filename: f.name, text }),
        });
        if (res.ok) {
          this.setEntries(res.timelines || []);
          await this.openFile(res.path);
        }
      });

      // 滚动与高亮同步
      this.elTxt.addEventListener('scroll', () => {
        this.elHighlight.scrollTop = this.elTxt.scrollTop;
        this.elHighlight.scrollLeft = this.elTxt.scrollLeft;
        this.elGutter.scrollTop = this.elTxt.scrollTop;
      });
      this.elTxt.addEventListener('mousedown', () => { this._editorTouched = true; });
      this.elTxt.addEventListener('keydown', (ev) => {
        this._editorTouched = true;
        if ((ev.ctrlKey || ev.metaKey) && !ev.altKey) {
          const k = ev.key.toLowerCase();
          if (k === 'z' && !ev.shiftKey && this.undoStack.length > 0) {
            ev.preventDefault();
            this._undo();
          } else if ((k === 'y' || (k === 'z' && ev.shiftKey)) && this.redoStack.length > 0) {
            ev.preventDefault();
            this._redo();
          } else if (k === 's') {
            ev.preventDefault();
            this._saveOnly();
          }
        }
      });
      this.elTxt.addEventListener('input', () => {
        this._editorTouched = true;
        this._syncDirtyState();
        this._syncEditorVisuals();
        clearTimeout(this._inputSnapTimer);
        this._inputSnapTimer = setTimeout(() => this._commitInputSnapshot(), 350);
        clearTimeout(this._parseTimer);
        this._parseTimer = setTimeout(() => this._previewDraft(), 180);
      });

      // 编辑器工具栏动作：跟随时用实时帧，独立时用游标帧
      const activeFrame = () => Math.round(this.track.followLive ? this.getCurFrame() : this.track.getFrame());
      document.getElementById('btn-insert-cur-frame').addEventListener('click', () => {
        const f = activeFrame();
        this._insertLine(`${f} 备注`, { selectSuffix: '备注', focusFrame: f });
      });
      for (const btn of document.querySelectorAll('[data-tpl]')) {
        btn.addEventListener('click', () => {
          const kind = btn.getAttribute('data-tpl');
          const f = activeFrame();
          const map = {
            deploy: `${f} 部署 干员 朝右`,
            skill: `${f} 技能 干员`,
            retreat: `${f} 撤退 干员`,
          };
          this._insertLine(map[kind] || `${f} 操作`, { focusFrame: f });
        });
      }
      this.elBtnShift.addEventListener('click', () => {
        if (this.selectedCueLines.size > 0) {
          this._transform('shift', { lines: [...this.selectedCueLines] });
        } else {
          this._transform('shift');
        }
      });
      document.getElementById('btn-sort-axis').addEventListener('click', () => this._transform('sort'));
      document.getElementById('btn-format-axis').addEventListener('click', () => this._transform('format'));
      if (this.elBtnUndo) {
        this.elBtnUndo.addEventListener('click', () => this._undo());
      }
      document.getElementById('btn-save-only').addEventListener('click', () => this._saveOnly());
      document.getElementById('btn-save-apply').addEventListener('click', () => this._saveAndApply());

      // 右侧预览区勾选控制
      this.elChkCueAll.addEventListener('change', () => {
        if (this.elChkCueAll.checked) {
          for (const c of this.cues) this.selectedCueLines.add(c.line);
        } else {
          this.selectedCueLines.clear();
          this._lastCueCheckIdx = -1;
        }
        this._renderPreview();
      });
      this.elBtnCueClear.addEventListener('click', () => {
        this.selectedCueLines.clear();
        this._lastCueCheckIdx = -1;
        this._renderPreview();
      });
    }

    _updateCursorReadout(frame) {
      const f = Math.max(0, Math.round(Number(frame) || 0));
      const sec = f / 30.0;
      const m = Math.floor(sec / 60);
      const rem = (sec - m * 60).toFixed(2).padStart(5, '0');
      this.elTrackCursor.textContent = `游标 ${f}f · ${String(m).padStart(2, '0')}:${rem}`;
    }

    _syncFollowState(on) {
      this.elChkFollow.checked = Boolean(on);
      this.elBtnInsertFrame.textContent = '+ 备注';
      this.elBtnInsertFrame.title = on
        ? '在当前实时计数帧位置插入一条备注点'
        : '在当前游标帧位置插入一条备注点';
    }

    _actionExportMd() {
      const text = (this.elTxt.value || '').replace(/\r?\n/g, '\n');
      const rawName = (this.editingPath ? this.elEditName.textContent : 'timeline.md') || 'timeline.md';
      const fn = rawName.toLowerCase().endsWith('.md') || rawName.toLowerCase().endsWith('.txt')
        ? rawName
        : `${rawName}.md`;
      const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = fn;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    setEntries(entries) {
      this.entries = Array.isArray(entries) ? entries : [];
      const validSet = new Set(this.entries.map((e) => e.path));
      for (const p of [...this.selectedPaths]) {
        if (!validSet.has(p)) this.selectedPaths.delete(p);
      }
      this._renderList();
    }

    async refreshList() {
      const q = encodeURIComponent(this.elSearch.value || '');
      const res = await this.apiFetch(`/api/timelines?q=${q}`);
      this.setEntries(res.timelines || []);
    }

    _syncUndoBtn() {
      if (this.elBtnUndo) {
        this.elBtnUndo.disabled = this.undoStack.length === 0;
        this.elBtnUndo.title = this.undoStack.length
          ? `撤销上一步修改 (Ctrl+Z · 可撤 ${this.undoStack.length} 步)`
          : '撤销上一步修改 (Ctrl+Z)';
      }
    }

    _pushUndo(prevText) {
      if (typeof prevText !== 'string') return;
      if (this.undoStack.length && this.undoStack[this.undoStack.length - 1] === prevText) return;
      this.undoStack.push(prevText);
      if (this.undoStack.length > 80) this.undoStack.shift();
      this.redoStack.length = 0;
      this._syncUndoBtn();
    }

    _commitInputSnapshot() {
      clearTimeout(this._inputSnapTimer);
      this._inputSnapTimer = null;
      const cur = this.elTxt.value || '';
      if (cur !== this._lastCommittedText) {
        this._pushUndo(this._lastCommittedText);
        this._lastCommittedText = cur;
      }
    }

    _undo() {
      this._commitInputSnapshot();
      if (!this.undoStack.length) return;
      const cur = this.elTxt.value || '';
      const prev = this.undoStack.pop();
      this.redoStack.push(cur);
      this.elTxt.value = prev;
      this._lastCommittedText = prev;
      this._syncDirtyState();
      this._syncUndoBtn();
      this._syncEditorVisuals();
      this._previewDraft();
      this.showToast('已撤销', 'ok');
    }

    _redo() {
      if (!this.redoStack.length) return;
      const cur = this.elTxt.value || '';
      const nxt = this.redoStack.pop();
      this.undoStack.push(cur);
      this.elTxt.value = nxt;
      this._lastCommittedText = nxt;
      this._syncDirtyState();
      this._syncUndoBtn();
      this._syncEditorVisuals();
      this._previewDraft();
      this.showToast('已重做', 'ok');
    }

    _syncDirtyState() {
      const nextDirty = (this.elTxt.value || '') !== this.savedText;
      const changed = nextDirty !== this.dirty;
      this.dirty = nextDirty;
      const base = this.editingPath ? this.editingName : '未选择文件（临时草稿）';
      this.elEditName.textContent = this.dirty ? `${base} *` : base;
      this.elEditName.classList.toggle('is-dirty', this.dirty);
      if (changed) this._renderList();
    }

    loadTimelinePayload(payload) {
      if (!payload) return;
      clearTimeout(this._inputSnapTimer);
      this._inputSnapTimer = null;
      this.editingPath = payload.path || '';
      this.editingName = payload.path ? (payload.name || '') : '';
      const txt = payload.text || '';
      this.elTxt.value = txt;
      this.savedText = txt;
      this._lastCommittedText = txt;
      this.dirty = false;
      this.undoStack = [];
      this.redoStack = [];
      this._editorTouched = false;
      this.selectedCueLines.clear();
      this._lastCueCheckIdx = -1;
      this.cues = payload.cues || [];
      this.warnings = payload.warnings || [];
      this._syncDirtyState();
      this._syncUndoBtn();
      this._syncEditorVisuals();
      this._renderPreview();
      this.track.setCues(this.cues, { fit: true });
      this._renderList();
    }

    async openFile(path, { force = false } = {}) {
      if (!force && this.dirty && path !== this.editingPath) {
        const ok = await this.showModal({
          title: '未保存修改',
          message: '当前战术轴有未保存的修改，切换文件将放弃这些修改，确定继续吗？',
          danger: true,
        });
        if (!ok) return;
      }
      const res = await this.apiFetch(`/api/timelines/file?path=${encodeURIComponent(path)}`);
      if (res.ok) {
        this.loadTimelinePayload(res);
      }
    }

    _renderList() {
      this.elList.innerHTML = '';
      this.elCount.textContent = `${this.entries.length} 个`;
      for (const ent of this.entries) {
        const row = document.createElement('div');
        row.className = 'lib-item' + (ent.path === this.editingPath ? ' editing' : '');

        const chk = document.createElement('input');
        chk.type = 'checkbox';
        chk.checked = this.selectedPaths.has(ent.path);
        chk.addEventListener('click', (ev) => {
          ev.stopPropagation();
          if (chk.checked) this.selectedPaths.add(ent.path);
          else this.selectedPaths.delete(ent.path);
          this._syncSelectionBtns();
        });

        const main = document.createElement('div');
        main.className = 'lib-item-main';
        const nm = document.createElement('div');
        nm.className = 'lib-item-name';
        const dirtyMark = (ent.path === this.editingPath && this.dirty) ? ' *' : '';
        nm.textContent = (ent.active ? '● ' : '') + ent.stem + dirtyMark;
        const meta = document.createElement('div');
        meta.className = 'lib-item-meta num-tab';
        meta.textContent = `${ent.cue_count} 条` + (ent.warning_count ? ` · ${ent.warning_count} 警告` : '');
        main.append(nm, meta);

        row.append(chk, main);
        row.addEventListener('click', () => this.openFile(ent.path));
        row.addEventListener('dblclick', async () => {
          await this.openFile(ent.path);
          await this._saveAndApply();
        });
        this.elList.appendChild(row);
      }
      this._syncSelectionBtns();
    }

    _syncSelectionBtns() {
      const cnt = this.selectedPaths.size;
      this.elSelCount.textContent = `已选 ${cnt}`;
      this.elBtnDel.disabled = cnt === 0;
      this.elBtnDel.textContent = cnt > 1 ? `删除 (${cnt})` : '删除';
      this.elBtnRen.disabled = !(cnt === 1 || this.editingPath);
      this.elBtnDup.disabled = !(cnt === 1 || this.editingPath);
      this.elChkAll.checked = this.entries.length > 0 && cnt === this.entries.length;
    }

    _syncEditorVisuals() {
      const text = this.elTxt.value || '';
      const lines = text.split('\n');
      const nums = [];
      const hl = [];
      for (let i = 0; i < lines.length; i++) {
        nums.push(String(i + 1));
        hl.push(highlightLineHtml(lines[i]));
      }
      this.elGutter.textContent = nums.join('\n');
      this.elHighlight.innerHTML = hl.join('\n') + '\n';
    }

    _syncCueSelectionUi() {
      const cnt = this.selectedCueLines.size;
      if (this.elCueSelCount) this.elCueSelCount.textContent = `已选 ${cnt}`;
      if (this.elBtnCueClear) this.elBtnCueClear.disabled = cnt === 0;
      if (this.elChkCueAll) {
        this.elChkCueAll.checked = this.cues.length > 0 && cnt === this.cues.length;
        this.elChkCueAll.indeterminate = cnt > 0 && cnt < this.cues.length;
      }
      if (this.elBtnShift) {
        this.elBtnShift.textContent = cnt > 0 ? `平移选中 (${cnt})` : '批量平移';
      }
    }

    _renderPreview() {
      const validLines = new Set(this.cues.map((c) => c.line));
      for (const ln of [...this.selectedCueLines]) {
        if (!validLines.has(ln)) this.selectedCueLines.delete(ln);
      }
      this.elParseSummary.textContent = `${this.cues.length} 条 · ${this.warnings.length} 告警`;
      if (this.warnings.length) {
        this.elWarnBox.classList.remove('hidden');
        this.elWarnBox.innerHTML = this.warnings.map((w) => `<div>${escHtml(w)}</div>`).join('');
      } else {
        this.elWarnBox.classList.add('hidden');
        this.elWarnBox.innerHTML = '';
      }
      this.elParsedList.innerHTML = '';
      this.cues.forEach((c, idx) => {
        const el = document.createElement('div');
        const isSel = this.selectedCueLines.has(c.line);
        el.className = `cue-q-item ${c.kind}` + (isSel ? ' selected' : '');

        const chk = document.createElement('input');
        chk.type = 'checkbox';
        chk.className = 'cue-chk';
        chk.checked = isSel;
        chk.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const want = Boolean(chk.checked);
          if (ev.shiftKey && this._lastCueCheckIdx >= 0 && this._lastCueCheckIdx < this.cues.length) {
            const lo = Math.min(this._lastCueCheckIdx, idx);
            const hi = Math.max(this._lastCueCheckIdx, idx);
            for (let k = lo; k <= hi; k++) {
              const targetLn = this.cues[k].line;
              if (want) this.selectedCueLines.add(targetLn);
              else this.selectedCueLines.delete(targetLn);
            }
          } else if (want) {
            this.selectedCueLines.add(c.line);
          } else {
            this.selectedCueLines.delete(c.line);
          }
          this._lastCueCheckIdx = idx;
          this._renderPreview();
        });

        const fSpan = document.createElement('span');
        fSpan.className = 'num-tab';
        fSpan.textContent = `${c.frame}f`;

        const tSpan = document.createElement('span');
        tSpan.textContent = c.text.replace(/\n/g, ' / ');

        el.append(chk, fSpan, tSpan);
        el.addEventListener('click', () => this._jumpToLine(c.line));
        this.elParsedList.appendChild(el);
      });
      this._syncCueSelectionUi();
    }

    async _previewDraft() {
      const res = await this.apiFetch('/api/timelines/transform', {
        method: 'POST',
        body: JSON.stringify({ text: this.elTxt.value, op: 'format' }),
      });
      if (res.ok) {
        // 仅用服务端解析结果刷新预览，不覆盖用户当前光标文本
        this.cues = res.cues || [];
        this.warnings = res.warnings || [];
        this._renderPreview();
        this.track.setCues(this.cues);
      }
    }

    async _transform(op, extraParams = {}) {
      const delta = extraParams.delta !== undefined
        ? Number(extraParams.delta)
        : Number(document.getElementById('inp-shift-delta').value || 0);
      const body = { text: this.elTxt.value, op, delta };
      if (op === 'shift') {
        if (extraParams.min_start_frame !== undefined && extraParams.min_start_frame !== null) {
          body.min_start_frame = extraParams.min_start_frame;
        }
        if (extraParams.max_end_frame !== undefined && extraParams.max_end_frame !== null) {
          body.max_end_frame = extraParams.max_end_frame;
        }
        if (extraParams.line_start !== undefined && extraParams.line_start !== null) {
          body.line_start = extraParams.line_start;
        }
        if (extraParams.line_end !== undefined && extraParams.line_end !== null) {
          body.line_end = extraParams.line_end;
        }
        if (Array.isArray(extraParams.lines) && extraParams.lines.length) {
          body.lines = extraParams.lines;
        }
      }
      const res = await this.apiFetch('/api/timelines/transform', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      if (res.ok) {
        const beforeText = this.elTxt.value || '';
        if (res.text !== beforeText) {
          this._commitInputSnapshot();
          this._pushUndo(beforeText);
        }
        if (op === 'sort') {
          this.selectedCueLines.clear();
          this._lastCueCheckIdx = -1;
        }
        this.elTxt.value = res.text;
        this._lastCommittedText = res.text;
        this.cues = res.cues || [];
        this.warnings = res.warnings || [];
        this._syncDirtyState();
        this._syncEditorVisuals();
        this._renderPreview();
        this.track.setCues(this.cues);
        const labelMap = {
          sort: '已按帧排序',
          format: '已格式化',
          shift: body.lines ? `已平移选中 ${body.lines.length} 条` : `已平移全部 (${delta >= 0 ? '+' : ''}${delta}f)`,
        };
        if (labelMap[op]) this.showToast(labelMap[op], 'ok');
      } else if (res.error && this.showModal) {
        await this.showModal({ title: '操作失败', message: res.error });
      }
    }

    async _handleMoveCue(cue, newFrame) {
      const beforeText = this.elTxt.value || '';
      const lines = beforeText.split('\n');
      const idx = Math.max(0, (cue.line || 1) - 1);
      if (idx >= lines.length) return;
      const line = lines[idx];
      const delta = newFrame - cue.frame;
      if (delta === 0) return;
      // 精准替换这一行的前导帧号
      const m = line.match(/^(\s*(?:>+\s*)?(?:[-*+]\s+|\d+[.)]\s+|#{1,6}\s+)?[\*_`|\s]*)(\d+(?::\d+(?:\.\d+)?)?)(\s*(?:帧|[fF])?)(.*)$/);
      if (m) {
        this._commitInputSnapshot();
        this._pushUndo(beforeText);
        lines[idx] = `${m[1]}${newFrame}${m[3]}${m[4]}`;
        this.elTxt.value = lines.join('\n');
        this._lastCommittedText = this.elTxt.value;
        this._syncDirtyState();
        this._syncEditorVisuals();
        await this._previewDraft();
      }
    }

    _jumpToLine(lineNo) {
      const lines = (this.elTxt.value || '').split('\n');
      let pos = 0;
      const target = Math.max(1, lineNo) - 1;
      for (let i = 0; i < target && i < lines.length; i++) {
        pos += lines[i].length + 1;
      }
      this.elTxt.focus();
      this.elTxt.setSelectionRange(pos, pos + (lines[target] ? lines[target].length : 0));
      const approxTop = Math.max(0, target * 21 - 80);
      this.elTxt.scrollTop = approxTop;
      this.elHighlight.scrollTop = approxTop;
      this.elGutter.scrollTop = approxTop;
    }

    _insertLine(snippet, { selectSuffix = '', focusFrame = null } = {}) {
      const val = this.elTxt.value || '';
      let insStart = val.length;
      let insEnd = val.length;
      let insertText = '';
      let snippetStart = 0;

      if (!this._editorTouched) {
        if (!val) {
          insertText = snippet;
          snippetStart = 0;
        } else if (val.endsWith('\n')) {
          insertText = `${snippet}\n`;
          snippetStart = insStart;
        } else {
          insertText = `\n${snippet}`;
          snippetStart = insStart + 1;
        }
      } else {
        const caret = typeof this.elTxt.selectionStart === 'number' ? this.elTxt.selectionStart : val.length;
        const lineStart = caret === 0 ? 0 : val.lastIndexOf('\n', caret - 1) + 1;
        const nextNl = val.indexOf('\n', caret);
        const lineEnd = nextNl === -1 ? val.length : nextNl;
        const curLine = val.slice(lineStart, lineEnd);
        if (!curLine.trim()) {
          insStart = lineStart;
          insEnd = lineEnd;
          insertText = snippet;
          snippetStart = lineStart;
        } else {
          insStart = lineEnd;
          insEnd = lineEnd;
          insertText = `\n${snippet}`;
          snippetStart = lineEnd + 1;
        }
      }

      this._commitInputSnapshot();
      this._pushUndo(val);
      this.elTxt.setRangeText(insertText, insStart, insEnd, 'end');
      this._lastCommittedText = this.elTxt.value;
      this._editorTouched = true;
      this._syncDirtyState();
      const snippetEnd = snippetStart + snippet.length;
      this.elTxt.focus();
      if (selectSuffix && snippet.endsWith(selectSuffix)) {
        this.elTxt.setSelectionRange(snippetEnd - selectSuffix.length, snippetEnd);
      } else {
        this.elTxt.setSelectionRange(snippetEnd, snippetEnd);
      }

      const lineNo = this.elTxt.value.slice(0, snippetStart).split('\n').length;
      const approxTop = Math.max(0, (lineNo - 1) * 21 - 80);
      this.elTxt.scrollTop = approxTop;
      this.elHighlight.scrollTop = approxTop;
      this.elGutter.scrollTop = approxTop;

      clearTimeout(this._parseTimer);
      this._syncEditorVisuals();
      if (focusFrame !== null) {
        this.track.ensureFrameVisible(focusFrame);
      }
      this._previewDraft();
    }

    async _actionNew() {
      const name = await this.showModal({
        title: '新建战术轴',
        prompt: '请输入新轴文件名（自动保存至 maps/ 目录）：',
        defaultValue: '新战术轴',
      });
      if (!name) return;
      const res = await this.apiFetch('/api/timelines/new', {
        method: 'POST',
        body: JSON.stringify({ name }),
      });
      if (res.ok) {
        this.setEntries(res.timelines || []);
        this.loadTimelinePayload(res);
      }
    }

    async _actionDup() {
      const target = this.selectedPaths.size === 1 ? [...this.selectedPaths][0] : this.editingPath;
      if (!target) return;
      const res = await this.apiFetch('/api/timelines/duplicate', {
        method: 'POST',
        body: JSON.stringify({ path: target }),
      });
      if (res.ok) {
        this.setEntries(res.timelines || []);
        this.loadTimelinePayload(res);
      }
    }

    async _actionRename() {
      const target = this.selectedPaths.size === 1 ? [...this.selectedPaths][0] : this.editingPath;
      if (!target) return;
      const oldEnt = this.entries.find((e) => e.path === target);
      const name = await this.showModal({
        title: '重命名战术轴',
        prompt: '请输入新的轴名称：',
        defaultValue: oldEnt ? oldEnt.stem : '',
      });
      if (!name) return;
      const res = await this.apiFetch('/api/timelines/rename', {
        method: 'POST',
        body: JSON.stringify({ path: target, new_name: name }),
      });
      if (res.ok) {
        this.selectedPaths.clear();
        this.setEntries(res.timelines || []);
        this.loadTimelinePayload(res);
      }
    }

    async _actionDelete() {
      const paths = [...this.selectedPaths];
      if (!paths.length) return;
      const ok = await this.showModal({
        title: '确认批量删除',
        message: `确定永久删除选中的 ${paths.length} 个轴文件吗？此操作不可撤销。`,
        danger: true,
      });
      if (!ok) return;
      const res = await this.apiFetch('/api/timelines/delete', {
        method: 'POST',
        body: JSON.stringify({ paths }),
      });
      if (res.ok) {
        this.selectedPaths.clear();
        this.setEntries(res.timelines || []);
        if (paths.includes(this.editingPath)) {
          this.editingPath = '';
          this.elEditName.textContent = '未选择文件（临时草稿）';
          if (this.entries.length) await this.openFile(this.entries[0].path);
        }
      }
    }

    async _saveOnly() {
      if (!this.editingPath) {
        const name = await this.showModal({
          title: '保存新建轴文件',
          prompt: '请输入文件名：',
          defaultValue: '自定义轴',
        });
        if (!name) return;
        const created = await this.apiFetch('/api/timelines/new', {
          method: 'POST',
          body: JSON.stringify({ name, text: this.elTxt.value }),
        });
        if (created.ok) {
          this.setEntries(created.timelines || []);
          this.loadTimelinePayload(created);
          this.showToast(`已新建并保存：${created.name}`, 'ok');
        }
        return;
      }
      const res = await this.apiFetch('/api/timelines/save', {
        method: 'POST',
        body: JSON.stringify({ path: this.editingPath, text: this.elTxt.value }),
      });
      if (res.ok) {
        this.setEntries(res.timelines || []);
        this.loadTimelinePayload(res);
        this.showToast('已保存', 'ok');
      } else if (res.error) {
        this.showToast(res.error, 'err');
      }
    }

    async _saveAndApply() {
      if (!this.editingPath) {
        const res = await this.apiFetch('/api/timelines/apply', {
          method: 'POST',
          body: JSON.stringify({ text: this.elTxt.value, save: false }),
        });
        if (res.ok) {
          if (this.onTimelineApplied) this.onTimelineApplied(res);
          this.showToast('已应用草稿到提词器', 'ok');
        }
        return;
      }
      const res = await this.apiFetch('/api/timelines/apply', {
        method: 'POST',
        body: JSON.stringify({ path: this.editingPath, text: this.elTxt.value, save: true }),
      });
      if (res.ok) {
        this.setEntries(res.timelines || []);
        this.loadTimelinePayload(res);
        if (this.onTimelineApplied) this.onTimelineApplied(res);
        this.showToast('已保存并应用到提词器', 'ok');
      } else if (res.error) {
        this.showToast(res.error, 'err');
      }
    }
  }

  global.StudioWorkspace = StudioWorkspace;
})(window);
