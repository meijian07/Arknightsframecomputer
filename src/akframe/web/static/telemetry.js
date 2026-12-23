(function (global) {
  'use strict';

  function readThemeColors() {
    const cs = getComputedStyle(document.documentElement);
    const read = (k, fb) => cs.getPropertyValue(k).trim() || fb;
    return {
      bgSunken: read('--bg-sunken', '#0b0d11'),
      accent: read('--accent', '#38bdf8'),
      accentDim: read('--accent-dim', 'rgba(56, 189, 248, 0.16)'),
      err: read('--err', '#f87171'),
      warn: read('--warn', '#f59e0b'),
    };
  }

  class TelemetryScope {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.samples = []; // { phase: 0..1, gapMs: number }
      this.maxSamples = 180;
    }

    push(phase, gapMs) {
      this.samples.push({
        phase: Math.max(0, Math.min(1, Number(phase) || 0)),
        gapMs: Math.max(0, Number(gapMs) || 0),
      });
      if (this.samples.length > this.maxSamples) {
        this.samples.shift();
      }
      this.render();
    }

    clear() {
      this.samples = [];
      this.render();
    }

    render() {
      const host = this.canvas.parentElement;
      if (!host) return;
      const rect = host.getBoundingClientRect();
      const w = Math.max(120, Math.floor(rect.width));
      const h = Math.max(80, Math.floor(rect.height));
      const dpr = Math.max(1, window.devicePixelRatio || 1);
      if (this.canvas.width !== w * dpr || this.canvas.height !== h * dpr) {
        this.canvas.width = w * dpr;
        this.canvas.height = h * dpr;
      }

      const cs = getComputedStyle(document.documentElement);
      const bg = cs.getPropertyValue('--bg-sunken').trim() || '#0b0d11';
      const border = cs.getPropertyValue('--border').trim() || '#2a303d';
      const accent = cs.getPropertyValue('--accent').trim() || '#38bdf8';
      const warn = cs.getPropertyValue('--warn').trim() || '#f59e0b';
      const textMuted = cs.getPropertyValue('--text-muted').trim() || '#6e788a';

      const ctx = this.ctx;
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, w, h);

      const midY = Math.round(h * 0.56);
      ctx.strokeStyle = border;
      ctx.beginPath();
      ctx.moveTo(0, midY + 0.5);
      ctx.lineTo(w, midY + 0.5);
      ctx.stroke();

      ctx.font = '600 11px "Bahnschrift", "Microsoft YaHei UI", sans-serif';
      ctx.fillStyle = textMuted;
      ctx.fillText('相位锯齿 (0..1)', 8, 14);
      ctx.fillText('抓屏间隔 (ms · 33.3ms 警戒线)', 8, midY + 14);

      if (this.samples.length > 1) {
        const stepX = w / (this.maxSamples - 1);
        const startIdx = this.maxSamples - this.samples.length;

        // 上半区：费用条填充相位锯齿波
        ctx.strokeStyle = accent;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        for (let i = 0; i < this.samples.length; i++) {
          const x = (startIdx + i) * stepX;
          const y = (midY - 8) - this.samples[i].phase * (midY - 26);
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();

        // 33.3ms 警戒线
        const botH = h - midY - 22;
        const warnY = h - 8 - Math.min(1, 33.3 / 50.0) * botH;
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = 'rgba(245, 158, 11, 0.45)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, warnY);
        ctx.lineTo(w, warnY);
        ctx.stroke();
        ctx.restore();

        // 下半区：采样间隔曲线
        ctx.strokeStyle = warn;
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        for (let i = 0; i < this.samples.length; i++) {
          const x = (startIdx + i) * stepX;
          const v = Math.min(1, this.samples[i].gapMs / 50.0);
          const y = h - 8 - v * botH;
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
      ctx.restore();
    }
  }

  class RoiRenderer {
    constructor() {
      this._imgCache = {};
    }

    drawRoi(canvas, b64, overlayFn) {
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      const rect = canvas.getBoundingClientRect();
      const cw = Math.max(80, Math.floor(rect.width) || 240);
      const ch = Math.max(30, Math.floor(rect.height) || 44);
      if (canvas.width !== cw || canvas.height !== ch) {
        canvas.width = cw;
        canvas.height = ch;
      }
      if (!b64) {
        const pal = readThemeColors();
        ctx.clearRect(0, 0, cw, ch);
        ctx.fillStyle = pal.bgSunken;
        ctx.fillRect(0, 0, cw, ch);
        return;
      }
      const img = new Image();
      img.onload = () => {
        const pal = readThemeColors();
        ctx.imageSmoothingEnabled = false;
        ctx.fillStyle = pal.bgSunken;
        ctx.fillRect(0, 0, cw, ch);
        ctx.drawImage(img, 0, 0, cw, ch);
        if (overlayFn) overlayFn(ctx, cw, ch, img.width, img.height);
      };
      img.src = b64;
    }

    update(payload, state) {
      const b = payload.bands || {};
      const lay = payload.layout;
      if (lay) {
        const elBar = document.getElementById('roi-bar-meta');
        const elPause = document.getElementById('roi-pause-meta');
        const elSpeed = document.getElementById('roi-speed-meta');
        if (elBar && lay.bar) elBar.textContent = `${lay.bar.w}×${lay.bar.h} @(${lay.bar.x},${lay.bar.y})`;
        if (elPause && lay.pause) elPause.textContent = `${lay.pause.w}×${lay.pause.h} @(${lay.pause.x},${lay.pause.y})`;
        if (elSpeed && lay.speed) elSpeed.textContent = `${lay.speed.w}×${lay.speed.h} @(${lay.speed.x},${lay.speed.y})`;
      }
      const barCv = document.getElementById('cv-roi-bar');
      const pauseCv = document.getElementById('cv-roi-pause');
      const speedCv = document.getElementById('cv-roi-speed');

      const pal = readThemeColors();
      this.drawRoi(barCv, payload.bar_b64, (ctx, cw, ch) => {
        const y0 = Math.round((b.bar_top_ratio || 0.3) * ch);
        const y1 = Math.round((b.bar_bot_ratio || 0.75) * ch);
        ctx.strokeStyle = pal.err;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, y0 + 0.5); ctx.lineTo(cw, y0 + 0.5);
        ctx.moveTo(0, y1 + 0.5); ctx.lineTo(cw, y1 + 0.5);
        ctx.stroke();

        if (state && state.bar_w > 0 && state.fill > 0) {
          const fx = Math.round((state.fill / state.bar_w) * cw);
          ctx.strokeStyle = pal.accent;
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.moveTo(fx, 0); ctx.lineTo(fx, ch);
          ctx.stroke();
        }
      });

      this.drawRoi(pauseCv, payload.pause_b64, (ctx, cw, ch) => {
        const band = b.pause_band || [0.3, 0.45];
        const y0 = Math.round(band[0] * ch);
        const y1 = Math.round(band[1] * ch);
        ctx.strokeStyle = pal.err;
        ctx.strokeRect(1, y0, cw - 2, Math.max(2, y1 - y0));
      });

      this.drawRoi(speedCv, payload.speed_b64, (ctx, cw, ch) => {
        const sb = b.speed_band || [0.28, 0.72];
        const sc = b.speed_cols || [0.28, 0.62];
        ctx.strokeStyle = pal.err;
        ctx.strokeRect(
          Math.round(sc[0] * cw),
          Math.round(sb[0] * ch),
          Math.round((sc[1] - sc[0]) * cw),
          Math.round((sb[1] - sb[0]) * ch),
        );
      });
    }
  }

  class BoxPickModal {
    constructor(apiFetch, onApplied) {
      this.apiFetch = apiFetch;
      this.onApplied = onApplied;
      this.modal = document.getElementById('modal-boxpick');
      this.mainCv = document.getElementById('cv-boxpick-main');
      this.zoomCv = document.getElementById('cv-boxpick-zoom');
      this.txtRect = document.getElementById('txt-boxpick-rect');
      this.img = null;
      this.imgW = 0;
      this.imgH = 0;
      this.target = 'bar';
      this.layout = { bar: null, pause: null, speed: null };
      this.box = { x: 0, y: 0, w: 200, h: 17 }; // 原图像素坐标
      this._focusPt = null; // 8× 放大镜中心（原图坐标）
      this._scale = 1;
      this._ox = 0;
      this._oy = 0;
      this._drag = null;

      this._bind();
    }

    _labelOf(t) {
      return t === 'pause' ? 'Pause' : (t === 'speed' ? 'Speed' : 'Bar');
    }

    _syncBoxFromLayout(focusEdge = 'center') {
      const r = this.layout && this.layout[this.target];
      if (!r) return;
      this.box = { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.w), h: Math.round(r.h) };
      if (focusEdge === 'w') {
        this._focusPt = { x: this.box.x + this.box.w, y: this.box.y + this.box.h / 2 };
      } else if (focusEdge === 'h') {
        this._focusPt = { x: this.box.x + this.box.w / 2, y: this.box.y + this.box.h };
      } else if (focusEdge === 'pos') {
        this._focusPt = { x: this.box.x + this.box.w / 2, y: this.box.y + this.box.h / 2 };
      } else if (!this._focusPt) {
        this._focusPt = { x: this.box.x + this.box.w / 2, y: this.box.y + this.box.h / 2 };
      }
    }

    setTarget(target) {
      if (target !== 'bar' && target !== 'pause' && target !== 'speed') return;
      this.target = target;
      this._syncBoxFromLayout('pos');
      if (this.img) this._draw();
    }

    updateLayoutFromServer(layout, focusEdge = 'pos') {
      if (!layout) return;
      for (const k of ['bar', 'pause', 'speed']) {
        if (layout[k]) {
          this.layout[k] = { ...layout[k] };
        }
      }
      this._syncBoxFromLayout(focusEdge);
      if (this.img) this._draw();
    }

    _bind() {
      document.getElementById('btn-boxpick-close').addEventListener('click', () => this.close());
      document.getElementById('btn-boxpick-refresh').addEventListener('click', () => this.loadSnapshot());
      document.getElementById('btn-boxpick-apply').addEventListener('click', () => this.applyBox());
      this.modal.addEventListener('click', (ev) => {
        if (ev.target === this.modal) this.close();
      });
      window.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape' && !this.modal.classList.contains('hidden')) {
          ev.preventDefault();
          this.close();
        }
      });

      this.mainCv.addEventListener('mousedown', (ev) => {
        if (ev.button !== 0 || !this.img) return;
        const p = this._toImgCoords(ev);
        this._drag = {
          startX: p.x,
          startY: p.y,
          startClientX: ev.clientX,
          startClientY: ev.clientY,
          dragging: false,
        };
        this._focusPt = { x: p.x, y: p.y };
        this._draw();
      });

      window.addEventListener('mousemove', (ev) => {
        if (this.modal.classList.contains('hidden') || !this.img) return;
        const rect = this.mainCv.getBoundingClientRect();
        const inside = ev.clientX >= rect.left && ev.clientX <= rect.right && ev.clientY >= rect.top && ev.clientY <= rect.bottom;
        if (!this._drag && !inside) return;
        const p = this._toImgCoords(ev);
        this._focusPt = { x: p.x, y: p.y };
        if (this._drag) {
          const moved = Math.hypot(ev.clientX - this._drag.startClientX, ev.clientY - this._drag.startClientY);
          if (moved >= 4) this._drag.dragging = true;
          if (this._drag.dragging) {
            const x0 = Math.max(0, Math.min(this._drag.startX, p.x));
            const y0 = Math.max(0, Math.min(this._drag.startY, p.y));
            const x1 = Math.min(this.imgW - 1, Math.max(this._drag.startX, p.x));
            const y1 = Math.min(this.imgH - 1, Math.max(this._drag.startY, p.y));
            const minW = this.target === 'bar' ? 12 : 4;
            const minH = this.target === 'bar' ? 6 : 4;
            this.box = {
              x: Math.round(x0),
              y: Math.round(y0),
              w: Math.max(minW, Math.round(x1 - x0)),
              h: Math.max(minH, Math.round(y1 - y0)),
            };
          }
        }
        this._draw();
      });

      window.addEventListener('mouseup', () => {
        if (this._drag) {
          const didDrag = this._drag.dragging;
          this._drag = null;
          if (didDrag) {
            this._focusPt = { x: this.box.x + this.box.w, y: this.box.y + this.box.h / 2 };
          }
          this._draw();
        }
      });
    }

    async open(initialTarget = 'bar') {
      if (initialTarget === 'bar' || initialTarget === 'pause' || initialTarget === 'speed') {
        this.target = initialTarget;
      }
      this.modal.classList.remove('hidden');
      await this.loadSnapshot();
    }

    close() {
      this.modal.classList.add('hidden');
      this._drag = null;
    }

    async loadSnapshot() {
      const data = await this.apiFetch('/api/calib/snapshot');
      if (!data.ok) {
        this.txtRect.textContent = data.error || '抓帧失败';
        return;
      }
      this.imgW = data.width;
      this.imgH = data.height;
      if (data.layout) {
        for (const k of ['bar', 'pause', 'speed']) {
          if (data.layout[k]) this.layout[k] = { ...data.layout[k] };
        }
      }
      this._syncBoxFromLayout('pos');
      const img = new Image();
      img.onload = () => {
        this.img = img;
        this._draw();
      };
      img.src = data.image_b64;
    }

    _toImgCoords(ev) {
      const rect = this.mainCv.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      const my = ev.clientY - rect.top;
      return {
        x: Math.max(0, Math.min(this.imgW - 1, (mx - this._ox) / Math.max(1e-6, this._scale))),
        y: Math.max(0, Math.min(this.imgH - 1, (my - this._oy) / Math.max(1e-6, this._scale))),
      };
    }

    _draw() {
      const stage = document.getElementById('boxpick-stage');
      if (!stage) return;
      const rect = stage.getBoundingClientRect();
      const cw = Math.max(320, Math.floor(rect.width));
      const ch = Math.max(240, Math.floor(rect.height));
      const dpr = Math.max(1, window.devicePixelRatio || 1);
      if (this.mainCv.width !== Math.floor(cw * dpr) || this.mainCv.height !== Math.floor(ch * dpr)) {
        this.mainCv.width = Math.floor(cw * dpr);
        this.mainCv.height = Math.floor(ch * dpr);
      }
      const pal = readThemeColors();
      const ctx = this.mainCv.getContext('2d');
      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = pal.bgSunken;
      ctx.fillRect(0, 0, cw, ch);
      if (!this.img) {
        ctx.restore();
        return;
      }

      this._scale = Math.min((cw - 16) / this.imgW, (ch - 16) / this.imgH);
      const dw = this.imgW * this._scale;
      const dh = this.imgH * this._scale;
      this._ox = (cw - dw) / 2;
      this._oy = (ch - dh) / 2;
      ctx.drawImage(this.img, this._ox, this._oy, dw, dh);

      // 非当前目标绘制半透明虚线框，方便对照三路 ROI 相对位置
      const nameMap = { bar: '费用条', pause: '暂停', speed: '倍速' };
      for (const k of ['bar', 'pause', 'speed']) {
        if (k === this.target || !this.layout[k]) continue;
        const r = this.layout[k];
        const rx = this._ox + r.x * this._scale;
        const ry = this._oy + r.y * this._scale;
        const rw = r.w * this._scale;
        const rh = r.h * this._scale;
        ctx.save();
        ctx.setLineDash([4, 3]);
        ctx.strokeStyle = 'rgba(226, 232, 240, 0.55)';
        ctx.lineWidth = 1;
        ctx.strokeRect(rx, ry, rw, rh);
        ctx.font = '600 10px "Microsoft YaHei UI", sans-serif';
        ctx.fillStyle = 'rgba(226, 232, 240, 0.8)';
        ctx.fillText(nameMap[k], rx, Math.max(10, ry - 3));
        ctx.restore();
      }

      // 当前目标框
      const bx = this._ox + this.box.x * this._scale;
      const by = this._oy + this.box.y * this._scale;
      const bw = this.box.w * this._scale;
      const bh = this.box.h * this._scale;
      ctx.strokeStyle = pal.accent;
      ctx.lineWidth = 2;
      ctx.strokeRect(bx, by, bw, bh);
      ctx.fillStyle = pal.accentDim;
      ctx.fillRect(bx, by, bw, bh);
      ctx.restore();

      this.txtRect.textContent = `${this._labelOf(this.target)}: (${this.box.x}, ${this.box.y}, ${this.box.w}, ${this.box.h})`;

      // 绘制 8× 实时放大镜（同步映射当前选框精确像素边界）
      const fx = this._focusPt ? this._focusPt.x : (this.box.x + this.box.w / 2);
      const fy = this._focusPt ? this._focusPt.y : (this.box.y + this.box.h / 2);
      const zw = this.zoomCv.width;
      const zh = this.zoomCv.height;
      const zctx = this.zoomCv.getContext('2d');
      zctx.imageSmoothingEnabled = false;
      zctx.fillStyle = pal.bgSunken;
      zctx.fillRect(0, 0, zw, zh);
      const zoom = 8;
      const srcSpanW = zw / zoom;
      const srcSpanH = zh / zoom;
      const sx = Math.max(0, Math.min(this.imgW - srcSpanW, fx - srcSpanW / 2));
      const sy = Math.max(0, Math.min(this.imgH - srcSpanH, fy - srcSpanH / 2));
      zctx.drawImage(this.img, sx, sy, srcSpanW, srcSpanH, 0, 0, zw, zh);

      // 将选框精确映射到放大镜坐标系并绘制边界与角标
      const zbx = (this.box.x - sx) * zoom;
      const zby = (this.box.y - sy) * zoom;
      const zbw = this.box.w * zoom;
      const zbh = this.box.h * zoom;
      zctx.strokeStyle = pal.accent;
      zctx.lineWidth = 1.5;
      zctx.strokeRect(zbx, zby, zbw, zbh);
      zctx.fillStyle = pal.accent;
      for (const [cx, cy] of [[zbx, zby], [zbx + zbw, zby], [zbx, zby + zbh], [zbx + zbw, zby + zbh]]) {
        if (cx >= -4 && cx <= zw + 4 && cy >= -4 && cy <= zh + 4) {
          zctx.fillRect(cx - 2, cy - 2, 4, 4);
        }
      }

      // 中心十字准星
      zctx.strokeStyle = pal.warn;
      zctx.globalAlpha = 0.65;
      zctx.lineWidth = 1;
      zctx.beginPath();
      zctx.moveTo(zw / 2, 0); zctx.lineTo(zw / 2, zh);
      zctx.moveTo(0, zh / 2); zctx.lineTo(zw, zh / 2);
      zctx.stroke();
      zctx.globalAlpha = 1;
    }

    async applyBox() {
      const res = await this.apiFetch('/api/calib/box', {
        method: 'POST',
        body: JSON.stringify({ target: this.target, ...this.box }),
      });
      if (res && res.ok) {
        if (res.layout) this.updateLayoutFromServer(res.layout, 'pos');
        if (this.onApplied) this.onApplied(res, this.target);
      } else {
        this.txtRect.textContent = (res && res.error) || '应用框选失败';
      }
    }
  }

  global.TelemetryScope = TelemetryScope;
  global.RoiRenderer = RoiRenderer;
  global.BoxPickModal = BoxPickModal;
})(window);
