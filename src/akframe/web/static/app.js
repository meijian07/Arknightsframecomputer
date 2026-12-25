(function () {
  'use strict';

  const params = new URLSearchParams(location.search);
  let VIEW = (params.get('view') || 'main').toLowerCase();
  if (VIEW !== 'editor' && VIEW !== 'settings') VIEW = 'main';
  const INIT_LINE = params.get('line') ? Number(params.get('line')) : null;
  const INIT_STAB = params.get('tab') || 'calib';

  const appState = {
    view: VIEW,
    settingsTab: INIT_STAB,
    theme: 'obsidian',
    prefs: {},
    live: null,
    cues: [],
    timelines: [],
    splits: [],
    roiTarget: 'bar',
    compact: false,
    prompterOpen: false,
    prompterTier: 'ruler',
    splitsOpen: false,
    nativeWindow: false,
    borderless: false,
    maximized: false,
    ws: null,
  };

  const ICONS = {
    play: '<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor"><path d="M4 2.8v10.4L13 8 4 2.8z"/></svg>',
    pause: '<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor"><rect x="3.5" y="2.8" width="3.2" height="10.4" rx="0.8"/><rect x="9.3" y="2.8" width="3.2" height="10.4" rx="0.8"/></svg>',
    compactIn: '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2L9.2 6.8M9.2 3.2v3.6h3.6"/><path d="M2 14l4.8-4.8M6.8 12.8V9.2H3.2"/></svg>',
    compactOut: '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M9.2 6.8L14 2M10.4 2H14v3.6"/><path d="M6.8 9.2L2 14M5.6 14H2v-3.6"/></svg>',
    winMax: '<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><rect x="2.5" y="2.5" width="11" height="11" rx="1.4"/></svg>',
    winRestore: '<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><rect x="2.5" y="5" width="8.5" height="8.5" rx="1.2"/><path d="M5.5 5V3.2a.7.7 0 0 1 .7-.7h6.6a.7.7 0 0 1 .7.7v6.6a.7.7 0 0 1-.7.7H11"/></svg>',
  };

  let _lastRowsSig = '';

  async function apiFetch(url, opts = {}) {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json' },
      ...opts,
    });
    const txt = await res.text();
    try {
      return JSON.parse(txt);
    } catch {
      return { ok: false, error: txt || `HTTP ${res.status}` };
    }
  }

  function fmtTime(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    const rem = (s - m * 60).toFixed(2).padStart(5, '0');
    return `${String(m).padStart(2, '0')}:${rem}`;
  }

  let _toastSeq = 0;
  function showToast(message, kind = 'ok', durationMs = 2000) {
    const host = document.getElementById('toast-host');
    if (!host || !message) return;
    const item = document.createElement('div');
    item.className = `toast-item ${kind}`;
    item.dataset.id = String(++_toastSeq);
    item.textContent = message;
    host.appendChild(item);
    while (host.children.length > 3) {
      host.removeChild(host.firstChild);
    }
    requestAnimationFrame(() => item.classList.add('show'));
    setTimeout(() => {
      item.classList.remove('show');
      setTimeout(() => item.remove(), 180);
    }, durationMs);
  }

  function showModal({ title = '确认', message = '', prompt = '', defaultValue = '', danger = false }) {
    return new Promise((resolve) => {
      const wrap = document.getElementById('modal-dialog');
      const elTitle = document.getElementById('modal-title');
      const elBody = document.getElementById('modal-body');
      const btnOk = document.getElementById('modal-ok');
      const btnCancel = document.getElementById('modal-cancel');
      const btnClose = document.getElementById('modal-close');

      elTitle.textContent = title;
      elBody.innerHTML = '';
      if (message) {
        const p = document.createElement('div');
        p.textContent = message;
        elBody.appendChild(p);
      }
      let inp = null;
      if (prompt) {
        const lbl = document.createElement('div');
        lbl.textContent = prompt;
        inp = document.createElement('input');
        inp.type = 'text';
        inp.value = defaultValue;
        elBody.append(lbl, inp);
      }
      btnOk.className = (danger ? 'btn-danger' : 'btn-primary') + ' btn-sm';
      wrap.classList.remove('hidden');
      if (inp) setTimeout(() => { inp.focus(); inp.select(); }, 30);

      const onKey = (ev) => {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          cleanup(inp ? null : false);
        } else if (ev.key === 'Enter' && inp) {
          ev.preventDefault();
          cleanup(inp.value.trim());
        }
      };
      const onBackdrop = (ev) => {
        if (ev.target === wrap) cleanup(inp ? null : false);
      };
      const cleanup = (val) => {
        wrap.classList.add('hidden');
        btnOk.onclick = null;
        btnCancel.onclick = null;
        btnClose.onclick = null;
        wrap.removeEventListener('click', onBackdrop);
        window.removeEventListener('keydown', onKey);
        resolve(val);
      };
      btnOk.onclick = () => cleanup(inp ? inp.value.trim() : true);
      btnCancel.onclick = () => cleanup(inp ? null : false);
      btnClose.onclick = () => cleanup(inp ? null : false);
      wrap.addEventListener('click', onBackdrop);
      window.addEventListener('keydown', onKey);
    });
  }

  async function openChildWindow(view, extra = {}) {
    const res = await apiFetch('/api/window/open', {
      method: 'POST',
      body: JSON.stringify({ view, ...extra }),
    });
    if (res && !res.native && res.url) {
      const size = view === 'editor' ? 'width=1140,height=720' : 'width=960,height=660';
      window.open(res.url, `afc_${view}`, `${size},menubar=no,toolbar=no,location=no,status=no`);
    }
  }

  // 按当前视图按需实例化组件
  let ruler = null;
  let workspace = null;
  let scope = null;
  let roiRenderer = null;
  let boxPick = null;

  if (VIEW === 'main') {
    ruler = new window.PrtsRuler(
      document.getElementById('ruler-canvas'),
      document.getElementById('ruler-host'),
      (cue) => openChildWindow('editor', { line: cue.line }),
    );
  } else if (VIEW === 'editor') {
    workspace = new window.StudioWorkspace({
      apiFetch,
      showModal,
      showToast,
      getCurFrame: () => (appState.live ? appState.live.elapsed : 0),
      onTimelineApplied: (payload) => applyTimelineState(payload),
    });
  } else if (VIEW === 'settings') {
    scope = new window.TelemetryScope(document.getElementById('cv-scope'));
    roiRenderer = new window.RoiRenderer();
    boxPick = new window.BoxPickModal(apiFetch, (_res, target) => {
      refreshStateOnce();
      const tName = target === 'pause' ? '暂停键' : (target === 'speed' ? '倍速键' : '费用条');
      showToast(`已应用 ${tName} 框选`, 'ok');
    });
  }

  async function refreshStateOnce() {
    const snap = await apiFetch('/api/state');
    if (snap && typeof snap.elapsed === 'number') {
      updateLive(snap);
    }
  }

  function applyTheme(theme) {
    appState.theme = theme || 'obsidian';
    document.documentElement.setAttribute('data-theme', appState.theme);
    document.body.setAttribute('data-theme', appState.theme);
  for (const btn of document.querySelectorAll('.theme-choice')) {
      btn.classList.toggle('active', btn.getAttribute('data-pick-theme') === appState.theme);
    }
    if (ruler) ruler.render();
    if (workspace) workspace.track.render();
    if (scope) scope.render();
  }

  function applyPrefs(prefs) {
    appState.prefs = prefs || {};
    applyTheme(prefs.theme || 'obsidian');

    if (ruler) {
      ruler.setOptions({
        fontSize: Number(prefs.scale_font_size || 18),
        spanFrames: Number(prefs.scale_span || 150),
        leadFrames: Number(prefs.lead_frames || 0),
      });
    }

    if (VIEW === 'main') {
      window.PrtsAudio.configure({
        enabled: Boolean(prefs.audio_enabled),
        profile: prefs.audio_profile || 'pulse',
        volume: Number(prefs.audio_volume || 0.45),
      });
    } else if (VIEW === 'settings') {
      const sz = Number(prefs.scale_font_size || 18);
      document.getElementById('txt-font-size-val').textContent = `${sz} px`;
      document.getElementById('sel-ruler-span').value = String(prefs.scale_span || 150);
      document.getElementById('sel-lead-frames').value = String(prefs.lead_frames || 0);

      const opPct = Math.round((prefs.opacity || 0.96) * 100);
      document.getElementById('rng-opacity').value = String(opPct);
      document.getElementById('txt-opacity-val').textContent = `${opPct}%`;

      const topBtn = document.getElementById('btn-topmost');
      topBtn.classList.toggle('active', Boolean(prefs.topmost));
      topBtn.textContent = prefs.topmost ? '已置顶' : '未置顶';

      const volPct = Math.round((prefs.audio_volume || 0.45) * 100);
      document.getElementById('rng-audio-vol').value = String(volPct);
      document.getElementById('txt-audio-vol').textContent = `${volPct}%`;
      document.getElementById('sel-audio-profile').value = prefs.audio_profile || 'pulse';

      const auBtn = document.getElementById('btn-audio-toggle');
      auBtn.classList.toggle('active', Boolean(prefs.audio_enabled));
      auBtn.textContent = prefs.audio_enabled ? '已开启' : '已关闭';
    }
  }

  function applyTimelineState(payload) {
    appState.cues = payload.cues || [];
    if (appState.live) {
      appState.live.active_timeline_path = payload.path || '';
    }
    if (ruler) {
      ruler.setCues(appState.cues);
      document.getElementById('ruler-empty').classList.toggle('hidden', appState.cues.length > 0);
    }
    if (VIEW === 'main' && window.PrtsAudio) {
      window.PrtsAudio.reset();
    }
    // 跨窗广播时绝不覆写编辑器里未保存的草稿或正在编辑的其他文件
    if (workspace && payload.text !== undefined) {
      const targetPath = payload.path || '';
      const sameOrBlank = !workspace.editingPath || workspace.editingPath === targetPath;
      if (!workspace.dirty && sameOrBlank) {
        workspace.loadTimelinePayload(payload);
      } else {
        workspace.refreshList();
      }
    }
    if (VIEW === 'main') {
      refreshQuickTimelineSelect();
      updateMainProgress();
      renderPrompterRows(true);
    }
  }

  function refreshQuickTimelineSelect() {
    const sel = document.getElementById('sel-quick-timeline');
    if (!sel) return;
    const curPath = (appState.live && appState.live.active_timeline_path) || '';
    sel.innerHTML = '';
    if (!curPath && appState.cues.length) {
      const memOpt = document.createElement('option');
      memOpt.value = '';
      memOpt.textContent = `当前激活轴 (${appState.cues.length}条)`;
      memOpt.selected = true;
      sel.appendChild(memOpt);
    }
    if (!appState.timelines.length && !appState.cues.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = '(无可用轴文件)';
      sel.appendChild(opt);
      return;
    }
    for (const ent of appState.timelines) {
      const opt = document.createElement('option');
      opt.value = ent.path;
      opt.textContent = `${ent.stem} (${ent.cue_count}条)`;
      if (ent.active || (curPath && ent.path === curPath)) {
        opt.selected = true;
      }
      sel.appendChild(opt);
    }
  }

  function updateMainProgress() {
    if (VIEW !== 'main') return;
    const fInt = appState.live ? appState.live.elapsed : 0;
    let done = 0;
    for (const c of appState.cues) {
      if (c.frame <= fInt) done++;
    }
    const progEl = document.getElementById('txt-queue-progress');
    if (progEl) progEl.textContent = `${done}/${appState.cues.length}`;
  }

  function _setPrompterTier(heightPx) {
    const host = document.getElementById('ruler-host');
    if (!host) return;
    let tier = 'ruler';
    if (heightPx >= 196) tier = 'ruler';
    else if (heightPx >= 114) tier = 'rows-3';
    else if (heightPx >= 72) tier = 'rows-2';
    else tier = 'rows-1';

    const changed = tier !== appState.prompterTier;
    appState.prompterTier = tier;
    host.setAttribute('data-tier', tier);
    const rowsEl = document.getElementById('prompter-rows');
    if (rowsEl) rowsEl.classList.toggle('hidden', tier === 'ruler');
    if (changed) {
      _lastRowsSig = '';
      if (tier === 'ruler' && ruler) {
        ruler.render();
      } else {
        renderPrompterRows(true);
      }
    }
  }

  function renderPrompterRows(force = false) {
    if (VIEW !== 'main') return;
    const rowsEl = document.getElementById('prompter-rows');
    if (!rowsEl || appState.prompterTier === 'ruler') return;
    const cues = appState.cues || [];
    if (!cues.length) {
      if (force || _lastRowsSig !== 'empty') {
        rowsEl.innerHTML = '';
        _lastRowsSig = 'empty';
      }
      return;
    }

    const fExact = appState.live ? (appState.live.elapsed_f || 0) : 0;
    const fInt = appState.live ? (appState.live.elapsed || 0) : 0;
    const lead = Number(appState.prefs.lead_frames || 0);
    let nextIdx = cues.length;
    for (let i = 0; i < cues.length; i++) {
      if (cues[i].frame > fExact - 0.01) {
        nextIdx = i;
        break;
      }
    }

    const prevCue = nextIdx > 0 ? cues[nextIdx - 1] : null;
    const nextCue = nextIdx < cues.length ? cues[nextIdx] : null;
    const afterCue = nextIdx + 1 < cues.length ? cues[nextIdx + 1] : null;

    const slots = [];
    if (appState.prompterTier === 'rows-3') {
      if (prevCue) slots.push({ cue: prevCue, role: 'is-past', tag: '↑' });
      if (nextCue) slots.push({ cue: nextCue, role: 'is-next', tag: '▸' });
      if (afterCue) slots.push({ cue: afterCue, role: 'is-after', tag: '↓' });
    } else if (appState.prompterTier === 'rows-2') {
      if (prevCue) slots.push({ cue: prevCue, role: 'is-past', tag: '↑' });
      if (nextCue) slots.push({ cue: nextCue, role: 'is-next', tag: '▸' });
    } else {
      if (nextCue) slots.push({ cue: nextCue, role: 'is-next', tag: '▸' });
      else if (prevCue) slots.push({ cue: prevCue, role: 'is-past', tag: '↑' });
    }

    const sig = `${appState.prompterTier}|${fInt}|${lead}|` + slots.map((s) => `${s.role}:${s.cue.id}:${s.cue.frame}:${s.cue.text}`).join('|');
    if (!force && sig === _lastRowsSig) return;
    _lastRowsSig = sig;

    rowsEl.innerHTML = '';
    for (const s of slots) {
      const c = s.cue;
      const dist = c.frame - (fExact + lead);
      const imminent = s.role === 'is-next' && dist >= -0.2 && dist <= 3.1;
      const row = document.createElement('div');
      row.className = `prow kind-${c.kind || 'note'} ${s.role}` + (imminent ? ' is-imminent' : '');
      row.title = '点击跳转到轴库编辑器对应行';

      const tag = document.createElement('span');
      tag.className = 'prow-tag';
      tag.textContent = s.tag;

      const txt = document.createElement('span');
      txt.className = 'prow-text';
      txt.textContent = (c.action ? `${c.action} ` : '') + (c.body || c.text).replace(/\n/g, ' / ');

      row.append(tag, txt);
      if (s.role === 'is-next') {
        const cd = document.createElement('span');
        cd.className = 'prow-cd num-tab';
        cd.textContent = `-${Math.max(0, Math.ceil(c.frame - fExact))}f`;
        row.appendChild(cd);
      }

      const fr = document.createElement('span');
      fr.className = 'prow-frame num-tab';
      fr.textContent = `${c.frame}f`;
      row.appendChild(fr);

      row.addEventListener('click', () => openChildWindow('editor', { line: c.line }));
      rowsEl.appendChild(row);
    }
  }

  function syncWindowModeUi() {
    if (VIEW !== 'main') return;
    document.documentElement.setAttribute('data-compact', appState.compact ? 'true' : 'false');
    document.documentElement.setAttribute('data-prompter', appState.prompterOpen ? 'open' : 'closed');

    const cmpBtn = document.getElementById('btn-toggle-compact');
    if (cmpBtn) {
      cmpBtn.innerHTML = appState.compact ? ICONS.compactOut : ICONS.compactIn;
      const label = appState.compact ? '标准模式' : '精简模式';
      cmpBtn.title = label;
      cmpBtn.setAttribute('aria-label', label);
    }

    const maxBtn = document.getElementById('btn-win-max');
    if (maxBtn) {
      maxBtn.innerHTML = appState.maximized ? ICONS.winRestore : ICONS.winMax;
      const label = appState.maximized ? '还原' : '最大化';
      maxBtn.title = label;
      maxBtn.setAttribute('aria-label', label);
    }

    const toggleBtn = document.getElementById('btn-toggle-prompter');
    const rulerWrap = document.getElementById('main-ruler-wrap');
    if (toggleBtn && rulerWrap) {
      toggleBtn.classList.toggle('expanded', appState.prompterOpen);
      toggleBtn.setAttribute('aria-expanded', appState.prompterOpen ? 'true' : 'false');
      toggleBtn.title = appState.prompterOpen ? '收起提词器' : '展开提词器';
      toggleBtn.setAttribute('aria-label', toggleBtn.title);
      rulerWrap.classList.toggle('hidden', !appState.prompterOpen);
    }

    if (appState.compact && appState.splitsOpen) {
      appState.splitsOpen = false;
      const drawerEl = document.getElementById('prompter-splits-drawer');
      const drawerToggle = document.getElementById('btn-prompter-splits-toggle');
      if (drawerEl) drawerEl.classList.add('hidden');
      if (drawerToggle) drawerToggle.classList.remove('active');
    }

    if (appState.prompterOpen) {
      requestAnimationFrame(() => {
        const host = document.getElementById('ruler-host');
        if (host) _setPrompterTier(host.getBoundingClientRect().height);
        if (ruler) ruler.render();
        renderPrompterRows(true);
      });
    }
  }

  function updateLive(snap) {
    appState.live = snap;
    const fInt = snap.elapsed || 0;
    const fExact = snap.elapsed_f || 0;

    if (VIEW === 'main') {
      const isWaitingBattle = Boolean(snap.started && !snap.manual_pause && snap.mode === 'idle');
      const stateWord = !snap.started ? '待命' : (snap.manual_pause ? '已暂停' : (isWaitingBattle ? '等待进关' : (snap.running ? '计数中' : '游戏暂停')));
      const led = document.getElementById('led-source');
      led.className = 'status-led ' + (snap.errors ? 'error' : (snap.started && !snap.manual_pause && snap.running ? 'running' : (snap.manual_pause || !snap.running ? 'paused' : '')));
      led.title = stateWord;

      document.getElementById('main-frame').textContent = String(fInt);
      document.getElementById('main-time').textContent = fmtTime(snap.game_time_s);
      const speedEl = document.getElementById('main-speed');
      if (isWaitingBattle) {
        speedEl.textContent = '等待进关';
        speedEl.title = '黑屏/加载中，战斗开始后自动计数';
      } else if (snap.bullet) {
        speedEl.textContent = '0.2X';
        speedEl.title = '子弹时间 (6 帧/秒)';
      } else {
        speedEl.textContent = snap.m ? `${Math.round(snap.m)}X` : '1X';
        speedEl.title = '当前倍速';
      }
      document.getElementById('main-neg').classList.toggle('hidden', !snap.negative);

      let maxFrame = 0;
      for (const c of appState.cues) {
        if (c.frame > maxFrame) maxFrame = c.frame;
      }
      const pct = maxFrame > 0 ? Math.max(0, Math.min(100, (fExact / maxFrame) * 100)) : 100;
      const fillEl = document.getElementById('main-bar-fill');
      fillEl.style.width = `${pct.toFixed(1)}%`;
      fillEl.className = 'cost-rail-fill';

      const startBtn = document.getElementById('main-btn-start');
      const startLbl = document.getElementById('main-start-lbl');
      const startIco = document.getElementById('main-start-ico');
      const isRunning = Boolean(snap.started && !snap.manual_pause);
      const startLabel = !snap.started ? '开始' : (snap.manual_pause ? '继续' : '暂停');
      if (startLbl) startLbl.textContent = startLabel;
      if (startIco && startBtn.getAttribute('data-mode') !== (isRunning ? 'pause' : 'play')) {
        startIco.innerHTML = isRunning ? ICONS.pause : ICONS.play;
        startBtn.setAttribute('data-mode', isRunning ? 'pause' : 'play');
      }
      startBtn.title = startLabel;
      startBtn.setAttribute('aria-label', startLabel);

      const curRate = snap.rate_auto ? 'auto' : String(Math.round(snap.frames_per_cost || 30));
      for (const rb of document.querySelectorAll('.rate-btn')) {
        rb.classList.toggle('active', rb.getAttribute('data-rate') === curRate);
      }

      const mult = snap.bullet ? 0.2 : (snap.m || 1.0);
      const fpsEff = (snap.started && !snap.manual_pause && snap.running) ? (30.0 * mult * (snap.negative ? 0.5 : 1.0)) : 0.0;
      if (ruler) ruler.pushTelemetry(fExact, Boolean(snap.started && !snap.manual_pause && snap.running), fpsEff);
      window.PrtsAudio.evaluate(fExact, appState.cues, Number(appState.prefs.lead_frames || 0));
      updateMainProgress();
      renderPrompterRows();
    } else if (VIEW === 'editor') {
      if (workspace) workspace.track.setLiveFrame(fInt);
    } else if (VIEW === 'settings') {
      document.getElementById('txt-settings-source').textContent = snap.source_label || '就绪';
      if (appState.settingsTab === 'diag' && scope) {
        scope.push(snap.phase, snap.gap_ms);
        document.getElementById('txt-scope-stats').textContent = `${(snap.hz || 0).toFixed(1)} Hz · max ${(snap.gap_max_ms || 0).toFixed(1)} ms`;
      }
      document.getElementById('h-hz').textContent = `${(snap.hz || 0).toFixed(1)} Hz`;
      document.getElementById('h-grab').textContent = `${(snap.grab_ms || 0).toFixed(2)} ms`;
      document.getElementById('h-gap').textContent = `${(snap.gap_max_ms || 0).toFixed(2)} ms`;
      document.getElementById('h-resync').textContent = String(snap.resyncs || 0);
      document.getElementById('h-unreadable').textContent = `${(snap.unreadable_s || 0).toFixed(2)} s`;
      document.getElementById('h-csv-rows').textContent = String(snap.csv_rows || 0);
      document.getElementById('txt-csv-path').textContent = snap.csv_recording ? `正在写入: ${snap.csv_path}` : '当前未开启录制';
      document.getElementById('btn-toggle-csv').textContent = snap.csv_recording ? '停止录制' : '开启排错录制';
      const errBox = document.getElementById('box-last-error');
      if (snap.last_error) {
        errBox.classList.remove('hidden');
        errBox.textContent = `最近异常 (${snap.errors}次): ${snap.last_error}`;
      } else {
        errBox.classList.add('hidden');
      }
    }
  }

  function renderSplits(splits) {
    appState.splits = Array.isArray(splits) ? splits : [];
    if (VIEW !== 'main') return;
    const cnt = appState.splits.length;
    const badge = document.getElementById('badge-split-count');
    if (badge) {
      badge.textContent = String(cnt);
      badge.classList.toggle('hidden', cnt === 0);
    }
    const summary = document.getElementById('txt-splits-summary');
    if (summary) summary.textContent = `#${cnt}`;
    const saveBtn = document.getElementById('btn-splits-save');
    if (saveBtn) saveBtn.disabled = cnt === 0;
    const clearBtn = document.getElementById('btn-splits-clear');
    if (clearBtn) clearBtn.disabled = cnt === 0;
    const list = document.getElementById('prompter-splits-list');
    if (!list) return;
    list.innerHTML = '';
    if (!cnt) {
      const empty = document.createElement('div');
      empty.className = 'split-empty';
      empty.textContent = '暂无打点';
      list.appendChild(empty);
      return;
    }
    for (let i = appState.splits.length - 1; i >= 0; i--) {
      const sp = appState.splits[i];
      const row = document.createElement('div');
      row.className = 'split-row';

      const fr = document.createElement('span');
      fr.className = 'split-row-frame num-tab';
      fr.textContent = `${sp.frame}f`;

      const lbl = document.createElement('span');
      lbl.className = 'split-row-label';
      lbl.textContent = sp.label || `#${sp.id}`;
      lbl.title = sp.nearest_frame != null ? `${lbl.textContent}（参考 ${sp.nearest_frame}f）` : lbl.textContent;

      const d = document.createElement('span');
      d.className = 'split-row-delta num-tab';
      if (sp.delta_f !== null && sp.delta_f !== undefined) {
        const val = Number(sp.delta_f);
        d.textContent = `${val >= 0 ? '+' : ''}${val.toFixed(1)}f`;
        if (val > 2) d.classList.add('late');
        else if (val < -2) d.classList.add('early');
      } else {
        d.textContent = '--';
      }

      row.append(fr, lbl, d);
      list.appendChild(row);
    }
  }

  async function refreshWindows() {
    if (VIEW !== 'settings') return;
    const res = await apiFetch('/api/windows');
    const list = document.getElementById('window-list');
    list.innerHTML = '';
    for (const w of res.windows || []) {
      const row = document.createElement('div');
      row.className = 'win-row';

      const titleDiv = document.createElement('div');
      titleDiv.className = 'win-title';
      const exeStrong = document.createElement('strong');
      exeStrong.textContent = w.exe || '';
      const sizeSpan = document.createElement('span');
      sizeSpan.className = 'num-tab';
      sizeSpan.textContent = ` (${w.w}×${w.h})`;
      titleDiv.append(exeStrong, document.createTextNode(` · ${w.title || ''}`), sizeSpan);

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn-secondary btn-xs';
      btn.textContent = '绑定窗口';
      btn.addEventListener('click', async () => {
        const sw = await apiFetch('/api/source', {
          method: 'POST',
          body: JSON.stringify({ mode: 'window', hwnd: w.hwnd }),
        });
        if (sw.ok) {
          updateLive(sw.state);
          showToast(`已绑定窗口：${w.exe}`, 'ok');
        } else {
          showToast(sw.error || '绑定窗口失败', 'err');
        }
      });

      row.append(titleDiv, btn);
      list.appendChild(row);
    }
  }

  function _syncLauncherToggleBtn(id, on) {
    const btn = document.getElementById(id);
    if (!btn) return;
    btn.textContent = on ? '已开启' : '已关闭';
    btn.classList.toggle('is-active', Boolean(on));
  }

  function renderLauncherStatus(data) {
    if (VIEW !== 'settings' || !data) return;
    appState.launcher = data;
    const prefs = data.prefs || {};
    const games = Array.isArray(data.games) ? data.games : [];

    _syncLauncherToggleBtn('btn-auto-start-game', Boolean(prefs.auto_start_with_game));
    _syncLauncherToggleBtn('btn-launch-game-on-start', Boolean(prefs.launch_game_on_start));
    _syncLauncherToggleBtn('btn-auto-exit-game', Boolean(prefs.auto_exit_with_game));

    const taskPill = document.getElementById('pill-task-status');
    if (taskPill) {
      const ok = Boolean(data.autostart_installed ?? data.task_installed);
      taskPill.textContent = `开机自启：${ok ? '已注册' : '未注册'}`;
      taskPill.classList.toggle('on', ok);
    }
    const watchPill = document.getElementById('pill-watcher-status');
    if (watchPill) {
      const ok = Boolean(data.watcher_running);
      watchPill.textContent = `后台监听：${ok ? '运行中' : '未运行'}`;
      watchPill.classList.toggle('on', ok);
    }

    const defaultItem = games.find((g) => g.is_default) || null;
    const defaultLabel = document.getElementById('txt-default-game-label');
    if (defaultLabel) {
      defaultLabel.textContent = defaultItem
        ? `当前默认：${defaultItem.name} (${defaultItem.exe_name})`
        : (prefs.default_game_path
          ? `当前默认：${prefs.default_game_path}`
          : '当前默认：未选择（自动取首项已识别客户端）');
    }

    const list = document.getElementById('launcher-game-list');
    if (!list) return;
    list.innerHTML = '';
    if (!games.length) {
      const empty = document.createElement('div');
      empty.className = 'game-empty';
      empty.textContent = '暂未自动识别到明日方舟 PC 端或常用安卓模拟器。可先开一次游戏再点「重新识别」，或手动添加 .exe。';
      list.appendChild(empty);
      return;
    }

    const kindLabelMap = { pc: 'PC 端', emulator: '模拟器', custom: '自定义' };
    for (const g of games) {
      const item = document.createElement('div');
      item.className = 'game-item' + (g.is_default ? ' is-default' : '');

      const main = document.createElement('div');
      main.className = 'game-item-main';

      const chk = document.createElement('input');
      chk.type = 'checkbox';
      chk.className = 'game-item-watch';
      chk.checked = Boolean(g.watched);
      chk.title = '勾选后该客户端参与自动监听';
      chk.addEventListener('change', async () => {
        const curConfigured = new Set(
          (appState.launcher && appState.launcher.prefs && appState.launcher.prefs.watched_exes) || []
        );
        if (!curConfigured.size) {
          for (const x of games) {
            if (x.exe_lower) curConfigured.add(x.exe_lower);
          }
        }
        if (chk.checked) curConfigured.add(g.exe_lower);
        else curConfigured.delete(g.exe_lower);
        const r = await apiFetch('/api/launcher/settings', {
          method: 'POST',
          body: JSON.stringify({ watched_exes: Array.from(curConfigured) }),
        });
        if (r && r.games) {
          renderLauncherStatus(r);
          showToast(r.ok ? '已更新监听目标' : (r.error || '更新失败'), r.ok ? 'ok' : 'err');
        }
      });

      const info = document.createElement('div');
      info.className = 'game-item-info';

      const head = document.createElement('div');
      head.className = 'game-item-head';

      const dot = document.createElement('span');
      dot.className = 'game-dot' + (g.running ? ' on' : '');
      dot.title = g.running ? '当前运行中' : '未运行';

      const nameEl = document.createElement('strong');
      nameEl.textContent = g.name || g.exe_name || '未知客户端';

      const badge = document.createElement('span');
      badge.className = 'game-kind-badge' + (g.kind === 'pc' ? ' is-pc' : '');
      badge.textContent = kindLabelMap[g.kind] || '客户端';

      head.append(dot, nameEl, badge);
      if (g.is_default) {
        const defBadge = document.createElement('span');
        defBadge.className = 'game-kind-badge is-default-tag';
        defBadge.textContent = '默认';
        head.appendChild(defBadge);
      }

      const pathEl = document.createElement('div');
      pathEl.className = 'game-path';
      pathEl.title = g.exe_path || '';
      pathEl.textContent = g.exe_path || '';

      const metaEl = document.createElement('div');
      metaEl.className = 'game-meta';
      const statusText = g.running ? `运行中 (PID ${g.pid || '-'})` : (g.exists ? '未运行' : '文件不存在');
      metaEl.textContent = `${statusText} · 来源：${g.source || '未知'}`;

      info.append(head, pathEl, metaEl);
      main.append(chk, info);

      const actions = document.createElement('div');
      actions.className = 'game-item-actions';

      const rowTop = document.createElement('div');
      rowTop.className = 'pane-actions';

      if (!g.is_default) {
        const btnDef = document.createElement('button');
        btnDef.type = 'button';
        btnDef.className = 'btn-ghost btn-2xs';
        btnDef.textContent = '设为默认';
        btnDef.addEventListener('click', async () => {
          const r = await apiFetch('/api/launcher/settings', {
            method: 'POST',
            body: JSON.stringify({ default_game_path: g.exe_path }),
          });
          if (r && r.games) {
            renderLauncherStatus(r);
            showToast(`已设为默认启动：${g.name}`, 'ok');
          }
        });
        rowTop.appendChild(btnDef);
      }

      const btnLaunchOne = document.createElement('button');
      btnLaunchOne.type = 'button';
      btnLaunchOne.className = 'btn-secondary btn-2xs';
      btnLaunchOne.textContent = '启动';
      btnLaunchOne.disabled = !g.exists;
      btnLaunchOne.addEventListener('click', async () => {
        const r = await apiFetch('/api/launcher/launch', {
          method: 'POST',
          body: JSON.stringify({ exe_path: g.exe_path }),
        });
        showToast((r && (r.message || r.error)) || '已发送启动请求', r && r.ok ? 'ok' : 'err');
      });
      rowTop.appendChild(btnLaunchOne);

      actions.appendChild(rowTop);

      if (g.custom) {
        const btnRm = document.createElement('button');
        btnRm.type = 'button';
        btnRm.className = 'btn-ghost btn-2xs';
        btnRm.textContent = '移除';
        btnRm.addEventListener('click', async () => {
          const r = await apiFetch('/api/launcher/custom/remove', {
            method: 'POST',
            body: JSON.stringify({ exe_path: g.exe_path }),
          });
          if (r && r.games) {
            renderLauncherStatus(r);
            showToast(r.message || '已移除自定义客户端', 'ok');
          }
        });
        actions.appendChild(btnRm);
      }

      item.append(main, actions);
      list.appendChild(item);
    }
  }

  async function refreshLauncher(rescan = false) {
    if (VIEW !== 'settings') return;
    const r = await apiFetch(`/api/launcher${rescan ? '?rescan=1' : ''}`);
    if (r && r.games) {
      renderLauncherStatus(r);
      if (rescan) {
        showToast(`识别完成：共找到 ${r.games.length} 个客户端`, 'ok');
      }
    }
  }

  function setSettingsTab(tab) {
    appState.settingsTab = tab;
    for (const btn of document.querySelectorAll('.tab-btn')) {
      btn.classList.toggle('active', btn.getAttribute('data-stab') === tab);
    }
    document.getElementById('stab-calib').classList.toggle('hidden', tab !== 'calib');
    document.getElementById('stab-appearance').classList.toggle('hidden', tab !== 'appearance');
    document.getElementById('stab-diag').classList.toggle('hidden', tab !== 'diag');
    document.getElementById('stab-launch').classList.toggle('hidden', tab !== 'launch');

    syncRoiSubscription(tab === 'calib');
    if (tab === 'calib') refreshWindows();
    if (tab === 'diag' && scope) scope.render();
    if (tab === 'launch') refreshLauncher(false);
  }

  function syncRoiSubscription(on) {
    if (appState.ws && appState.ws.readyState === WebSocket.OPEN) {
      appState.ws.send(JSON.stringify({ type: 'subscribe_roi', enabled: Boolean(on) }));
    }
  }

  function bindBorderlessDrag(el, kind) {
    if (!el) return;
    let active = false;
    let rafId = 0;

    const sendDrag = (msg) => {
      if (appState.ws && appState.ws.readyState === WebSocket.OPEN) {
        appState.ws.send(JSON.stringify(msg));
      }
    };

    el.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0 || !(appState.borderless || appState.nativeWindow)) return;
      if (kind === 'move' && ev.target.closest('button, select, input, a')) return;
      ev.preventDefault();
      active = true;
      if (kind === 'move') el.classList.add('dragging');
      try { el.setPointerCapture(ev.pointerId); } catch {}
      sendDrag({ type: 'win_drag_start', kind });
    });

    el.addEventListener('pointermove', () => {
      if (!active) return;
      if (rafId) return;
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        if (active) sendDrag({ type: 'win_drag_move' });
      });
    });

    const stop = (ev) => {
      if (!active) return;
      active = false;
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      if (kind === 'move') el.classList.remove('dragging');
      try { el.releasePointerCapture(ev.pointerId); } catch {}
      sendDrag({ type: 'win_drag_end' });
    };
    el.addEventListener('pointerup', stop);
    el.addEventListener('pointercancel', stop);
  }

  function bindMainEvents() {
    syncWindowModeUi();

    // 右上角 5 个符号按钮：对角、齿轮、横线、方框、叉；精简态点击放大按钮还原
    const toggleCompactMode = async () => {
      appState.compact = !appState.compact;
      syncWindowModeUi();
      await apiFetch('/api/window/action', {
        method: 'POST',
        body: JSON.stringify({
          action: 'set_panel_layout',
          compact: appState.compact,
          prompter_open: appState.prompterOpen,
        }),
      });
    };
    document.getElementById('btn-toggle-compact').addEventListener('click', toggleCompactMode);
    const compactExpandBtn = document.getElementById('btn-compact-expand');
    if (compactExpandBtn) compactExpandBtn.addEventListener('click', toggleCompactMode);
    document.getElementById('btn-open-settings-win').addEventListener('click', () => openChildWindow('settings'));
    document.getElementById('btn-win-min').addEventListener('click', () => {
      apiFetch('/api/window/action', { method: 'POST', body: JSON.stringify({ action: 'minimize' }) });
    });
    document.getElementById('btn-win-max').addEventListener('click', async () => {
      const r = await apiFetch('/api/window/action', { method: 'POST', body: JSON.stringify({ action: 'toggle_maximize' }) });
      if (r && r.ok) {
        appState.maximized = Boolean(r.maximized);
        syncWindowModeUi();
      }
    });
    document.getElementById('btn-win-close').addEventListener('click', () => {
      apiFetch('/api/window/action', { method: 'POST', body: JSON.stringify({ action: 'close' }) });
    });

    // 无边框拖拽移动与 8 方向缩放（支持顶部栏、读数区与精简态空白处拖动）
    const dragBar = document.getElementById('main-drag-bar');
    bindBorderlessDrag(dragBar, 'move');
    bindBorderlessDrag(document.querySelector('.main-core'), 'move');
    bindBorderlessDrag(document.querySelector('.main-hero'), 'move');
    dragBar.addEventListener('dblclick', async (ev) => {
      if (!(appState.borderless || appState.nativeWindow) || ev.target.closest('button, select, input')) return;
      const r = await apiFetch('/api/window/action', { method: 'POST', body: JSON.stringify({ action: 'toggle_maximize' }) });
      if (r && r.ok) {
        appState.maximized = Boolean(r.maximized);
        syncWindowModeUi();
      }
    });
    for (const edgeEl of document.querySelectorAll('.win-resize-edge')) {
      bindBorderlessDrag(edgeEl, edgeEl.getAttribute('data-resize'));
    }

    // 底部「横线 + 倒三角」展开/收起提词器
    document.getElementById('btn-toggle-prompter').addEventListener('click', async () => {
      appState.prompterOpen = !appState.prompterOpen;
      syncWindowModeUi();
      await apiFetch('/api/window/action', {
        method: 'POST',
        body: JSON.stringify({
          action: 'set_panel_layout',
          compact: appState.compact,
          prompter_open: appState.prompterOpen,
        }),
      });
    });

    // 提词器内轴库入口与打点功能
    document.getElementById('btn-open-editor-win').addEventListener('click', () => openChildWindow('editor'));
    document.getElementById('btn-empty-open-editor').addEventListener('click', () => openChildWindow('editor'));
    const splitBtn = document.getElementById('btn-prompter-split');
    splitBtn.addEventListener('click', async () => {
      const r = await apiFetch('/api/control', { method: 'POST', body: JSON.stringify({ action: 'mark_split' }) });
      if (r && r.splits) renderSplits(r.splits);
      splitBtn.classList.add('flash-ok');
      setTimeout(() => splitBtn.classList.remove('flash-ok'), 260);
    });
    const drawerEl = document.getElementById('prompter-splits-drawer');
    const drawerToggle = document.getElementById('btn-prompter-splits-toggle');
    drawerToggle.addEventListener('click', () => {
      appState.splitsOpen = !appState.splitsOpen;
      drawerEl.classList.toggle('hidden', !appState.splitsOpen);
      drawerToggle.classList.toggle('active', appState.splitsOpen);
    });
    document.getElementById('btn-splits-close').addEventListener('click', () => {
      appState.splitsOpen = false;
      drawerEl.classList.add('hidden');
      drawerToggle.classList.remove('active');
    });
    const saveSplitsBtn = document.getElementById('btn-splits-save');
    saveSplitsBtn.addEventListener('click', async () => {
      if (!appState.splits.length) return;
      const now = new Date();
      const hhmm = `${String(now.getHours()).padStart(2, '0')}${String(now.getMinutes()).padStart(2, '0')}`;
      const name = await showModal({
        title: '保存到轴库',
        prompt: '输入新轴名称（将写入 maps/ 轴库）：',
        defaultValue: `打点轴_${hhmm}`,
      });
      if (!name) return;
      const r = await apiFetch('/api/splits/save', {
        method: 'POST',
        body: JSON.stringify({ name }),
      });
      if (r && r.ok) {
        if (r.timelines) {
          appState.timelines = r.timelines;
          refreshQuickTimelineSelect();
        }
        saveSplitsBtn.classList.add('flash-ok');
        const summary = document.getElementById('txt-splits-summary');
        if (summary) summary.textContent = '已入库';
        showToast(`已保存到轴库：${r.name || name}`, 'ok');
        setTimeout(() => {
          saveSplitsBtn.classList.remove('flash-ok');
          if (summary) summary.textContent = `#${appState.splits.length}`;
        }, 1600);
      } else if (r && r.error) {
        await showModal({ title: '保存失败', message: r.error });
      }
    });
    document.getElementById('btn-splits-clear').addEventListener('click', async () => {
      const r = await apiFetch('/api/control', { method: 'POST', body: JSON.stringify({ action: 'clear_splits' }) });
      if (r && r.splits) renderSplits(r.splits);
    });

    // 提词器高度监听：自动切换 4 档形态（完整滚动轴 / 前中后3行 / 前后2行 / 后1条）
    const hostEl = document.getElementById('ruler-host');
    if (hostEl && window.ResizeObserver) {
      new ResizeObserver((entries) => {
        for (const ent of entries) {
          if (appState.prompterOpen) _setPrompterTier(ent.contentRect.height);
        }
      }).observe(hostEl);
    }

    document.getElementById('main-btn-start').addEventListener('click', async () => {
      const r = await apiFetch('/api/control', { method: 'POST', body: JSON.stringify({ action: 'start_pause' }) });
      if (r.state) updateLive(r.state);
    });
    document.getElementById('main-btn-reset').addEventListener('click', async () => {
      window.PrtsAudio.reset();
      const r = await apiFetch('/api/control', { method: 'POST', body: JSON.stringify({ action: 'reset' }) });
      if (r.state) updateLive(r.state);
    });

    for (const rb of document.querySelectorAll('.rate-btn')) {
      rb.addEventListener('click', async () => {
        const val = rb.getAttribute('data-rate');
        const r = await apiFetch('/api/cost-rate', { method: 'POST', body: JSON.stringify({ cost_rate: val }) });
        if (r.state) updateLive(r.state);
      });
    }

    document.getElementById('sel-quick-timeline').addEventListener('change', async (ev) => {
      const p = ev.target.value;
      if (!p) return;
      const fd = await apiFetch(`/api/timelines/file?path=${encodeURIComponent(p)}`);
      if (fd.ok) {
        const res = await apiFetch('/api/timelines/apply', {
          method: 'POST',
          body: JSON.stringify({ path: fd.path, text: fd.text, save: false }),
        });
        if (res.ok) {
          appState.timelines = res.timelines || appState.timelines;
          applyTimelineState(res);
        }
      }
    });
  }

  function bindSettingsEvents() {
    for (const btn of document.querySelectorAll('.tab-btn')) {
      btn.addEventListener('click', () => setSettingsTab(btn.getAttribute('data-stab')));
    }
    setSettingsTab(appState.settingsTab);

    const savePref = async (patch) => {
      const next = await apiFetch('/api/prefs', { method: 'POST', body: JSON.stringify(patch) });
      applyPrefs(next);
    };

    for (const tc of document.querySelectorAll('.theme-choice')) {
      tc.addEventListener('click', () => savePref({ theme: tc.getAttribute('data-pick-theme') }));
    }

    document.getElementById('btn-topmost').addEventListener('click', async () => {
      const next = !appState.prefs.topmost;
      const res = await apiFetch('/api/window', { method: 'POST', body: JSON.stringify({ topmost: next }) });
      if (res.prefs) applyPrefs(res.prefs);
    });

    let opPreviewTimer = null;
    let lastOpVal = 0.96;
    document.getElementById('rng-opacity').addEventListener('input', (ev) => {
      const val = Number(ev.target.value) / 100.0;
      lastOpVal = val;
      document.getElementById('txt-opacity-val').textContent = `${ev.target.value}%`;
      if (!opPreviewTimer) {
        opPreviewTimer = setTimeout(() => {
          opPreviewTimer = null;
          apiFetch('/api/window', { method: 'POST', body: JSON.stringify({ opacity: lastOpVal, persist: false }) });
        }, 60);
      }
    });
    document.getElementById('rng-opacity').addEventListener('change', (ev) => {
      if (opPreviewTimer) {
        clearTimeout(opPreviewTimer);
        opPreviewTimer = null;
      }
      const val = Number(ev.target.value) / 100.0;
      apiFetch('/api/window', { method: 'POST', body: JSON.stringify({ opacity: val, persist: true }) });
    });

    document.getElementById('btn-font-dec').addEventListener('click', () => {
      const sz = Math.max(14, Number(appState.prefs.scale_font_size || 18) - 2);
      savePref({ scale_font_size: sz });
    });
    document.getElementById('btn-font-inc').addEventListener('click', () => {
      const sz = Math.min(26, Number(appState.prefs.scale_font_size || 18) + 2);
      savePref({ scale_font_size: sz });
    });
    document.getElementById('sel-ruler-span').addEventListener('change', (ev) => {
      savePref({ scale_span: Number(ev.target.value || 150) });
    });
    document.getElementById('sel-lead-frames').addEventListener('change', (ev) => {
      savePref({ lead_frames: Number(ev.target.value || 0) });
    });
    document.getElementById('btn-audio-test').addEventListener('click', () => {
      const profile = document.getElementById('sel-audio-profile').value || 'pulse';
      const vol = Number(document.getElementById('rng-audio-vol').value || 0) / 100.0;
      const ok = window.PrtsAudio.preview({ profile, volume: vol });
      if (ok) {
        const pname = profile === 'tactical' ? '清脆蜂鸣' : '柔和脉冲';
        showToast(`正在试听提示音（${pname}）`, 'ok');
      } else {
        showToast('当前音量为 0%，请先调高音量', 'warn');
      }
    });
    document.getElementById('btn-audio-toggle').addEventListener('click', () => {
      savePref({ audio_enabled: !appState.prefs.audio_enabled });
    });
    document.getElementById('rng-audio-vol').addEventListener('input', (ev) => {
      document.getElementById('txt-audio-vol').textContent = `${ev.target.value}%`;
    });
    document.getElementById('rng-audio-vol').addEventListener('change', (ev) => {
      const val = Number(ev.target.value) / 100.0;
      savePref({ audio_volume: val });
    });
    document.getElementById('sel-audio-profile').addEventListener('change', (ev) => {
      savePref({ audio_profile: ev.target.value });
    });

    document.getElementById('btn-recalib-now').addEventListener('click', async () => {
      const r = await apiFetch('/api/control', { method: 'POST', body: JSON.stringify({ action: 'recalibrate' }) });
      if (r.state) updateLive(r.state);
      showToast(r.message || '已完成重新校准', r.ok ? 'ok' : 'warn');
    });
    document.getElementById('btn-open-boxpick').addEventListener('click', () => boxPick.open(appState.roiTarget));
    document.getElementById('btn-refresh-windows').addEventListener('click', async () => {
      await refreshWindows();
      showToast('已刷新窗口列表', 'ok');
    });
    document.getElementById('btn-src-pc').addEventListener('click', async () => {
      const r = await apiFetch('/api/source', { method: 'POST', body: JSON.stringify({ mode: 'pc' }) });
      if (r.ok && r.state) {
        updateLive(r.state);
        showToast('已切回 PC 游戏端', 'ok');
      } else {
        showToast(r.error || '切换失败', 'err');
      }
    });
    document.getElementById('btn-apply-custom-rate').addEventListener('click', async () => {
      const val = document.getElementById('inp-custom-rate').value;
      const r = await apiFetch('/api/cost-rate', { method: 'POST', body: JSON.stringify({ cost_rate: val }) });
      if (r.state) {
        updateLive(r.state);
        showToast(`已应用回费：${Math.round(r.state.frames_per_cost)} 帧/费`, 'ok');
      }
    });
    document.getElementById('btn-apply-demo').addEventListener('click', async () => {
      const cfg = {
        speed: Number(document.getElementById('sel-demo-speed').value || 1),
        bullet: document.getElementById('chk-demo-bullet').checked,
        maxed: document.getElementById('chk-demo-maxed').checked,
      };
      const r = await apiFetch('/api/source', { method: 'POST', body: JSON.stringify({ mode: 'demo', demo_cfg: cfg }) });
      if (r.ok && r.state) {
        updateLive(r.state);
        showToast('已启用演示模式', 'ok');
      } else {
        showToast(r.error || '启用演示模式失败', 'err');
      }
    });

    for (const tb of document.querySelectorAll('[data-roi-target]')) {
      tb.addEventListener('click', () => {
        appState.roiTarget = tb.getAttribute('data-roi-target');
        for (const x of document.querySelectorAll('[data-roi-target]')) {
          x.classList.toggle('active', x === tb);
        }
        if (boxPick) boxPick.setTarget(appState.roiTarget);
      });
    }
    for (const nb of document.querySelectorAll('[data-nudge]')) {
      nb.addEventListener('click', async () => {
        const [dx, dy] = nb.getAttribute('data-nudge').split(',').map(Number);
        const step = Number(document.getElementById('sel-nudge-step').value || 1);
        const r = await apiFetch('/api/calib/nudge', {
          method: 'POST',
          body: JSON.stringify({ target: appState.roiTarget, dx: dx * step, dy: dy * step }),
        });
        if (r && r.layout && boxPick) boxPick.updateLayoutFromServer(r.layout, 'pos');
      });
    }
    for (const sb of document.querySelectorAll('[data-size]')) {
      sb.addEventListener('click', async () => {
        const [dw, dh] = sb.getAttribute('data-size').split(',').map(Number);
        const step = Number(document.getElementById('sel-nudge-step').value || 1);
        const r = await apiFetch('/api/calib/nudge', {
          method: 'POST',
          body: JSON.stringify({ target: appState.roiTarget, dw: dw * step, dh: dh * step }),
        });
        if (r && r.layout && boxPick) {
          boxPick.updateLayoutFromServer(r.layout, dw !== 0 ? 'w' : 'h');
        }
      });
    }
    document.getElementById('btn-calib-save').addEventListener('click', async () => {
      const r = await apiFetch('/api/calib/save', { method: 'POST' });
      showToast((r && r.message) || (r && r.ok ? '校准已保存' : '保存校准失败'), r && r.ok ? 'ok' : 'err');
    });
    document.getElementById('btn-calib-reset').addEventListener('click', async () => {
      const r = await apiFetch('/api/calib/reset', { method: 'POST' });
      if (r && r.layout && boxPick) boxPick.updateLayoutFromServer(r.layout, 'pos');
      showToast((r && r.message) || '已恢复默认布局', r && r.ok ? 'ok' : 'warn');
    });

    document.getElementById('btn-toggle-csv').addEventListener('click', async () => {
      const want = !(appState.live && appState.live.csv_recording);
      const r = await apiFetch('/api/csv', { method: 'POST', body: JSON.stringify({ enabled: want }) });
      if (r.state) updateLive(r.state);
    });

    // Tab 4：启动与退出
    document.getElementById('btn-launcher-rescan').addEventListener('click', () => refreshLauncher(true));
    document.getElementById('btn-launcher-add').addEventListener('click', async () => {
      const picked = await apiFetch('/api/launcher/browse', { method: 'POST' });
      if (!picked || !picked.ok || picked.cancelled || !picked.exe_path) return;
      const r = await apiFetch('/api/launcher/custom/add', {
        method: 'POST',
        body: JSON.stringify({ exe_path: picked.exe_path }),
      });
      if (r && r.ok) {
        renderLauncherStatus(r);
        showToast(r.message || '已添加自定义程序', 'ok');
      } else {
        showToast((r && r.error) || '添加失败', 'err');
      }
    });
    const startGameBtn = document.getElementById('btn-launcher-start-game');
    if (startGameBtn) {
      startGameBtn.addEventListener('click', async () => {
        const r = await apiFetch('/api/launcher/launch', { method: 'POST', body: JSON.stringify({}) });
        showToast((r && (r.message || r.error)) || '已发送启动请求', r && r.ok ? 'ok' : 'err');
      });
    }
    document.getElementById('btn-auto-start-game').addEventListener('click', async () => {
      const cur = Boolean(appState.launcher && appState.launcher.prefs && appState.launcher.prefs.auto_start_with_game);
      const want = !cur;
      if (want) {
        const ok = await showModal({
          title: '开启「启动游戏时自动启动 AFC」',
          message: '开启后将在当前用户自启项（HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\AFC_GameAutoStart，无需管理员权限）注册登录自启，并立即运行低占用后台监听进程；检测到目标游戏或模拟器启动时自动弹出主面板。随时关闭此开关即可自动停止监听并删除自启项。',
        });
        if (!ok) return;
      }
      const r = await apiFetch('/api/launcher/settings', {
        method: 'POST',
        body: JSON.stringify({ auto_start_with_game: want }),
      });
      if (r && r.games) renderLauncherStatus(r);
      showToast(
        (r && (r.message || r.error)) || (want ? '已开启自动启动' : '已关闭自动启动'),
        r && r.ok ? 'ok' : 'err'
      );
    });
    document.getElementById('btn-launch-game-on-start').addEventListener('click', async () => {
      const cur = Boolean(appState.launcher && appState.launcher.prefs && appState.launcher.prefs.launch_game_on_start);
      const r = await apiFetch('/api/launcher/settings', {
        method: 'POST',
        body: JSON.stringify({ launch_game_on_start: !cur }),
      });
      if (r && r.games) renderLauncherStatus(r);
      showToast(!cur ? '已开启：启动 AFC 时联动启动游戏' : '已关闭联动启动游戏', 'ok');
    });
    document.getElementById('btn-auto-exit-game').addEventListener('click', async () => {
      const cur = Boolean(appState.launcher && appState.launcher.prefs && appState.launcher.prefs.auto_exit_with_game);
      const r = await apiFetch('/api/launcher/settings', {
        method: 'POST',
        body: JSON.stringify({ auto_exit_with_game: !cur }),
      });
      if (r && r.games) renderLauncherStatus(r);
      showToast(!cur ? '已开启：随游戏退出自动关闭 AFC' : '已关闭随游戏自动退出', 'ok');
    });
  }

  function connectWs() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    appState.ws = ws;

    ws.onopen = () => {
      if (VIEW === 'settings') {
        syncRoiSubscription(appState.settingsTab === 'calib');
      }
    };

    ws.onmessage = (ev) => {
      let pkt;
      try {
        pkt = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (pkt.type === 'init') {
        const d = pkt.data;
        if (d.window_caps) {
          appState.nativeWindow = Boolean(d.window_caps.native_window);
          appState.borderless = Boolean(d.window_caps.borderless);
          appState.maximized = Boolean(d.window_caps.maximized);
          if (typeof d.window_caps.compact === 'boolean') appState.compact = d.window_caps.compact;
          if (typeof d.window_caps.prompter_open === 'boolean') appState.prompterOpen = d.window_caps.prompter_open;
          document.documentElement.classList.toggle('is-borderless', appState.borderless);
          syncWindowModeUi();
        }
        appState.timelines = d.timelines || [];
        if (workspace) workspace.setEntries(appState.timelines);
        applyPrefs(d.prefs || {});
        if (d.state) updateLive(d.state);
        if (d.timeline) applyTimelineState(d.timeline);
        if (d.splits) renderSplits(d.splits);
        if (VIEW === 'editor' && workspace && INIT_LINE) {
          setTimeout(() => workspace._jumpToLine(INIT_LINE), 80);
        }
      } else if (pkt.type === 'window_state') {
        if (pkt.data) {
          if (typeof pkt.data.native_window === 'boolean') appState.nativeWindow = pkt.data.native_window;
          if (typeof pkt.data.borderless === 'boolean') {
            appState.borderless = pkt.data.borderless;
            document.documentElement.classList.toggle('is-borderless', appState.borderless);
          }
          if (typeof pkt.data.maximized === 'boolean') appState.maximized = pkt.data.maximized;
          if (typeof pkt.data.compact === 'boolean') appState.compact = pkt.data.compact;
          if (typeof pkt.data.prompter_open === 'boolean') appState.prompterOpen = pkt.data.prompter_open;
          syncWindowModeUi();
        }
      } else if (pkt.type === 'timelines_updated') {
        if (pkt.data && Array.isArray(pkt.data.timelines)) {
          appState.timelines = pkt.data.timelines;
          if (VIEW === 'main') refreshQuickTimelineSelect();
          if (workspace) workspace.setEntries(appState.timelines);
        }
      } else if (pkt.type === 'tick') {
        updateLive(pkt.data);
      } else if (pkt.type === 'roi') {
        if (roiRenderer) roiRenderer.update(pkt.data, appState.live);
      } else if (pkt.type === 'prefs_updated') {
        applyPrefs(pkt.data || {});
      } else if (pkt.type === 'editor_focus') {
        if (workspace && pkt.data && pkt.data.line) {
          workspace._jumpToLine(pkt.data.line);
        }
      } else if (pkt.type === 'timeline_updated') {
        applyTimelineState(pkt.data);
        if (workspace) workspace.refreshList();
      } else if (pkt.type === 'splits_updated') {
        renderSplits(pkt.data);
      }
    };

    ws.onclose = () => {
      setTimeout(connectWs, 1000);
    };
  }

  if (VIEW === 'main') bindMainEvents();
  else if (VIEW === 'settings') bindSettingsEvents();
  connectWs();
})();
