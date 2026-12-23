(function (global) {
  'use strict';

  const LANES = [
    { key: 'deploy', label: '部署' },
    { key: 'skill', label: '技能' },
    { key: 'retreat', label: '撤退' },
    { key: 'note', label: '备注' },
  ];

  class TimelineTrack {
    constructor(canvas, host, { onMoveCue, onSelectCue, onPlayheadChange, onFollowChange }) {
      this.canvas = canvas;
      this.host = host;
      this.ctx = canvas.getContext('2d');
      this.onMoveCue = onMoveCue;
      this.onSelectCue = onSelectCue;
      this.onPlayheadChange = onPlayheadChange;
      this.onFollowChange = onFollowChange;

      this.cues = [];
      this.curFrame = 0;
      this.followLive = false;
      this.pxPerFrame = 0.85;
      this.startFrame = -20;
      this._w = 600;
      this._h = 140;
      this._dpr = Math.max(1, window.devicePixelRatio || 1);

      this._nodes = [];
      this._hoverNode = null;
      this._drag = null; // { mode: 'playhead'|'node'|'pan', ... }

      this._bind();
    }

    _bind() {
      const resize = () => {
        const rect = this.host.getBoundingClientRect();
        this._dpr = Math.max(1, window.devicePixelRatio || 1);
        this._w = Math.max(200, Math.floor(rect.width));
        this._h = Math.max(90, Math.floor(rect.height));
        this.canvas.width = Math.floor(this._w * this._dpr);
        this.canvas.height = Math.floor(this._h * this._dpr);
        this.render();
      };
      if (window.ResizeObserver) {
        new ResizeObserver(resize).observe(this.host);
      } else {
        window.addEventListener('resize', resize);
      }
      resize();

      this.canvas.addEventListener('wheel', (ev) => {
        ev.preventDefault();
        const rect = this.canvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const laneW = 54;
        const anchorFrame = this.startFrame + Math.max(0, mx - laneW) / this.pxPerFrame;
        const factor = ev.deltaY < 0 ? 1.18 : 0.84;
        this.pxPerFrame = Math.max(0.18, Math.min(4.5, this.pxPerFrame * factor));
        this.startFrame = anchorFrame - Math.max(0, mx - laneW) / this.pxPerFrame;
        this.render();
      }, { passive: false });

      this.canvas.addEventListener('mousedown', (ev) => {
        const rect = this.canvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const my = ev.clientY - rect.top;
        const laneW = 54;
        const headerH = 26;
        const playX = laneW + (this.curFrame - this.startFrame) * this.pxPerFrame;

        // 优先命中游标手柄/刻度栏或游标竖线
        if (mx >= laneW && (my <= headerH || Math.abs(mx - playX) <= 8)) {
          if (this.followLive) {
            this.followLive = false;
            if (this.onFollowChange) this.onFollowChange(false);
          }
          const nf = Math.max(0, Math.round(this.startFrame + (mx - laneW) / this.pxPerFrame));
          this._drag = { mode: 'playhead' };
          this.setManualFrame(nf);
          return;
        }

        // 其次命中轴节点菱形
        for (let i = this._nodes.length - 1; i >= 0; i--) {
          const n = this._nodes[i];
          if (Math.abs(mx - n.x) <= 9 && Math.abs(my - n.y) <= 10) {
            this._drag = {
              mode: 'node',
              cue: n.cue,
              startX: mx,
              origFrame: n.cue.frame,
              newFrame: n.cue.frame,
              moved: false,
            };
            return;
          }
        }

        // 空白区域拖动平移时间轴视口
        this._drag = { mode: 'pan', startX: mx, origStart: this.startFrame, moved: false };
      });

      this.canvas.addEventListener('mousemove', (ev) => {
        if (this._drag) return;
        const rect = this.canvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const my = ev.clientY - rect.top;
        const laneW = 54;
        const playX = laneW + (this.curFrame - this.startFrame) * this.pxPerFrame;

        // 优先检测节点悬停（取距离最近的点）
        let best = null;
        let bestD2 = 12 * 12;
        for (let i = this._nodes.length - 1; i >= 0; i--) {
          const n = this._nodes[i];
          const dx = mx - n.x;
          const dy = my - n.y;
          const d2 = dx * dx + dy * dy;
          if (d2 <= bestD2) {
            bestD2 = d2;
            best = n;
          }
        }
        const prevId = this._hoverNode ? `${this._hoverNode.cue.id}:${this._hoverNode.cue.line}` : '';
        const nextId = best ? `${best.cue.id}:${best.cue.line}` : '';
        this._hoverNode = best;

        if (best) {
          this.canvas.style.cursor = 'pointer';
        } else if (mx >= laneW && (my <= 26 || Math.abs(mx - playX) <= 8)) {
          this.canvas.style.cursor = 'ew-resize';
        } else {
          this.canvas.style.cursor = 'grab';
        }
        if (prevId !== nextId) this.render();
      });

      this.canvas.addEventListener('mouseleave', () => {
        if (this._hoverNode) {
          this._hoverNode = null;
          this.render();
        }
      });

      window.addEventListener('mousemove', (ev) => {
        if (!this._drag) return;
        const rect = this.canvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const laneW = 54;
        if (this._drag.mode === 'playhead') {
          const nf = Math.max(0, Math.round(this.startFrame + (mx - laneW) / this.pxPerFrame));
          this.setManualFrame(nf);
          return;
        }
        const dx = mx - this._drag.startX;
        if (Math.abs(dx) > 3) this._drag.moved = true;
        if (this._drag.mode === 'pan') {
          this.startFrame = this._drag.origStart - dx / this.pxPerFrame;
          this.render();
        } else if (this._drag.mode === 'node') {
          const nf = Math.max(0, Math.round(this._drag.origFrame + dx / this.pxPerFrame));
          this._drag.newFrame = nf;
          this.render();
        }
      });

      window.addEventListener('mouseup', () => {
        if (!this._drag) return;
        const d = this._drag;
        this._drag = null;
        if (d.mode === 'node') {
          if (d.moved && d.newFrame !== d.origFrame && this.onMoveCue) {
            this.onMoveCue(d.cue, d.newFrame);
          } else if (!d.moved && this.onSelectCue) {
            this.onSelectCue(d.cue);
          }
        }
        this.render();
      });
    }

    getFrame() {
      return Math.max(0, Math.round(this.curFrame));
    }

    setFollowLive(on) {
      this.followLive = Boolean(on);
      this.render();
    }

    setManualFrame(f) {
      this.curFrame = Math.max(0, Math.round(Number(f) || 0));
      if (this.onPlayheadChange) this.onPlayheadChange(this.curFrame);
      this.render();
    }

    setLiveFrame(f) {
      if (!this.followLive) return;
      this.curFrame = Math.max(0, Number(f) || 0);
      if (this.onPlayheadChange) this.onPlayheadChange(this.curFrame);
      this.render();
    }

    ensureFrameVisible(f) {
      const target = Math.max(0, Number(f) || 0);
      const laneW = 54;
      const availW = Math.max(120, this._w - laneW);
      const x = laneW + (target - this.startFrame) * this.pxPerFrame;
      if (x < laneW + 16 || x > this._w - 16) {
        this.startFrame = target - (availW * 0.5) / Math.max(0.05, this.pxPerFrame);
        this.render();
      }
    }

    setCues(cues, { fit = false } = {}) {
      this.cues = Array.isArray(cues) ? cues : [];
      if (fit) this.fitAll();
      else this.render();
    }

    fitAll() {
      const laneW = 54;
      const availW = Math.max(120, this._w - laneW - 36);
      if (!this.cues.length) {
        this.startFrame = -15;
        this.pxPerFrame = 0.85;
        this.render();
        return;
      }
      let maxF = 120;
      for (const c of this.cues) {
        if (c.frame > maxF) maxF = c.frame;
      }
      this.startFrame = -15;
      this.pxPerFrame = Math.max(0.2, Math.min(3.5, availW / (maxF + 40)));
      this.render();
    }

    render() {
      const ctx = this.ctx;
      const w = this._w;
      const h = this._h;
      if (w <= 0 || h <= 0) return;

      const cs = getComputedStyle(document.documentElement);
      const pal = {
        bg: cs.getPropertyValue('--bg-sunken').trim() || '#0b0d11',
        surface: cs.getPropertyValue('--bg-surface').trim() || '#171a22',
        border: cs.getPropertyValue('--border').trim() || '#2a303d',
        text: cs.getPropertyValue('--text-primary').trim() || '#eef2f7',
        textMuted: cs.getPropertyValue('--text-muted').trim() || '#6e788a',
        accent: cs.getPropertyValue('--accent').trim() || '#38bdf8',
        accentText: cs.getPropertyValue('--accent-text').trim() || '#07131d',
        deploy: cs.getPropertyValue('--kind-deploy').trim() || '#38bdf8',
        skill: cs.getPropertyValue('--kind-skill').trim() || '#fbbf24',
        retreat: cs.getPropertyValue('--kind-retreat').trim() || '#f87171',
        note: cs.getPropertyValue('--kind-note').trim() || '#94a3b8',
      };

      ctx.save();
      ctx.scale(this._dpr, this._dpr);
      ctx.fillStyle = pal.bg;
      ctx.fillRect(0, 0, w, h);

      const laneW = 54;
      const headerH = 26;
      const laneH = (h - headerH) / LANES.length;

      // 泳道标签区
      ctx.fillStyle = pal.surface;
      ctx.fillRect(0, 0, laneW, h);
      ctx.strokeStyle = pal.border;
      ctx.beginPath();
      ctx.moveTo(laneW + 0.5, 0);
      ctx.lineTo(laneW + 0.5, h);
      ctx.moveTo(0, headerH + 0.5);
      ctx.lineTo(w, headerH + 0.5);
      ctx.stroke();

      ctx.font = '600 12px "Microsoft YaHei UI", sans-serif';
      ctx.textBaseline = 'middle';
      for (let i = 0; i < LANES.length; i++) {
        const yMid = headerH + laneH * (i + 0.5);
        ctx.fillStyle = pal[LANES[i].key];
        ctx.textAlign = 'center';
        ctx.fillText(LANES[i].label, laneW / 2, yMid);
        if (i > 0) {
          const sepY = Math.round(headerH + laneH * i) + 0.5;
          ctx.strokeStyle = pal.border;
          ctx.beginPath();
          ctx.moveTo(0, sepY);
          ctx.lineTo(w, sepY);
          ctx.stroke();
        }
      }

      // 动态抽稀帧网格：确保相邻标签在屏幕上至少间隔 68px，绝不粘连
      const minStepFrames = 68 / Math.max(0.05, this.pxPerFrame);
      const candidates = [10, 30, 60, 120, 240, 300, 600, 1200, 2400, 3000, 6000];
      let step = candidates[candidates.length - 1];
      for (const c of candidates) {
        if (c >= minStepFrames) {
          step = c;
          break;
        }
      }
      const minF = Math.floor(this.startFrame);
      const maxF = Math.ceil(this.startFrame + (w - laneW) / this.pxPerFrame);
      const firstGrid = Math.max(0, Math.floor(minF / step) * step);
      ctx.font = '600 11px "Bahnschrift", "Segoe UI", sans-serif';
      ctx.textAlign = 'center';
      for (let f = firstGrid; f <= maxF; f += step) {
        const x = laneW + (f - this.startFrame) * this.pxPerFrame;
        if (x < laneW) continue;
        ctx.strokeStyle = pal.border;
        ctx.beginPath();
        ctx.moveTo(x, headerH);
        ctx.lineTo(x, h);
        ctx.stroke();
        ctx.fillStyle = pal.textMuted;
        ctx.fillText(String(f), x, headerH / 2);
      }

      // 绘制各泳道节点（同泳道近邻/同帧自动垂直微错位，避免重叠不可选）
      this._nodes = [];
      const byLane = [[], [], [], []];
      for (const cue of this.cues) {
        const isDragging = this._drag && this._drag.mode === 'node' && this._drag.cue.id === cue.id;
        const fVal = isDragging ? this._drag.newFrame : cue.frame;
        const x = laneW + (fVal - this.startFrame) * this.pxPerFrame;
        if (x < laneW - 10 || x > w + 10) continue;
        const laneIdx = Math.max(0, LANES.findIndex((l) => l.key === cue.kind));
        byLane[laneIdx].push({ cue, fVal, x, isDragging, laneIdx });
      }

      const drawList = [];
      for (let li = 0; li < byLane.length; li++) {
        const items = byLane[li];
        items.sort((a, b) => a.x - b.x || a.cue.line - b.cue.line);
        const yBase = headerH + laneH * (li + 0.5);
        let cluster = [];
        const flushCluster = () => {
          const n = cluster.length;
          if (!n) return;
          const maxSpan = Math.min(laneH * 0.62, Math.max(0, (n - 1) * 9));
          for (let k = 0; k < n; k++) {
            const dy = n === 1 ? 0 : (-maxSpan / 2) + (maxSpan * k) / (n - 1);
            cluster[k].y = yBase + dy;
            drawList.push(cluster[k]);
          }
          cluster = [];
        };
        for (const it of items) {
          if (cluster.length && Math.abs(it.x - cluster[cluster.length - 1].x) > 10) {
            flushCluster();
          }
          cluster.push(it);
        }
        flushCluster();
      }

      let activeTip = null;
      for (const item of drawList) {
        const { cue, fVal, x, y, isDragging } = item;
        const col = pal[cue.kind] || pal.accent;
        const isHovered = !this._drag && this._hoverNode && this._hoverNode.cue.id === cue.id && this._hoverNode.cue.line === cue.line;

        ctx.fillStyle = col;
        const r = isHovered || isDragging ? 8 : 6.5;
        ctx.beginPath();
        ctx.moveTo(x, y - r);
        ctx.lineTo(x + r, y);
        ctx.lineTo(x, y + r);
        ctx.lineTo(x - r, y);
        ctx.closePath();
        ctx.fill();

        if (isDragging || isHovered) {
          ctx.strokeStyle = pal.text;
          ctx.lineWidth = 1.6;
          ctx.stroke();
          ctx.lineWidth = 1;
          activeTip = { x, y, fVal, cue };
        }
        this._nodes.push({ x, y, cue });
      }

      // 可自由拖动的时间轴游标（倒三角手柄 + 贯穿线）
      const playX = laneW + (this.curFrame - this.startFrame) * this.pxPerFrame;
      if (playX >= laneW && playX <= w) {
        ctx.strokeStyle = pal.accent;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.moveTo(playX, headerH - 4);
        ctx.lineTo(playX, h);
        ctx.stroke();
        ctx.lineWidth = 1;

        ctx.fillStyle = pal.accent;
        ctx.beginPath();
        ctx.moveTo(playX - 6, 4);
        ctx.lineTo(playX + 6, 4);
        ctx.lineTo(playX + 6, 14);
        ctx.lineTo(playX, 22);
        ctx.lineTo(playX - 6, 14);
        ctx.closePath();
        ctx.fill();
      }

      // 悬停或拖拽时绘制节点 Tooltip（自适应边缘避让）
      if (activeTip) {
        const sec = activeTip.fVal / 30.0;
        const mm = Math.floor(sec / 60);
        const rem = (sec - mm * 60).toFixed(2).padStart(5, '0');
        const rawTxt = String(activeTip.cue.text || '').replace(/\n/g, ' / ');
        const clipped = rawTxt.length > 26 ? `${rawTxt.slice(0, 26)}…` : rawTxt;
        const label = `${activeTip.fVal}f · ${String(mm).padStart(2, '0')}:${rem} · ${clipped}`;
        ctx.font = '600 12px "Microsoft YaHei UI", "Segoe UI", sans-serif';
        const tw = ctx.measureText(label).width + 16;
        const th = 24;
        const tx = Math.max(laneW + 4, Math.min(w - tw - 6, activeTip.x - tw / 2));
        const ty = activeTip.y - th - 12 >= 4 ? (activeTip.y - th - 12) : Math.min(h - th - 4, activeTip.y + 12);

        ctx.fillStyle = pal.surface;
        ctx.strokeStyle = pal.accent;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.roundRect ? ctx.roundRect(tx, ty, tw, th, 5) : ctx.rect(tx, ty, tw, th);
        ctx.fill();
        ctx.stroke();
        ctx.lineWidth = 1;

        ctx.fillStyle = pal.text;
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.fillText(label, tx + 8, ty + th / 2);
      }
      ctx.restore();
    }
  }

  global.TimelineTrack = TimelineTrack;
})(window);
